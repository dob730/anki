"""
Pick vocabulary with any AI. Used by app.py.

Gemini, ChatGPT and Claude are called through their own APIs; anything else
through the OpenAI-compatible chat API that most providers offer (OpenRouter,
Grok, Ollama...). build_prompt and parse_reply also work on their own, for
people who paste the prompt and the answer by hand into an AI's website.
"""
import json
import os
import urllib.error
import urllib.request
from pathlib import Path

import anthropic

import nibomo
import vocab_core as core

KEYS_FILE = Path.home() / ".word2nibomo_ai_keys.json"

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
OPENAI_URL = "https://api.openai.com/v1/responses"
GEMINI_MODEL = "gemini-helium"  # has a free tier
OPENAI_MODEL = "gpt-6.1-terra"

FIELDS = core.TOOL["input_schema"]["properties"]["entries"]["items"]["properties"]
REQUIRED = core.TOOL["input_schema"]["properties"]["entries"]["items"]["required"]


class AIError(Exception):
    pass


def build_prompt(level: str, max_per_page: int, known: set[str] = frozenset()) -> str:
    rules = core.PICKING_RULES.format(
        known=", ".join(sorted(known)) or "(無)", level=level, max_per_page=max_per_page,
        phrase_rule=core.PHRASE_RULE,
    )
    fields = "\n".join(f"- {name}: {spec['description']}" for name, spec in FIELDS.items())
    example = {name: "..." for name in FIELDS} | {"keep_common": False}
    return (
        f"{rules}\n每個字的欄位:\n{fields}\n\n"
        "只輸出 JSON,放在一個程式碼區塊裡,不要有其他文字。格式:\n"
        + json.dumps({"entries": [example]}, ensure_ascii=False)
    )


def parse_reply(text: str) -> list[dict]:
    """Read the entries out of an AI's answer, ignoring any text around the JSON."""
    decoder = json.JSONDecoder()
    for start, char in enumerate(text):
        if char not in "{[":
            continue
        try:
            data, _ = decoder.raw_decode(text, start)
        except json.JSONDecodeError:
            continue
        rows = data.get("entries") if isinstance(data, dict) else data
        if not isinstance(rows, list):
            continue
        entries = [
            {**{f: str(row[f]).strip() for f in REQUIRED}, "keep_common": row.get("keep_common") is True}
            for row in rows
            if isinstance(row, dict) and all(str(row.get(f) or "").strip() for f in REQUIRED)
        ]
        if entries or not rows:
            return entries
    raise AIError("看不懂 AI 的回答。請確認整段都有貼上,或請 AI「照格式重新輸出 JSON」。")


def _post(url: str, headers: dict, body: dict) -> dict:
    request = urllib.request.Request(
        url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json", **headers}
    )
    try:
        with urllib.request.urlopen(request, timeout=180, context=nibomo._ssl_context()) as response:
            return json.load(response)
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read())
            detail = (detail[0] if isinstance(detail, list) else detail)["error"]
            detail = detail["message"] if isinstance(detail, dict) else str(detail)
        except (ValueError, KeyError, TypeError, IndexError):
            detail = str(e.reason)
        hint = {401: "金鑰不對。", 403: "這把金鑰沒有權限。", 429: "用太快或額度用完了,等一下再試。"}.get(e.code, "")
        raise AIError(f"{hint}AI 回報錯誤({e.code}):{detail}") from e
    except (OSError, ValueError) as e:
        raise AIError(f"連不上 AI:{e}") from e


def _gemini(chunk: dict, prompt: str, key: str) -> str:
    if chunk["type"] == "image":
        source = chunk["source"]
        content = {"type": "image", "data": source["data"], "mime_type": source["media_type"]}
    else:
        content = chunk
    reply = _post(
        GEMINI_URL,
        {"x-goog-api-key": key, "Api-Revision": "2026-05-20"},
        {"model": GEMINI_MODEL, "store": False, "input": [content, {"type": "text", "text": prompt}]},
    )
    return "".join(
        part.get("text", "")
        for step in reply.get("steps", []) if step.get("type") == "model_output"
        for part in step.get("content", []) if part.get("type") == "text"
    )


def _data_url(chunk: dict) -> str:
    return f"data:{chunk['source']['media_type']};base64,{chunk['source']['data']}"


def _openai(chunk: dict, prompt: str, key: str) -> str:
    if chunk["type"] == "image":
        content = {"type": "input_image", "image_url": _data_url(chunk)}
    else:
        content = {"type": "input_text", "text": chunk["text"]}
    reply = _post(
        OPENAI_URL,
        {"Authorization": f"Bearer {key}"},
        {
            "model": OPENAI_MODEL,
            "store": False,
            "input": [{"role": "user", "content": [content, {"type": "input_text", "text": prompt}]}],
        },
    )
    return "".join(
        part.get("text", "")
        for item in reply.get("output", []) if item.get("type") == "message"
        for part in item.get("content", []) if part.get("type") == "output_text"
    )


def _compatible(chunk: dict, prompt: str, key: str, url: str, model: str) -> str:
    if chunk["type"] == "image":
        content = {"type": "image_url", "image_url": {"url": _data_url(chunk)}}
    else:
        content = chunk
    reply = _post(
        url.rstrip("/") + "/chat/completions",
        {"Authorization": f"Bearer {key}"} if key else {},
        {"model": model, "messages": [{"role": "user", "content": [content, {"type": "text", "text": prompt}]}]},
    )
    try:
        return reply["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError) as e:
        raise AIError("這個服務的回答格式不相容。") from e


def pick(provider: str, chunk: dict, known: set[str], level: str, max_per_page: int, settings: dict) -> list[dict]:
    key = settings.get("key", "")
    if not key and provider != "other":
        raise AIError("還沒填 API 金鑰。")
    if provider == "claude":
        try:
            return core.extract_entries(
                anthropic.Anthropic(api_key=key), core.DEFAULT_MODEL, chunk, known, level, max_per_page
            )
        except anthropic.APIError as e:
            raise AIError(f"Claude 回報錯誤:{e}") from e
    prompt = build_prompt(level, max_per_page, known)
    if provider == "gemini":
        return parse_reply(_gemini(chunk, prompt, key))
    if provider == "openai":
        return parse_reply(_openai(chunk, prompt, key))
    if provider == "other":
        if not settings.get("url", "").startswith(("https://", "http://127.0.0.1", "http://localhost")):
            raise AIError("服務網址要用 https:// 開頭。")
        if not settings.get("model"):
            raise AIError("還沒填模型名稱。")
        return parse_reply(_compatible(chunk, prompt, key, settings["url"], settings["model"]))
    raise AIError(f"不認得的 AI:{provider}")


def load_settings() -> dict:
    try:
        return json.loads(KEYS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_settings(provider: str, settings: dict) -> None:
    fd = os.open(KEYS_FILE.with_suffix(".tmp"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(load_settings() | {provider: settings}, f)
    KEYS_FILE.with_suffix(".tmp").replace(KEYS_FILE)
