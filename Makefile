PY ?= .venv/bin/python
PIP ?= .venv/bin/pip

.PHONY: help venv install test test-unit test-fakes test-integration smoke demo clean

help:
	@echo "make install  - create .venv and install musicbridge (editable)"
	@echo "make test     - run the whole pytest suite (offline, no credentials)"
	@echo "make test-unit / test-fakes / test-integration - run one layer"
	@echo "make smoke    - load the pi extension in a fake runtime and drive its tool"
	@echo "make demo     - seed the offline demo library and run two example commands"

venv:
	python3 -m venv .venv

install: venv
	$(PIP) install -q -e '.[dev]'

test:
	$(PY) -m pytest

test-unit:
	$(PY) -m pytest tests --ignore=tests/fakes --ignore=tests/integration

test-fakes:
	$(PY) -m pytest tests/fakes

test-integration:
	$(PY) -m pytest tests/integration

smoke:
	node scripts/smoke_extension.mjs

demo:
	MUSICBRIDGE_DEMO=1 MUSICBRIDGE_DATA_DIR=.pi/demo-data $(PY) -m musicbridge demo seed
	MUSICBRIDGE_DEMO=1 MUSICBRIDGE_DATA_DIR=.pi/demo-data $(PY) -m musicbridge transfer \
		--from ytmusic --playlist "Shoegaze" --to spotify --dry-run
	MUSICBRIDGE_DEMO=1 MUSICBRIDGE_DATA_DIR=.pi/demo-data $(PY) -m musicbridge discover \
		--source ytmusic --playlist "Shoegaze" --count 10 --dry-run

clean:
	rm -rf .pytest_cache .pi/demo-data .pi/smoke-data .pi/smoke-config
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
