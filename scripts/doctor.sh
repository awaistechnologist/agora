#!/usr/bin/env bash
# make doctor: what is installed, what is missing, and how to fix it.
# Exits non-zero only when something Agora needs is missing; optional
# extras (Ollama, an OpenRouter key, the Claude provider) are reported.
cd "$(dirname "$0")/.."

PORT="${AGORA_PORT:-$(grep -E '^AGORA_PORT=' .env 2>/dev/null | cut -d= -f2)}"
PORT="${PORT:-3610}"
PY=venv/bin/python
fail=0
ok()   { echo "  ✓ $1"; }
bad()  { echo "  ✗ $1"; echo "      fix: $2"; fail=1; }
info() { echo "  · $1"; }

echo "Agora doctor"
echo
echo "Required"

if [ -x "$PY" ] && "$PY" -c 'import sys; sys.exit(sys.version_info < (3, 12))'; then
    ok "Python $("$PY" -c 'import platform; print(platform.python_version())') in ./venv"
else
    bad "no Python 3.12+ environment in ./venv" "make setup"
fi

if [ -x "$PY" ] && v=$("$PY" -c 'import llm_sidecar; print(llm_sidecar.__version__)' 2>/dev/null); then
    want=$(grep -o '"llm-sidecar[^"]*"' pyproject.toml | tr -d '"')
    if "$PY" - "$v" <<'EOF'
import sys
major, minor = (int(x) for x in sys.argv[1].split(".")[:2])
sys.exit(0 if (major, minor) == (0, 15) else 1)
EOF
    then ok "llm-sidecar $v (wants $want)"
    else bad "llm-sidecar $v, but pyproject.toml wants $want" "make setup"
    fi
else
    bad "llm-sidecar is not installed" "make setup"
fi

if [ -x "$PY" ] && "$PY" -c 'import fastapi, uvicorn, sqlalchemy, mcp' 2>/dev/null; then
    ok "server and MCP packages"
else
    bad "server packages missing" "make setup"
fi

if command -v node >/dev/null 2>&1; then
    ok "Node $(node -v) (wants $(cat frontend/.nvmrc)+)"
else
    bad "Node is not installed" "brew install node (or nvm install $(cat frontend/.nvmrc))"
fi

if [ -f frontend/dist/index.html ]; then
    ok "frontend built"
else
    bad "frontend not built" "make build"
fi

if lsof -iTCP:"$PORT" -sTCP:LISTEN -t >/dev/null 2>&1; then
    if curl -fsS -m 2 "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1; then
        ok "Agora is running on http://127.0.0.1:$PORT"
    else
        bad "port $PORT is held by something that isn't Agora" \
            "lsof -iTCP:$PORT -sTCP:LISTEN, or set AGORA_PORT in .env"
    fi
else
    info "Agora is not running (port $PORT is free): make dev"
fi

echo
echo "Models (at least one is needed to run a council)"

if [ -x "$PY" ]; then
    "$PY" - <<'EOF' 2>/dev/null
import os, sys
sys.path.insert(0, ".")
from dotenv import load_dotenv
load_dotenv(".env")
try:
    from backend.database import SessionLocal
    from backend.services import settings_service
    db = SessionLocal()
    key = settings_service.get_api_key(db)
    tiers = settings_service.get_models_by_tier(db)
except Exception:
    key, tiers = os.getenv("OPENROUTER_API_KEY"), {}
from engine.llm import get_sidecar
sc = get_sidecar(key or None)
print(f"  {'✓' if sc.config.has_cloud else '·'} OpenRouter key: "
      + ("configured" if sc.config.has_cloud else "none (Settings page, .env, or llm-sidecar's config)"))
local = [m["id"] for m in sc.local_models()]
print(f"  {'✓' if local else '·'} local models: "
      + (f"{len(local)} found" if local else "none (install Ollama and pull a model)"))
cli = sc.config.claude_cli_enabled
print(f"  {'✓' if cli else '·'} Claude subscription (claude/*): "
      + ("enabled in llm-sidecar" if cli else "off (llm-sidecar's claude_cli_enabled)"))
if tiers:
    print("  · default models: " + ", ".join(f"{t}={m}" for t, m in tiers.items()))
EOF
fi

echo
if [ "$fail" -eq 0 ]; then echo "All required pieces are in place."; else echo "Something required is missing: see the fixes above."; fi
exit "$fail"
