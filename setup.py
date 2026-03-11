from setuptools import setup, find_packages, Extension

module = Extension(
    "triangle_arb.arb_backtest",
    sources=["triangle_arb/arb_backtest.c"],
    libraries=[],
    extra_compile_args=["-O3"],
)

setup(
    name="triangle_arb",
    version="0.1.0",
    description="Triangle arbitrage backtest on Binance",
    python_requires=">=3.13",
    packages=find_packages(),
    ext_modules=[module],
)
