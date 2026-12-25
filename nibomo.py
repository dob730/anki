#!/usr/bin/env python3
"""
Send vocabulary cards to Nibomo (https://nibomo.com), a free flashcard app
that syncs between iPhone and Mac. Used by mcp_server.py.

Log in once from a terminal before first use. This emails you a code and
stores an API key that only your user account can read:

    .venv/bin/python nibomo.py
"""
import http.client
import json
import os
import ssl
import sys
import urllib.error
import urllib.request
from pathlib import Path

API_BASE = "https://api.nibomo.com/v1"
KEY_FILE = Path.home() / ".word2anki_nibomo_key"
LOGIN_COMMAND = f"{sys.executable} {Path(__file__).resolve()}"

# Nibomo accepts at most 100 rows per SQL statement, for reads and writes alike.
MAX_ROWS = 100


class NibomoError(Exception):
    def __init__(self, message: str, code: str | None = None):
        super().__init__(message)
        self.code = code


def _ssl_context() -> ssl.SSLContext:
    # python.org builds of Python ship without CA certificates on macOS, so
    # prefer the system trust store (truststore is installed along with mcp).
    try:
        import truststore
    except ImportError:
        return ssl.create_default_context()
    return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)


def _request(method: str, url: str, body: dict | None = None, key: str | None = None) -> dict:
    headers = {"Content-Type": "application/json", "User-Agent": "word2anki"}
    if key:
        headers["Authorization"] = f"ApiKey {key}"
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=60, context=_ssl_context()) as response:
            return json.load(response)["data"]
    except urllib.error.HTTPError as e:
        try:
            error = json.loads(e.read())["error"]
            code, message = error["code"], error["message"]
        except (ValueError, KeyError, TypeError):
            code, message = None, e.reason
        if e.code == 401 and key:
            message = f"Nibomo 登入已失效,請在終端機重新執行:{LOGIN_COMMAND}"
        raise NibomoError(f"Nibomo 回報錯誤({e.code}):{message}", code) from e
    except (OSError, http.client.HTTPException) as e:
        raise NibomoError(f"連不上 Nibomo:{e}") from e


def _load_key() -> str:
    if not KEY_FILE.exists():
        raise NibomoError(f"還沒登入 Nibomo,請先在終端機執行一次:{LOGIN_COMMAND}")
    return KEY_FILE.read_text(encoding="utf-8").strip()


def _save_key(key: str) -> None:
    fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(key + "\n")


def _query(key: str, sql: str) -> dict:
    return _request("POST", f"{API_BASE}/agent/sql/query", {"sql": sql}, key)


def _execute(key: str, sql: str) -> dict:
    return _request("POST", f"{API_BASE}/agent/sql/execute", {"sql": sql}, key)


def _quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _front(entry: dict) -> str:
    return _one_line(entry["word"])


def _back(entry: dict) -> str:
    # Nibomo renders Markdown. The answer comes first, then the example.
    return (
        f"**{_one_line(entry['definition'])}** *{_one_line(entry['pos'])}*\n\n"
        f"{_one_line(entry['example_en'])}\n\n"
        f"{_one_line(entry['example_zh'])}"
    )


def _match_keys(entry: dict) -> set[str]:
    return {_front(entry).lower(), _one_line(entry["lemma"]).lower()}


def _existing_fronts(key: str, entries: list[dict]) -> set[str]:
    """Which of these words (or their lemmas) already have a card in Nibomo."""
    wanted = sorted(set().union(*map(_match_keys, entries)))
    found: set[str] = set()
    for start in range(0, len(wanted), MAX_ROWS):
        values = ", ".join(map(_quote, wanted[start:start + MAX_ROWS]))
        offset = 0
        while True:
            page = _query(
                key,
                f"SELECT front_text FROM cards WHERE LOWER(front_text) IN ({values}) "
                f"ORDER BY card_id LIMIT {MAX_ROWS} OFFSET {offset}",
            )
            found |= {row["front_text"].lower() for row in page["rows"]}
            offset += len(page["rows"])
            if not page["hasMore"]:
                break
    return found


