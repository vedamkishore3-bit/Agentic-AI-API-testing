#!/bin/bash

# ============================================================
#  setup_myproj.sh — One-shot venv + dependency installer
#  Place this script inside ~/Desktop/myproj and run it from
#  anywhere:  bash ~/Desktop/myproj/setup_myproj.sh
# ============================================================

set -e  # Exit immediately on any error

# ── Colour helpers ───────────────────────────────────────────
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
CYAN='\033[0;36m'
NC='\033[0m'   # No Colour

info()    { echo -e "${CYAN}[INFO]${NC}  $*"; }
success() { echo -e "${GREEN}[OK]${NC}    $*"; }
warn()    { echo -e "${YELLOW}[WARN]${NC}  $*"; }
error()   { echo -e "${RED}[ERROR]${NC} $*"; }

# ── 1. Locate myproj ────────────────────────────────────────
MYPROJ_DIR="$HOME/Desktop/myproj"

if [ ! -d "$MYPROJ_DIR" ]; then
    error "Directory not found: $MYPROJ_DIR"
    error "Make sure myproj is on your Desktop and try again."
    exit 1
fi

cd "$MYPROJ_DIR"
success "Changed directory to: $(pwd)"

# ── 2. Check Python is installed ────────────────────────────
PYTHON_BIN=""
for candidate in python3 python; do
    if command -v "$candidate" &>/dev/null; then
        PYTHON_BIN="$candidate"
        break
    fi
done

if [ -z "$PYTHON_BIN" ]; then
    error "Python is NOT installed (neither 'python3' nor 'python' found)."
    error "Install Python first:  sudo apt update && sudo apt install python3"
    exit 1
fi

PYTHON_VERSION=$($PYTHON_BIN --version 2>&1)
success "Python found: $PYTHON_VERSION  ($PYTHON_BIN)"

# ── 3. Create virtual environment ───────────────────────────
VENV_DIR="$MYPROJ_DIR/venv"

if [ -d "$VENV_DIR" ]; then
    warn "venv already exists at $VENV_DIR — skipping creation."
else
    info "Creating virtual environment at $VENV_DIR ..."
    $PYTHON_BIN -m venv "$VENV_DIR"
    success "Virtual environment created."
fi

# Activate the venv
source "$VENV_DIR/bin/activate"
success "Virtual environment activated."

# ── 4. Upgrade pip ──────────────────────────────────────────
info "Upgrading pip ..."
pip install --upgrade pip --quiet
success "pip upgraded to $(pip --version | awk '{print $2}')."

# ── 5. Install requirements from each app ───────────────────
APPS=(
    "Orbyt"
    "TelcoDelarApp"
    "TelcoDevicesApp"
    "Orbyt1"
    "TelcoDelarApp1"
    "TelcoDevicesApp1"
)

echo ""
info "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
info " Installing dependencies for all applications"
info "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"

FAILED_APPS=()

for APP in "${APPS[@]}"; do
    REQ_FILE="$MYPROJ_DIR/$APP/requirements.txt"
    echo ""
    if [ -f "$REQ_FILE" ]; then
        info "[$APP] Installing from $REQ_FILE ..."
        if pip install -r "$REQ_FILE"; then
            success "[$APP] All packages installed."
        else
            error "[$APP] Installation failed — check the output above."
            FAILED_APPS+=("$APP")
        fi
    else
        warn "[$APP] requirements.txt not found at $REQ_FILE — skipping."
        FAILED_APPS+=("$APP (missing requirements.txt)")
    fi
done

# ── 6. Summary ──────────────────────────────────────────────
echo ""
info "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
if [ ${#FAILED_APPS[@]} -eq 0 ]; then
    success "All applications set up successfully!"
else
    warn "Setup completed with issues in the following apps:"
    for FA in "${FAILED_APPS[@]}"; do
        echo -e "    ${RED}✗${NC} $FA"
    done
fi
info "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo ""
info "To activate the venv in a new terminal, run:"
echo -e "    ${CYAN}source $VENV_DIR/bin/activate${NC}"
echo ""
