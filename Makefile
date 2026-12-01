.PHONY: install serve test lint eval seed

install:
	pip install -e ".[all]"

serve:
	claimspilot serve

test:
	pytest

lint:
	ruff check .

eval:
	claimspilot eval

seed:
	python scripts/generate_seed_data.py
