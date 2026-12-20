# Agora. `make help` lists the targets.
# Everything runs from ./venv (Python) and frontend/node_modules (Node).

PORT ?= $(or $(AGORA_PORT),3610)
PY := venv/bin/python

.PHONY: help setup dev test doctor lock build mcp

help:
	@echo "make setup   install Python (from uv.lock) and Node deps, build the UI"
	@echo "make dev     run Agora at http://127.0.0.1:$(PORT)"
	@echo "make test    run the tests"
	@echo "make doctor  check what is installed and what is missing"
	@echo "make lock    re-lock Python deps after editing pyproject.toml"
	@echo "make build   rebuild the frontend only"
	@echo "make mcp     connect Agora to Claude Code, Claude Desktop, Cursor..."

setup:
	./install.sh

dev:
	./start.sh

test:
	$(PY) -m pytest -q

doctor:
	@scripts/doctor.sh

# uv.lock is the source of truth; requirements.txt is exported from it for
# installs without uv (install.sh's pip path, install.bat).
lock:
	uv lock
	@{ echo "# Generated from uv.lock by \`make lock\`. Do not edit: change pyproject.toml."; \
	   echo "# Used by install.sh / install.bat when uv is not installed."; \
	   uv export --no-hashes --no-dev --format requirements-txt --quiet | grep -v '^#\|^    #'; } > requirements.txt

build:
	cd frontend && npm run build

mcp:
	./setup-mcp.sh
