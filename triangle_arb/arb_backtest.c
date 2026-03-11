/*
 * arb_backtest.c: C extension for triangle arbitrage evaluation.
 *
 * Batch API (persistent context, zero-alloc per tick):
 *   ctx = create_context(triangles_resolved)
 *   results = process_tick(ctx, symbol, bid_p, bid_q, ask_p, ask_q, fee_mult)
 *
 * Orchestration (SQLite iteration, opportunity tracking, output) stays in Python.
 */

#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <string.h>
#include <math.h>

#define SYMTAB_SIZE       4096   /* power of 2 for mask */
#define SYMTAB_MASK       (SYMTAB_SIZE - 1)
#define MAX_SYMBOLS       4096
#define MAX_SYM_LEN       32

/* ==============================
   DATA STRUCTURES
   ============================== */

typedef struct {
    char name[MAX_SYM_LEN];
    int  id;               /* -1 = empty slot */
} SymEntry;

typedef struct {
    double bid_price;
    double bid_qty;
    double ask_price;
    double ask_qty;
    int    valid;
} BookEntry;

typedef struct {
    int  sym_id[3];
    int  is_buy[3];
} Triangle;

typedef struct {
    SymEntry    sym_table[SYMTAB_SIZE];
    int         sym_count;
    BookEntry   order_book[MAX_SYMBOLS];
    Triangle    *triangles;        /* malloc'd, tri_count entries */
    int         tri_count;
    int         *sym_tri_offset;   /* sym_tri_offset[sid+1] - [sid] = count */
    int         *sym_tri_data;     /* flat array of triangle indices */
} BatchContext;

/* ==============================
   FNV-1a HASH + SYMBOL TABLE
   ============================== */

static uint32_t fnv1a(const char *s) {
    uint32_t h = 2166136261u;
    for (; *s; s++) {
        h ^= (uint8_t)*s;
        h *= 16777619u;
    }
    return h;
}

static int sym_intern(SymEntry *table, int *count, const char *name) {
    uint32_t h = fnv1a(name) & SYMTAB_MASK;
    for (int probe = 0; probe < SYMTAB_SIZE; probe++) {
        if (table[h].id == -1) {
            if (*count >= MAX_SYMBOLS) return -1;
            strncpy(table[h].name, name, MAX_SYM_LEN - 1);
            table[h].name[MAX_SYM_LEN - 1] = '\0';
            table[h].id = *count;
            return (*count)++;
        }
        if (strcmp(table[h].name, name) == 0)
            return table[h].id;
        h = (h + 1) & SYMTAB_MASK;
    }
    return -1;  /* table full */
}

static int sym_find(const SymEntry *table, const char *name) {
    uint32_t h = fnv1a(name) & SYMTAB_MASK;
    for (;;) {
        if (table[h].id == -1) return -1;
        if (strcmp(table[h].name, name) == 0)
            return table[h].id;
        h = (h + 1) & SYMTAB_MASK;
    }
}

/* ==============================
   CORE EVALUATION
   ============================== */

static double round2(double x) {
    return rint(x * 100.0) / 100.0;
}

static double compute_max_start_core(const BookEntry *book, const Triangle *t) {
    double quantity = (double)INFINITY;
    for (int i = 0; i < 3; i++) {
        const BookEntry *b = &book[t->sym_id[i]];
        if (!b->valid) return -1.0;
        if (t->is_buy[i]) {
            double max_buyable_quote = b->ask_price * b->ask_qty;
            double usable_quote = quantity < max_buyable_quote ? quantity : max_buyable_quote;
            quantity = usable_quote / b->ask_price;
        } else {
            double usable_base = quantity < b->bid_qty ? quantity : b->bid_qty;
            quantity = usable_base * b->bid_price;
        }
    }
    return quantity;
}

