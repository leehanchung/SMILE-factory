.PHONY: install serve owner mail-once test lint check

install:
	uv sync

serve:
	uv run ask-han serve

owner:
	uv run ask-han owner

mail-once:
	uv run ask-han mail-once

test:
	uv run pytest -q

lint:
	uv run ruff check . && uv run ruff format --check .

check: lint test
