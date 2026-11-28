#!/usr/bin/env bash
# gpt_signup_hybrid — 1 lệnh setup + start web UI.
#
# Coi thư mục này là project root: tất cả file (.venv, runtime, .env)
# đều nằm trong gpt_signup_hybrid/, không leak ra parent.
#
# Pinned stack (xem requirements.txt):
#   - Python 3.13 (Camoufox 0.4.11 + Firefox 135 chưa hỗ trợ Python 3.14)
#   - playwright==1.49.1 (Firefox 132 driver — match Camoufox FF135)
#   - camoufox==0.4.11 (binary FF 135.0.1-beta.24)
#
# Usage:
#   cd gpt_signup_hybrid
#   bash setup.sh
set -euo pipefail

# ROOT_DIR = chính thư mục chứa setup.sh.
# Folder này có thể tên bất kỳ (gpt_signup_hybrid, gpt_signup_hybrid_clean, foo, ...)
# nên KHÔNG add parent vào sys.path — sẽ tạo symlink trong venv shim dir
# với đúng tên `gpt_signup_hybrid` để Python tìm được package.
ROOT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT_DIR"

PKG_NAME="gpt_signup_hybrid"

# ── Runtime config — chạy NHIỀU instance song song (port + DB khác nhau) ──
# Mặc định lấy từ env (nếu có) hoặc giá trị cũ. Có thể override bằng CỜ:
#   bash setup.sh --port 4444 --db db4444
#   bash setup.sh --port 4444 --db runtime/data2.db --runtime runtime2 --host 0.0.0.0
# Env tương đương: PORT=4444 GSH_DB_PATH=... RUNTIME_DIR=... HOST=...
HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8083}"
GSH_DB_PATH="${GSH_DB_PATH:-runtime/data.db}"
RUNTIME_DIR="${RUNTIME_DIR:-runtime}"
SETUP_ONLY=0

while [ $# -gt 0 ]; do
  case "$1" in
    --port)     PORT="$2"; shift 2 ;;
    --port=*)   PORT="${1#*=}"; shift ;;
    --host)     HOST="$2"; shift 2 ;;
    --host=*)   HOST="${1#*=}"; shift ;;
    --db)       GSH_DB_PATH="$2"; shift 2 ;;
    --db=*)     GSH_DB_PATH="${1#*=}"; shift ;;
    --runtime)  RUNTIME_DIR="$2"; shift 2 ;;
    --runtime=*) RUNTIME_DIR="${1#*=}"; shift ;;
    --setup-only) SETUP_ONLY=1; shift ;;
    -h|--help)
      echo "Usage: bash setup.sh [--port N] [--db PATH|name] [--host H] [--runtime DIR] [--setup-only]"
      echo "  --db nhận đường dẫn (vd runtime/data2.db) hoặc tên ngắn (vd db4444 → \$RUNTIME_DIR/db4444.db)"
      exit 0 ;;
    *) echo "ERROR: unknown arg: $1 (xem: bash setup.sh --help)" >&2; exit 1 ;;
  esac
done