static double simulate_fees_core(const BookEntry *book, const Triangle *t,
                                 double start_qty, double fee_mult) {
    double quantity = start_qty;
    for (int i = 0; i < 3; i++) {
        const BookEntry *b = &book[t->sym_id[i]];
        if (t->is_buy[i])
            quantity = (quantity / b->ask_price) * fee_mult;
        else
            quantity = (quantity * b->bid_price) * fee_mult;
    }
    return quantity;
}

static double evaluate_core(const BookEntry *book, const Triangle *t, double fee_mult) {
    double max_start = compute_max_start_core(book, t);
    if (max_start < 1.0) return -1.0;
    double start_usdt = round2(max_start);
    double end_usdt = round2(simulate_fees_core(book, t, start_usdt, fee_mult));
    if (end_usdt <= start_usdt) return -1.0;
    return ((end_usdt / start_usdt) - 1.0) * 100.0;
}

/* ==============================
   PYTHON API
   ============================== */

static PyObject *py_round2(PyObject *self, PyObject *args) {
    double x;
    if (!PyArg_ParseTuple(args, "d", &x))
        return NULL;
    return PyFloat_FromDouble(round2(x));
}

static void batch_ctx_destructor(PyObject *capsule) {
    BatchContext *ctx = (BatchContext *)PyCapsule_GetPointer(capsule, "BatchContext");
    if (ctx) {
        free(ctx->triangles);
        free(ctx->sym_tri_offset);
        free(ctx->sym_tri_data);
        free(ctx);
    }
}

static PyObject *py_create_context(PyObject *self, PyObject *args) {
    PyObject *tri_list;
    if (!PyArg_ParseTuple(args, "O", &tri_list))
        return NULL;

    if (!PyList_Check(tri_list)) {
        PyErr_SetString(PyExc_TypeError, "expected list of triangles");
        return NULL;
    }

    BatchContext *ctx = (BatchContext *)calloc(1, sizeof(BatchContext));
    if (!ctx) return PyErr_NoMemory();

    for (int i = 0; i < SYMTAB_SIZE; i++)
        ctx->sym_table[i].id = -1;

    int tri_count = (int)PyList_GET_SIZE(tri_list);
    ctx->tri_count = tri_count;
    ctx->triangles = (Triangle *)malloc(tri_count * sizeof(Triangle));
    if (!ctx->triangles) { free(ctx); return PyErr_NoMemory(); }

    int *counts = (int *)calloc(MAX_SYMBOLS, sizeof(int));
    if (!counts) { free(ctx->triangles); free(ctx); return PyErr_NoMemory(); }

    /* First pass: register symbols, build triangles, count sym-to-tri entries */
    for (int ti = 0; ti < tri_count; ti++) {
        PyObject *tri = PyList_GET_ITEM(tri_list, ti);
        for (int li = 0; li < 3; li++) {
            PyObject *leg = PyList_GET_ITEM(tri, li);
            PyObject *py_sym = PyDict_GetItemString(leg, "symbol");
            PyObject *py_side = PyDict_GetItemString(leg, "side");
            if (!py_sym || !py_side) {
                PyErr_SetString(PyExc_KeyError, "leg must have 'symbol' and 'side'");
                goto error;
            }
            const char *sym = PyUnicode_AsUTF8(py_sym);
            const char *side = PyUnicode_AsUTF8(py_side);
            int sid = sym_intern(ctx->sym_table, &ctx->sym_count, sym);
            if (sid < 0) {
                PyErr_SetString(PyExc_OverflowError,
                                "too many symbols (MAX_SYMBOLS exceeded)");
                goto error;
            }
            ctx->triangles[ti].sym_id[li] = sid;
            ctx->triangles[ti].is_buy[li] = (strcmp(side, "BUY") == 0) ? 1 : 0;
            counts[sid]++;
        }
    }

    /* Build offset array */
    ctx->sym_tri_offset = (int *)malloc((ctx->sym_count + 1) * sizeof(int));
    if (!ctx->sym_tri_offset) goto error;

    ctx->sym_tri_offset[0] = 0;
    for (int i = 0; i < ctx->sym_count; i++)
        ctx->sym_tri_offset[i + 1] = ctx->sym_tri_offset[i] + counts[i];

    int total = ctx->sym_tri_offset[ctx->sym_count];
    ctx->sym_tri_data = (int *)malloc(total * sizeof(int));
    if (!ctx->sym_tri_data) goto error;

    /* Reset counts for second pass */
    memset(counts, 0, ctx->sym_count * sizeof(int));

    /* Second pass: fill sym_tri_data */
    for (int ti = 0; ti < tri_count; ti++) {
        for (int li = 0; li < 3; li++) {
            int sid = ctx->triangles[ti].sym_id[li];
            int off = ctx->sym_tri_offset[sid] + counts[sid]++;
            ctx->sym_tri_data[off] = ti;
        }
    }

    free(counts);
    return PyCapsule_New(ctx, "BatchContext", batch_ctx_destructor);

error:
    free(counts);
    free(ctx->sym_tri_data);
    free(ctx->sym_tri_offset);
    free(ctx->triangles);
    free(ctx);
    if (!PyErr_Occurred())
        PyErr_NoMemory();
    return NULL;
}

