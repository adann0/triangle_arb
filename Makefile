universe:
	python3 -m triangle_arb.build_universe

fetch:
	python3 -m triangle_arb.fetch_datas

backtest:
	python3 -m triangle_arb.backtest

plot:
	python3 -m triangle_arb.plot

test:
	python3 -m pytest tests/ -n auto --cov=triangle_arb --cov-report=term-missing -v

clean:
	rm -rf build/
	rm -rf *.egg-info/
	rm -f *.so
	rm -rf .coverage cov_report
	find . -type f -name '*.py[co]' -delete -o -type d -name __pycache__ -delete