# --db dạng tên ngắn (không chứa '/' và không kết thúc .db) → quy về <RUNTIME_DIR>/<name>.db.
case "$GSH_DB_PATH" in
  */*)  : ;;          # đã là path → giữ nguyên
  *.db) : ;;          # đã có đuôi .db (ở cwd) → giữ nguyên
  *)    GSH_DB_PATH="$RUNTIME_DIR/${GSH_DB_PATH}.db" ;;
esac

# config._lookup ưu tiên os.environ trước .env → export sẽ đè .env.
export GSH_DB_PATH
export RUNTIME_DIR

# Python 3.13 bắt buộc — fail-fast nếu không có.
PY_BIN="${PYTHON:-}"
if [ -z "${PY_BIN}" ]; then
  if command -v python3.13 >/dev/null 2>&1; then
    PY_BIN="$(command -v python3.13)"
  else
    echo "ERROR: cần Python 3.13 (Camoufox 0.4.11 chưa hỗ trợ 3.14)." >&2
    echo "  Cài qua Homebrew:  brew install python@3.13" >&2
    echo "  Hoặc set PYTHON=/path/to/python3.13 rồi chạy lại." >&2
    exit 1
  fi
fi
PY_VERSION="$("$PY_BIN" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
if [ "$PY_VERSION" != "3.13" ]; then
  echo "ERROR: $PY_BIN báo Python $PY_VERSION, cần 3.13." >&2
  exit 1
fi

REQ_FILE="$ROOT_DIR/requirements.txt"
if [ ! -f "$REQ_FILE" ]; then
  echo "ERROR: $REQ_FILE không tồn tại." >&2
  exit 1
fi

echo "═══════════════════════════════════════════════════════════"
echo "  gpt_signup_hybrid — auto setup + start"
echo "  python: $PY_BIN ($PY_VERSION)"
echo "  root:   $ROOT_DIR"
echo "═══════════════════════════════════════════════════════════"

# 1. Python venv (trong chính package)
if [ ! -d ".venv" ]; then
  echo "[1/6] Creating .venv (python $PY_VERSION)..."
  "$PY_BIN" -m venv .venv
else
  EXISTING="$(.venv/bin/python -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")' 2>/dev/null || echo "?")"
  if [ "$EXISTING" != "3.13" ]; then
    echo "[1/6] .venv đang dùng Python $EXISTING — recreate cho 3.13..."
    rm -rf .venv
    "$PY_BIN" -m venv .venv
  else
    echo "[1/6] .venv exists (python 3.13) ✓"
  fi
fi

# 2. Install pinned deps (dùng python -m pip để tránh pip symlink trỏ sai venv)
echo "[2/6] Installing dependencies (pinned)..."
.venv/bin/python -m pip install -q --upgrade pip
.venv/bin/python -m pip install -q -r "$REQ_FILE"

# Gmail94 SDK (optional): env override first, otherwise sibling repository.
GMAIL94_SRC="${GMAIL94_SDK_PATH:-$ROOT_DIR/../../Gmail94}"
if [ -f "$GMAIL94_SRC/pyproject.toml" ]; then
  .venv/bin/python -m pip install -q -e "$GMAIL94_SRC"
  .venv/bin/python scripts/check_gmail94_sdk.py
else
  echo "  [optional] Gmail94 SDK not found — skipping (gmail94 mail mode disabled)"
fi

# Multilogin SDK (Python >= 3.11): env override first, otherwise local MultiloginSDK folder.
MULTILOGIN_SRC="${MULTILOGIN_SDK_PATH:-$ROOT_DIR/MultiloginSDK}"
if [ ! -f "$MULTILOGIN_SRC/pyproject.toml" ]; then
  echo "ERROR: Multilogin SDK not found at $MULTILOGIN_SRC" >&2
  echo "Set MULTILOGIN_SDK_PATH to the MultiloginSDK repository." >&2
  exit 1
fi
.venv/bin/python -m pip install -q -e "$MULTILOGIN_SRC"
.venv/bin/python scripts/check_multilogin_sdk.py

# 3. Tạo shim dir + symlink + .pth để Python import được package
#    bất kể folder gốc tên gì (gpt_signup_hybrid_clean, foo, …).
SITE_PKG="$(.venv/bin/python -c 'import site; print(site.getsitepackages()[0])')"
if [ -z "$SITE_PKG" ] || [ ! -d "$SITE_PKG" ]; then
  echo "ERROR: không xác định được site-packages." >&2
  exit 1
fi
echo "[3/6] Wiring package import via shim symlink..."
SHIM_DIR="$SITE_PKG/_gpt_signup_hybrid_shim"
mkdir -p "$SHIM_DIR"
SHIM_LINK="$SHIM_DIR/$PKG_NAME"
# Refresh symlink mỗi lần (idempotent, fix khi user move folder).
rm -rf "$SHIM_LINK"
ln -s "$ROOT_DIR" "$SHIM_LINK"
echo "$SHIM_DIR" > "$SITE_PKG/_gpt_signup_hybrid_root.pth"
echo "  ✓ symlink $SHIM_LINK → $ROOT_DIR"
echo "  ✓ pth     $SITE_PKG/_gpt_signup_hybrid_root.pth → $SHIM_DIR"

# 4. Playwright Chromium + Firefox (driver browser) — chỉ install nếu chưa có.
echo "[4/6] Installing Playwright Chromium + Firefox..."
.venv/bin/playwright install chromium firefox

# 5. Camoufox binary + GeoIP database.
echo "[5/6] Fetching Camoufox binary + GeoIP..."
.venv/bin/python -m camoufox fetch

# 6. .env trong chính package
if [ ! -f ".env" ]; then
  echo "[6/6] Creating .env..."
  cat > .env << 'EOF'
# Browser / runtime config (đọc bởi config.load_settings)
BROWSER_ENGINE=camoufox
RUNTIME_DIR=runtime
BROWSER_VIEWPORT_WIDTH=1440
BROWSER_VIEWPORT_HEIGHT=800
BROWSER_USE_PROFILE_TEMPLATE=true
BROWSER_PROFILE_TEMPLATE_DIR=runtime/profiles/template
BROWSER_CAMOUFOX_PROFILE_DIR=runtime/profiles/camoufox_template

# Web UI config (đọc bởi web.manager)
HYBRID_MAX_CONCURRENT=2
HYBRID_OUTLOOK_PROXY=
HYBRID_JOB_TIMEOUT=240

EOF
  echo "  ✓ .env created"
else
  echo "[6/6] .env exists ✓"
fi

# Tạo runtime dirs trong package (theo RUNTIME_DIR — hỗ trợ instance riêng)
mkdir -p \
  "$RUNTIME_DIR/profiles/template" \
  "$RUNTIME_DIR/profiles/camoufox_template" \
  "$RUNTIME_DIR/sessions" \
  "$RUNTIME_DIR/outlook_state" \
  "$RUNTIME_DIR/outlook_pool" \
  "$RUNTIME_DIR/har_hybrid" \
  "$RUNTIME_DIR/upi_qr"

.venv/bin/python -m gpt_signup_hybrid migrate

if [ "$SETUP_ONLY" = "1" ]; then
  echo "  ✓ Setup completed (--setup-only)."
  exit 0
fi

echo ""
echo "═══════════════════════════════════════════════════════════"
echo "  ✓ Setup done. Starting web UI..."
echo "  → http://$HOST:$PORT/"
echo "  DB:      $GSH_DB_PATH"
echo "  RUNTIME: $RUNTIME_DIR"
echo ""
echo "═══════════════════════════════════════════════════════════"
echo ""

# CWD vẫn là $ROOT_DIR. Python load .pth → thấy shim dir →
# import được `gpt_signup_hybrid` qua symlink.
.venv/bin/python -m gpt_signup_hybrid web --host "$HOST" --port "$PORT"