static PyObject *py_process_tick(PyObject *self, PyObject *args) {
    PyObject *capsule;
    const char *symbol;
    double bid_p, bid_q, ask_p, ask_q, fee_mult;

    if (!PyArg_ParseTuple(args, "Osddddd", &capsule, &symbol,
                          &bid_p, &bid_q, &ask_p, &ask_q, &fee_mult))
        return NULL;

    BatchContext *ctx = (BatchContext *)PyCapsule_GetPointer(capsule, "BatchContext");
    if (!ctx) return NULL;

    int sid = sym_find(ctx->sym_table, symbol);
    if (sid < 0)
        return PyList_New(0);

    /* Update order book */
    BookEntry *be = &ctx->order_book[sid];
    be->bid_price = bid_p;
    be->bid_qty = bid_q;
    be->ask_price = ask_p;
    be->ask_qty = ask_q;
    be->valid = 1;

    /* Evaluate all impacted triangles */
    int start = ctx->sym_tri_offset[sid];
    int end = ctx->sym_tri_offset[sid + 1];
    int count = end - start;

    PyObject *result = PyList_New(count);
    if (!result) return NULL;

    for (int i = 0; i < count; i++) {
        int ti = ctx->sym_tri_data[start + i];
        double pct = evaluate_core(ctx->order_book, &ctx->triangles[ti], fee_mult);
        PyObject *tup = Py_BuildValue("(id)", ti, pct);
        if (!tup) { Py_DECREF(result); return NULL; }
        PyList_SET_ITEM(result, i, tup);
    }

    return result;
}

/* ==============================
   MODULE DEFINITION
   ============================== */

static PyMethodDef ArbMethods[] = {
    {"round2", py_round2, METH_VARARGS,
     "round2(x) -> float\nRound to 2 decimal places (banker's rounding)."},
    {"create_context", py_create_context, METH_VARARGS,
     "create_context(triangles_resolved) -> ctx\nCreate persistent batch context."},
    {"process_tick", py_process_tick, METH_VARARGS,
     "process_tick(ctx, symbol, bid_p, bid_q, ask_p, ask_q, fee_mult) -> [(tri_idx, pct), ...]\n"
     "Update book and evaluate impacted triangles. pct < 0 = not profitable."},
    {NULL, NULL, 0, NULL}
};

static struct PyModuleDef arbmodule = {
    PyModuleDef_HEAD_INIT,
    "arb_backtest",
    "Triangle arbitrage evaluation (C extension)",
    -1,
    ArbMethods
};

PyMODINIT_FUNC PyInit_arb_backtest(void) {
    return PyModule_Create(&arbmodule);
}