def send_entries(entries: list[dict], deck_name: str) -> dict:
    """Create one card per entry, skipping words Nibomo already has.

    Checking against Nibomo itself, rather than a local file, is what makes a
    retry after a dropped connection safe: a write can land even though its
    response never arrived.

    Returns {"card_count", "deck_name", "words", "skipped"}.
    """
    key = _load_key()
    deck_name = _one_line(deck_name)
    existing = _existing_fronts(key, entries) if entries else set()
    new_entries = [e for e in entries if not _match_keys(e) & existing]
    skipped = [e["word"] for e in entries if _match_keys(e) & existing]

    # A Nibomo deck is a saved tag filter, so cards join it by carrying its tag.
    statements_before = ""
    if new_entries:
        decks = _query(key, f"SELECT deck_id FROM decks WHERE name = {_quote(deck_name)} LIMIT 1")
        if not decks["rows"]:
            statements_before = (
                f"INSERT INTO decks (name, tags) VALUES ({_quote(deck_name)}, ({_quote(deck_name)}));\n"
            )

    sent: list[str] = []
    for start in range(0, len(new_entries), MAX_ROWS):
        batch = new_entries[start:start + MAX_ROWS]
        rows = ",\n".join(
            f"({_quote(_front(e))}, {_quote(_back(e))}, ({_quote(deck_name)}))" for e in batch
        )
        try:
            _execute(key, f"{statements_before}INSERT INTO cards (front_text, back_text, tags) VALUES\n{rows}")
        except NibomoError as e:
            raise NibomoError(
                f"{e}。已確認送出 {len(sent)} 張,其餘 {len(new_entries) - len(sent)} 張不確定。"
                "直接重送同一批即可,已經在 Nibomo 的字會自動略過。",
                e.code,
            ) from e
        statements_before = ""
        sent += [e["word"] for e in batch]

    return {"card_count": len(sent), "deck_name": deck_name, "words": sent, "skipped": skipped}


def delete_deck(deck_name: str, confirm_count: int | None = None) -> dict:
    """Delete a deck and every card carrying its tag.

    Nibomo keeps the cards when only the deck is deleted, so both must go.
    Nothing is deleted unless confirm_count equals the current card count.

    Returns {"deleted", "deck_name", "card_count", "words"}.
    """
    key = _load_key()
    deck_name = _one_line(deck_name)
    has_deck = f"name = {_quote(deck_name)}"
    has_tag = f"tags OVERLAP ({_quote(deck_name)})"

    cards: list[dict] = []
    while True:
        page = _query(
            key,
            f"SELECT card_id, front_text FROM cards WHERE {has_tag} "
            f"ORDER BY card_id LIMIT {MAX_ROWS} OFFSET {len(cards)}",
        )
        cards += page["rows"]
        if not page["hasMore"]:
            break
    decks = _query(key, f"SELECT deck_id FROM decks WHERE {has_deck} LIMIT 1")["rows"]
    if not cards and not decks:
        raise NibomoError(f"Nibomo 裡找不到牌組「{deck_name}」")

    result = {"deck_name": deck_name, "card_count": len(cards), "words": [c["front_text"] for c in cards]}
    if confirm_count != len(cards):
        return {"deleted": False, **result}

    # The deck goes last, so a failure partway leaves it there to retry.
    for start in range(0, len(cards), MAX_ROWS):
        ids = ", ".join(_quote(c["card_id"]) for c in cards[start:start + MAX_ROWS])
        _execute(key, f"DELETE FROM cards WHERE card_id IN ({ids})")
    if decks:
        _execute(key, f"DELETE FROM decks WHERE {has_deck}")
    return {"deleted": True, **result}


def _choose_workspace(key: str) -> str:
    workspaces = _request("GET", f"{API_BASE}/agent/workspaces?limit=100", key=key)["workspaces"]
    if not workspaces:
        return _request("POST", f"{API_BASE}/agent/workspaces", {"name": "Personal"}, key)["workspace"]["name"]

    chosen = next((w for w in workspaces if w["isSelected"]), workspaces[0])
    if len(workspaces) > 1:
        print("\n你有多個工作區:")
        for i, w in enumerate(workspaces, 1):
            print(f"  {i}. {w['name']}")
        answer = input(f"卡片要送到哪一個?輸入編號(直接按 Enter 用「{chosen['name']}」):").strip()
        if answer.isdigit() and 1 <= int(answer) <= len(workspaces):
            chosen = workspaces[int(answer) - 1]
    _request("POST", f"{API_BASE}/agent/workspaces/{chosen['workspaceId']}/select", key=key)
    return chosen["name"]


def login() -> None:
    auth = _request("GET", f"{API_BASE}/")["authentication"]
    email = input("Nibomo 帳號的 email:").strip()
    if not email:
        raise NibomoError("沒有輸入 email,先略過登入。")
    challenge = _request("POST", auth["sendCodeUrl"], {"email": email})
    while True:
        code = input("信箱收到的 8 位數驗證碼(3 分鐘內有效):").strip()
        try:
            created = _request(
                "POST",
                auth["verifyCodeUrl"],
                {"code": code, "otpSessionToken": challenge["otpSessionToken"], "label": "word2anki"},
            )
            break
        except NibomoError as e:
            if e.code != "OTP_CODE_INVALID":
                raise
            print("驗證碼不對,再輸入一次。")

    _save_key(created["apiKey"])
    print(f"\n✓ 登入完成,之後的卡片會送到工作區「{_choose_workspace(created['apiKey'])}」。")


if __name__ == "__main__":
    try:
        login()
    except NibomoError as e:
        sys.exit(f"✗ {e}")
    except (KeyboardInterrupt, EOFError):
        sys.exit("\n已取消。")
