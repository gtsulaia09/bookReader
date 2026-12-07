"""``bookreader`` command: start the local server and open the app window."""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import socket
import subprocess
import threading
import time
import webbrowser
from pathlib import Path

import httpx


def _free_port(preferred: int) -> int:
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", preferred))
            return preferred
        except OSError:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]


def ensure_ollama(url: str) -> None:
    """Start a local Ollama server if none is running (memory-friendly flags for 16 GB Macs)."""
    try:
        httpx.get(f"{url}/api/version", timeout=2)
        return
    except httpx.HTTPError:
        pass
    exe = shutil.which("ollama") or ("/opt/homebrew/bin/ollama" if Path("/opt/homebrew/bin/ollama").exists() else None)
    if not exe:
        logging.warning("Ollama is not installed; translation will be unavailable. Install: brew install ollama")
        return
    env = {**os.environ, "OLLAMA_FLASH_ATTENTION": "1", "OLLAMA_KV_CACHE_TYPE": "q8_0", "OLLAMA_MAX_LOADED_MODELS": "1",
           "OLLAMA_NUM_PARALLEL": "1"}
    log = Path.home() / "Library" / "Logs" / "BookReader"
    log.mkdir(parents=True, exist_ok=True)
    subprocess.Popen([exe, "serve"], env=env, stdout=open(log / "ollama.log", "ab"), stderr=subprocess.STDOUT,
                     start_new_session=True)
    for _ in range(30):
        time.sleep(0.5)
        try:
            httpx.get(f"{url}/api/version", timeout=2)
            return
        except httpx.HTTPError:
            continue


def main() -> None:
    ap = argparse.ArgumentParser(prog="bookreader", description="Local English → Russian audiobook studio")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--data", help="data folder (default: ~/Library/Application Support/BookReader)")
    ap.add_argument("--browser", action="store_true", help="open in the default browser instead of an app window")
    ap.add_argument("--headless", action="store_true", help="only run the server")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if args.data:
        os.environ["BOOKREADER_DATA"] = args.data

    import uvicorn

    from .pipeline import App
    from .server import create_app

    core = App()
    ensure_ollama(core.store.settings().ollama_url)
    port = _free_port(args.port)
    server = uvicorn.Server(uvicorn.Config(create_app(core), host="127.0.0.1", port=port, log_level="warning"))
    url = f"http://127.0.0.1:{port}/"
    if args.headless:
        print(f"BookReader running at {url}")
        server.run()
        return
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    while not server.started:
        time.sleep(0.05)
    print(f"BookReader running at {url}")
    opened = False
    if not args.browser:
        try:
            import webview

            webview.create_window("BookReader", url, width=1440, height=920, min_size=(1000, 680))
            webview.start()
            opened = True
        except Exception as e:  # noqa: BLE001 - fall back to the browser
            logging.info("App window unavailable (%s); opening the browser", e)
    if not opened:
        webbrowser.open(url)
        try:
            while t.is_alive():
                time.sleep(1)
        except KeyboardInterrupt:
            pass
    server.should_exit = True
    core.shutdown()


if __name__ == "__main__":
    main()
