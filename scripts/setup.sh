#!/bin/sh
# One-time setup for BookReader on Apple Silicon macOS. Safe to re-run.
set -eu
cd "$(dirname "$0")/.."

if ! command -v brew >/dev/null 2>&1; then
  echo "Homebrew is required: https://brew.sh" >&2
  exit 1
fi

echo "==> Installing tools (uv, ffmpeg, tesseract, ollama)"
brew install uv ffmpeg tesseract tesseract-lang ollama

echo "==> Creating the Python environment"
uv sync

echo "==> Installing headless Chromium for JavaScript-heavy websites"
uv run playwright install chromium

# uv's editable install can be skipped by Python on macOS when the .pth file carries the "hidden" flag
chflags nohidden .venv/lib/python*/site-packages/*.pth 2>/dev/null || true

echo "==> Downloading the translation model (gemma4:12b, about 7.7 GB)"
if ! curl -s http://127.0.0.1:11434/api/version >/dev/null 2>&1; then
  OLLAMA_FLASH_ATTENTION=1 OLLAMA_KV_CACHE_TYPE=q8_0 OLLAMA_MAX_LOADED_MODELS=1 ollama serve >/dev/null 2>&1 &
  sleep 3
fi
ollama pull gemma4:12b

echo
echo "Done. Start the app with:  bin/bookreader"
