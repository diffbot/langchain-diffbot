.PHONY: format lint test test_integration typing build clean bump-patch bump-minor bump-major verify-release

format:
	uv run --group lint ruff format .
	uv run --group lint ruff check --fix .

lint:
	uv run --group lint ruff check .
	uv run --group lint ruff format --check .

test:
	uv run --group test pytest tests/unit_tests

test_integration:
	uv run --group test pytest tests/integration_tests

typing:
	uv run --group typing mypy langchain_diffbot

clean:
	rm -rf dist build *.egg-info

build: clean
	uv build

# Version bumps: edits pyproject.toml in place and prints old => new.
bump-patch:
	uv version --bump patch

bump-minor:
	uv version --bump minor

bump-major:
	uv version --bump major

# Smoke-test the published package from PyPI in a throwaway venv.
# `cd $$TMP` before running python so CWD doesn't shadow the venv install with
# this repo's source. The diffbot SDK resolves from PyPI as a dependency.
verify-release:
	@VERSION=$$(grep '^version' pyproject.toml | head -1 | cut -d'"' -f2) && \
	  TMP=$$(mktemp -d) && \
	  uv venv --python 3.12 $$TMP/.venv >/dev/null 2>&1 && \
	  uv pip install --quiet --python $$TMP/.venv/bin/python \
	    "langchain-diffbot==$$VERSION" && \
	  (cd $$TMP && $$TMP/.venv/bin/python -c "from langchain_diffbot import DiffbotKnowledgeGraphRetriever; print('PyPI install OK:', DiffbotKnowledgeGraphRetriever.__name__)") && \
	  rm -rf $$TMP
