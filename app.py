#!/usr/bin/env python3
"""
A page on this computer for turning textbook photos into Nibomo cards with any
AI. Opens in the browser; close the terminal window to stop it.

    .venv/bin/python app.py
"""
import base64
import json
import secrets
import subprocess
import sys
import tempfile
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import ai
import nibomo
import vocab_core as core

PAGE = Path(__file__).with_name("app.html")
TOKEN = secrets.token_urlsafe(24)
MAX_BODY = 120 * 1024 * 1024
PHOTO_TYPES = {".heic", ".heif", ".jpg", ".jpeg", ".png", ".webp", ".gif"}


def _chunks(name: str, data: bytes, folder: Path) -> list[dict]:
    path = folder / f"{secrets.token_hex(4)}{Path(name).suffix.lower()}"
    path.write_bytes(data)
    if path.suffix in PHOTO_TYPES and sys.platform == "darwin":
        # iPhone photos are HEIC, which most AIs refuse, and larger than needed.
        jpeg = path.with_name(path.stem + "-small.jpg")
        done = subprocess.run(
            ["sips", "-s", "format", "jpeg", "-Z", "2400", str(path), "--out", str(jpeg)], capture_output=True
        )
        if done.returncode != 0 or not jpeg.exists():
            raise ai.AIError(f"打不開這張照片:{name}")
        path = jpeg
    try:
        return core.chunks_for_file(path)
    except Exception as e:
        raise ai.AIError(f"讀不了這個檔案:{name}") from e


def _marked(entries: list[dict], level: str) -> list[dict]:
    """Drop repeats and flag common words, which the page leaves unticked."""
    entries = [e | {"common": core.is_too_common(e, level)} for e in core.dedupe_entries(entries, set())]
    return sorted(entries, key=lambda e: e["common"])


def _level(body: dict) -> str:
    return body["level"] if body.get("level") in core.CEFR_LEVELS else core.DEFAULT_LEVEL


def status(body: dict) -> dict:
    # Keys stay on this side: the page only learns whether there is one.
    saved = ai.load_settings()
    return {
        "level": core.DEFAULT_LEVEL,
        "levels": core.CEFR_LEVELS,
        "saved": {p: {"url": s.get("url", ""), "model": s.get("model", "")} for p, s in saved.items()},
        "loggedIn": nibomo.KEY_FILE.exists(),
        "login": nibomo.LOGIN_COMMAND,
    }


def prompt(body: dict) -> dict:
    return {"prompt": ai.build_prompt(_level(body), core.DEFAULT_MAX_PER_PAGE)}


def paste(body: dict) -> dict:
    return {"entries": _marked(ai.parse_reply(body["text"]), _level(body))}


def pick(body: dict) -> dict:
    provider, level = body["provider"], _level(body)
    settings = ai.load_settings().get(provider, {})
    typed = {k: v.strip() for k, v in body.get("settings", {}).items() if v.strip()}
    settings = settings | typed
    known = core.load_seen(core.DEFAULT_SEEN_FILE)
    with tempfile.TemporaryDirectory() as folder:
        chunks = [c for f in body["files"] for c in _chunks(f["name"], base64.b64decode(f["data"]), Path(folder))]
    if not chunks:
        raise ai.AIError("還沒選照片。")

    def one(chunk: dict) -> list[dict]:
        entries = _marked(ai.pick(provider, chunk, known, level, core.DEFAULT_MAX_PER_PAGE, settings), level)
        kept = [e for e in entries if not e["common"]][:core.DEFAULT_MAX_PER_PAGE]
        return kept + [e for e in entries if e["common"]]

    with ThreadPoolExecutor(4) as pool:
        entries = [e for found in pool.map(one, chunks) for e in found]
    if typed:
        ai.save_settings(provider, settings)  # only once they are known to work
    return {"entries": _marked(entries, level)}


def send(body: dict) -> dict:
    entries = core.dedupe_entries(body["entries"], set())
    result = nibomo.send_entries(entries, body["deck"])
    known = core.load_seen(core.DEFAULT_SEEN_FILE)
    core.save_seen(core.DEFAULT_SEEN_FILE, known | {e["lemma"].lower() for e in entries})
    return result


ROUTES = {f"/api/{f.__name__}": f for f in (status, prompt, paste, pick, send)}


class Handler(BaseHTTPRequestHandler):
    def _reply(self, code: int, body: bytes, kind: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, data: dict) -> None:
        self._reply(code, json.dumps(data, ensure_ascii=False).encode(), "application/json")

    def _is_local(self) -> bool:
        # Stops other websites from reaching this page through a renamed host.
        return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

    def do_GET(self) -> None:
        if not self._is_local() or self.path != "/":
            return self._json(404, {"error": "找不到這一頁"})
        self._reply(200, PAGE.read_text(encoding="utf-8").replace("__TOKEN__", TOKEN).encode(), "text/html; charset=utf-8")

    def do_POST(self) -> None:
        size = int(self.headers.get("Content-Length") or 0)
        token = self.headers.get("X-Token", "")
        if not self._is_local() or not secrets.compare_digest(token.encode(), TOKEN.encode()):
            return self._json(403, {"error": "這個頁面過期了,請重新打開。"})
        if self.path not in ROUTES or size > MAX_BODY:
            return self._json(400, {"error": "檔案太大,請分幾次上傳。"})
        try:
            self._json(200, ROUTES[self.path](json.loads(self.rfile.read(size))))
        except (ai.AIError, nibomo.NibomoError) as e:
            self._json(400, {"error": str(e)})
        except Exception as e:
            self._json(500, {"error": f"程式出錯了:{type(e).__name__}: {e}"})
            raise

    def log_message(self, *args) -> None:
        pass


def main() -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"已在瀏覽器打開:{url}\n用完關掉這個視窗就好。", flush=True)
    if "--no-browser" not in sys.argv:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
