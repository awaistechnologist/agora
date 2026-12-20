#!/usr/bin/env bash
set -e

cd "$(dirname "$0")"

# Check venv exists
if [ ! -d "venv" ]; then
    echo "❌ Virtual environment not found. Run ./install.sh first."
    exit 1
fi

# Activate and run
source venv/bin/activate

# Check python version inside venv
python3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)" 2>/dev/null
if [ $? -ne 0 ]; then
    echo "❌ Error: The virtual environment's Python version is too old (< 3.12)."
    echo "   Please remove the 'venv' directory and run ./install.sh again."
    exit 1
fi

# Pick up new Python dependencies after a `git pull`: re-sync whenever the
# lockfile is newer than the last install.
if [ ! -f venv/.deps-installed ] || [ uv.lock -nt venv/.deps-installed ]; then
    echo "📦 Installing updated Python dependencies..."
    if command -v uv >/dev/null 2>&1; then
        UV_PROJECT_ENVIRONMENT=venv uv sync --frozen --quiet
    else
        python3 -m pip install -q -r requirements.txt
    fi
    touch venv/.deps-installed
fi

# Always rebuild frontend to pick up any code changes
echo "📦 Building frontend..."
cd frontend && npm run build --silent && cd ..
echo "✅ Frontend built."


echo ""
echo "    ╔═══════════════════════════════════════╗"
echo "    ║          🏛️  A G O R A               ║"
echo "    ║     Many voices. Better decisions.    ║"
echo "    ╚═══════════════════════════════════════╝"
echo ""

# run.py checks the port and refuses to start if it is taken.
python run.py
