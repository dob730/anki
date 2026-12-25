#!/usr/bin/env python3
"""
A page on this computer for turning textbook photos into Nibomo cards with any
AI's own website, so nobody needs an API key: it hands out the prompt, and
reads the answer that is pasted back. Opens in the browser; close the terminal
window to stop it.

    .venv/bin/python app.py
"""
import json
import re
import secrets
import sys
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import nibomo
import vocab_core as core

PAGE = Path(__file__).with_name("app.html")
TOKEN = secrets.token_urlsafe(24)
MAX_BODY = 2 * 1024 * 1024
PORT = 8737  # fixed, so the browser remembers the level between runs

NO_WORDS = "沒有生字"
DECK = "牌組"

# One word per line instead of JSON: chat websites slip citation marks, curly
# quotes and stray commas into answers, and in JSON a single one of those makes
# the whole answer unreadable. Here it costs one line at most.
# Gemini and ChatGPT like to build interactive flashcards, which can't be copied
# as text, so that is ruled out first.
FORMAT = f"""
輸出格式:
- 只用純文字回答。不要做互動單字卡、測驗、Canvas、表格或檔案,也不要說明。
- 全部放在一個程式碼區塊裡,不要標題列、編號或其他文字。
- 第一行是牌組名稱,照頁面上的單元編號和標題取,30 字以內,例如 Unit 3 Travel stories;看不到標題就用這頁的主題。格式:
{DECK} | <名稱>
- 接下來每個字一行,每行 7 欄,用 | 隔開,欄位內容裡不要出現 |:
單字(文中的樣子) | 原形(全小寫) | 詞性(n./v./adj./adv./phr.) | 繁體中文釋義 | 英文例句(example_en) | 例句的繁體中文翻譯 | 特殊用法
- 第 7 欄通常填「否」。只有很常見的字在文中是特殊、不常見的用法時才填「是」。
- 不要加引用標記或來源。
- 沒有值得學的生字時,只輸出:{NO_WORDS}

這是一行的示範,不要照抄:
<單字> | <原形> | n. | <釋義> | <例句> | <翻譯> | 否"""


# For a chat that already answered in some other form.
FIX_PROMPT = "把你剛才挑的生字,照下面的格式重新輸出。\n" + FORMAT


class ReplyError(Exception):
    pass


def build_prompt(level: str, max_per_page: int) -> str:
    return core.PICKING_RULES.format(
        known="(無)", level=level, max_per_page=max_per_page, phrase_rule=core.PHRASE_RULE
    ) + FORMAT


def parse_reply(text: str) -> tuple[str, list[dict]]:
    """Read the deck name and one entry per line, skipping anything else."""
    text = re.sub(r"\[cite_start\]|\[cite:[^\]]*\]|[*`]", "", text).replace("｜", "|")
    deck, entries = "", []
    for line in text.splitlines():
        # Tabs appear when the answer was shown, and copied, as a table.
        cells = [c.strip() for c in re.split(r"[|\t]", line.strip().strip("|"))]
        if cells[0] == DECK and len(cells) > 1 and not cells[1].startswith("<"):
            deck = deck or cells[1][:60]
        if len(cells) < 6 or not all(cells[:6]):
            continue
        word, lemma, pos, definition, example_en, example_zh = cells[:6]
        word = re.sub(r"^(\d+[.)、]|[-•])\s+", "", word)
        if not re.match(r"[A-Za-z]", word) or not re.match(r"[A-Za-z]", lemma):
            continue
        entries.append({
            "word": word, "lemma": lemma.lower(), "pos": pos, "definition": definition,
            "example_en": example_en, "example_zh": example_zh,
            "keep_common": len(cells) > 6 and cells[6].startswith("是"),
        })
    if not entries and not (NO_WORDS in text and len(text) < 200):
        raise ReplyError(
            "AI 沒有照格式回答。按「複製補救指令」,貼到同一個 AI 對話送出,"
            "再把新的回答複製回來。"
        )
    return deck, entries


def _marked(entries: list[dict], level: str) -> list[dict]:
    """Drop repeats and flag common words, which the page leaves unticked."""
    entries = [e | {"common": core.is_too_common(e, level)} for e in core.dedupe_entries(entries, set())]
    return sorted(entries, key=lambda e: e["common"])


def _level(body: dict) -> str:
    return body["level"] if body.get("level") in core.CEFR_LEVELS else core.DEFAULT_LEVEL


def status(body: dict) -> dict:
    return {
        "level": core.DEFAULT_LEVEL,
        "levels": core.CEFR_LEVELS,
        "loggedIn": nibomo.KEY_FILE.exists(),
        "login": nibomo.LOGIN_COMMAND,
    }


def prompt(body: dict) -> dict:
    return {"prompt": build_prompt(_level(body), core.DEFAULT_MAX_PER_PAGE), "fix": FIX_PROMPT}


def paste(body: dict) -> dict:
    deck, entries = parse_reply(body["text"])
    return {"deck": deck, "entries": _marked(entries, _level(body))}


def send(body: dict) -> dict:
    entries = core.dedupe_entries(body["entries"], set())
    result = nibomo.send_entries(entries, body["deck"])
    known = core.load_seen(core.DEFAULT_SEEN_FILE)
    core.save_seen(core.DEFAULT_SEEN_FILE, known | {e["lemma"].lower() for e in entries})
    return result


ROUTES = {f"/api/{f.__name__}": f for f in (status, prompt, paste, send)}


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
            return self._json(400, {"error": "內容太長了,請分幾次貼。"})
        try:
            self._json(200, ROUTES[self.path](json.loads(self.rfile.read(size))))
        except (ReplyError, nibomo.NibomoError) as e:
            self._json(400, {"error": str(e)})
        except Exception as e:
            self._json(500, {"error": f"程式出錯了:{type(e).__name__}: {e}"})
            raise

    def log_message(self, *args) -> None:
        pass


def main() -> None:
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:  # already open in another window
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
