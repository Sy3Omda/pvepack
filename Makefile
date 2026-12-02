.PHONY: install lint type test check packer-validate validate console

VENV ?= .venv
PYTHON ?= python3

install:
	$(PYTHON) -m venv $(VENV)
	$(VENV)/bin/python -m pip install --upgrade pip
	$(VENV)/bin/python -m pip install -e '.[dev]'

lint:
	$(VENV)/bin/ruff check src tests

type:
	$(VENV)/bin/mypy

test:
	$(VENV)/bin/pytest -q

check: lint type test

packer-validate:
	./scripts/pvepack packer validate

console:
	./scripts/pvepack

validate: packer-validate
