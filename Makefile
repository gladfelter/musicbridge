PY ?= .venv/bin/python
PIP ?= .venv/bin/pip

.PHONY: help venv install test smoke demo clean

help:
	@echo "make install  - create .venv and install musicbridge (editable)"
	@echo "make test     - run the pytest suite (offline, no credentials)"
	@echo "make smoke    - load the pi extension in a fake runtime and drive its tool"
	@echo "make demo     - seed the offline demo library and run two example commands"

venv:
	python3 -m venv .venv

install: venv
	$(PIP) install -q -e '.[dev]'

test:
	$(PY) -m pytest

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
