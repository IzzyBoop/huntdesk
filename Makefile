SHELL := /bin/bash
.SHELLFLAGS := -euo pipefail -c
PY := .venv/bin/python

.PHONY: run check format lint typecheck test e2e

run:
	$(PY) -m huntdesk

format:
	$(PY) -m ruff format huntdesk tests

# Every check, stopping at the first failure. Pass/fail comes from exit codes only.
check:
	$(PY) -m ruff format --check huntdesk tests
	$(PY) -m ruff check huntdesk tests
	$(PY) -m mypy
	$(PY) -m pytest tests/unit
	$(PY) -m pytest tests/e2e

test:
	$(PY) -m pytest tests/unit

e2e:
	$(PY) -m pytest tests/e2e
