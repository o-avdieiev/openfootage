.PHONY: setup fmt check test live build

setup:
	uv sync --locked

fmt:
	uv run ruff format .
	uv run ruff check --fix .

check:
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy

test:
	uv run pytest

live:
	uv run pytest -m live --no-cov

build:
	uv build
	uvx twine check dist/*
