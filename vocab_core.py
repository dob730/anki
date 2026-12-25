"""
Shared logic for turning book pages / documents into Anki vocabulary cards.
Used by both make_anki_deck.py (CLI) and mcp_server.py (MCP tool).
"""
import base64
import hashlib
import os
from functools import cache
from pathlib import Path

import anthropic
import genanki
import pymupdf
from docx import Document

IMAGE_MEDIA_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
}

KEEP_COMMON_DESCRIPTION = (
    "程式會自動濾掉太常見的字。只有當這個字在文中是特殊、不常見的用法,"
    "或使用者直接指定要這個字時,才設為 true 來保留它;其他情況一律 false。"
)

# Frequency can't judge phrases, so the wording has to do the filtering.
PHRASE_RULE = (
    "片語只收慣用語,或無法從字面猜出意思的,例如 cut from the same cloth、devil's advocate;"
    "不要收 such as、at least、look after 這類基本片語,"
    "也不要收 long hours、family life 這類照字面就懂的組合"
)

TOOL = {
    "name": "emit_vocabulary",
    "description": "Emit the vocabulary extracted from the supplied content.",
    "input_schema": {
        "type": "object",
        "properties": {
            "entries": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "word": {"type": "string", "description": "詞在原文中的樣子"},
                        "lemma": {"type": "string", "description": "字典原形,全小寫,用於去重"},
                        "pos": {"type": "string", "description": "詞性縮寫,如 n./v./adj./adv./phr."},
                        "definition": {"type": "string", "description": "簡潔的繁體中文釋義"},
                        "example_en": {"type": "string", "description": "一句你自創、使用該詞的英文例句"},
                        "example_zh": {"type": "string", "description": "example_en 的繁體中文翻譯"},
                        "keep_common": {"type": "boolean", "description": KEEP_COMMON_DESCRIPTION},
                    },
                    "required": ["word", "lemma", "pos", "definition", "example_en", "example_zh"],
                },
            }
        },
        "required": ["entries"],
    },
}

PICKING_RULES = """你是英文學習卡片編輯。從附上的內容(可能是書頁圖片或純文字段落)中,\
找出值得做成單字卡的英文單字或片語。

規則:
- 讀者的英文程度是 CEFR {level}。只挑程度高於 {level}、讀者很可能還不會的字;\
{level} 以下的字一律跳過,除非它在文中有特殊、不常見的用法。
- 最多回傳 {max_per_page} 個,依值得學習的程度由高到低排列。這是上限,不必湊滿。
- {phrase_rule}。
- 跳過人名、地名等專有名詞。
- 跳過最基礎的高頻功能詞、代名詞、冠詞、極簡單單字(the/a/is/dog/cat 等),\
除非它在文中有特殊、不常見的用法。
- 不要挑選下列「已經學過」清單中出現的字根(lemma),就算它們又出現在這段內容裡: {known}
- 同一個字根在這段內容中只回傳一次。
- example_en 請自創一句完整例句示範用法,不要整句照抄原文。
- 如果這段內容沒有值得學習的生字,回傳空的 entries 陣列。
"""

PROMPT_TEMPLATE = PICKING_RULES + "\n只呼叫 emit_vocabulary 工具回傳結果,不要輸出其他文字。"

DEFAULT_MODEL = "claude-sonnet-5"

CEFR_LEVELS = ("A1", "A2", "B1", "B2", "C1", "C2")
# install.sh stores each user's own level in the Claude Desktop config.
DEFAULT_LEVEL = os.environ.get("VOCAB_LEVEL", "").strip().upper()
if DEFAULT_LEVEL not in CEFR_LEVELS:
    DEFAULT_LEVEL = "B2"
DEFAULT_MAX_PER_PAGE = 10

# Words scoring above this are too common to teach a reader of that level.
# Zipf scale: 7 is "the", 4 is once per 100,000 words, 0 is not in the data.
MAX_ZIPF = {"A1": 5.3, "A2": 4.9, "B1": 4.5, "B2": 4.0, "C1": 3.7, "C2": 3.5}

DEFAULT_SEEN_FILE = Path.home() / ".word2nibomo_seen_words.txt"

# An excerpt of wordfreq, whose full data is a 57 MB download. It only holds
# words scoring above 3.5, so a threshold below that needs a longer list.
COMMON_WORDS_FILE = Path(__file__).with_name("common_words.tsv")


def load_seen(path: Path) -> set[str]:
    if not path.exists():
        return set()
    return {line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()}


def save_seen(path: Path, seen: set[str]) -> None:
    path.write_text("\n".join(sorted(seen)) + "\n", encoding="utf-8")


def chunk_text(text: str, max_chars: int = 6000) -> list[str]:
    paras = [p for p in text.split("\n") if p.strip()]
    chunks, cur = [], ""
    for p in paras:
        if len(cur) + len(p) + 1 > max_chars and cur:
            chunks.append(cur)
            cur = p
        else:
            cur = f"{cur}\n{p}" if cur else p
    if cur:
        chunks.append(cur)
    return chunks or [text]


def image_chunk(data: bytes, media_type: str) -> dict:
    return {
        "type": "image",
        "source": {"type": "base64", "media_type": media_type, "data": base64.b64encode(data).decode()},
    }


def chunks_for_file(path: Path) -> list[dict]:
    ext = path.suffix.lower()
    if ext in IMAGE_MEDIA_TYPES:
        return [image_chunk(path.read_bytes(), IMAGE_MEDIA_TYPES[ext])]

    if ext in (".txt", ".md"):
        return [{"type": "text", "text": t} for t in chunk_text(path.read_text(encoding="utf-8"))]

    if ext == ".docx":
        text = "\n".join(p.text for p in Document(str(path)).paragraphs)
        return [{"type": "text", "text": t} for t in chunk_text(text)]

    if ext == ".pdf":
        chunks = []
        with pymupdf.open(str(path)) as doc:
            for page in doc:
                text = page.get_text().strip()
                if len(text) > 20:
                    # One chunk per page, so the per-page limit really is per page.
                    chunks.append({"type": "text", "text": text})
                else:
                    png_bytes = page.get_pixmap(dpi=200).tobytes("png")
                    chunks.append(image_chunk(png_bytes, "image/png"))
        return chunks

    raise ValueError(f"不支援的檔案類型: {path}")


def extract_entries(
    client: anthropic.Anthropic,
    model: str,
    chunk: dict,
    known: set[str],
    level: str = DEFAULT_LEVEL,
    max_per_page: int = DEFAULT_MAX_PER_PAGE,
) -> list[dict]:
    prompt = PROMPT_TEMPLATE.format(
        known=", ".join(sorted(known)) or "(無)", level=level, max_per_page=max_per_page,
        phrase_rule=PHRASE_RULE,
    )
    message = client.messages.create(
        model=model,
        max_tokens=4096,
        tools=[TOOL],
        tool_choice={"type": "tool", "name": "emit_vocabulary"},
        messages=[{"role": "user", "content": [chunk, {"type": "text", "text": prompt}]}],
    )
    for block in message.content:
        if block.type == "tool_use":
            return block.input.get("entries", [])
    return []


def build_deck(entries: list[dict], deck_name: str) -> genanki.Deck:
    model = genanki.Model(
        1607392319,
        "Word2Anki Vocabulary",
        fields=[{"name": n} for n in ("Word", "POS", "Definition", "ExampleEn", "ExampleZh")],
        templates=[
            {
                "name": "Card 1",
                "qfmt": "<div style='font-size:28px'>{{Word}}</div><div style='color:#888'>{{POS}}</div>",
                "afmt": "{{FrontSide}}<hr id=answer>"
                        "<div style='font-size:20px'>{{Definition}}</div>"
                        "<div style='margin-top:12px'>{{ExampleEn}}</div>"
                        "<div style='color:#888'>{{ExampleZh}}</div>",
            }
        ],
    )
    deck_id = int(hashlib.md5(deck_name.encode()).hexdigest()[:8], 16)
    deck = genanki.Deck(deck_id, deck_name)
    for e in entries:
        deck.add_note(
            genanki.Note(
                model=model,
                fields=[e["word"], e["pos"], e["definition"], e["example_en"], e["example_zh"]],
            )
        )
    return deck


@cache
def _common_words() -> dict[str, float]:
    lines = COMMON_WORDS_FILE.read_text(encoding="utf-8").splitlines()
    pairs = (line.split("\t") for line in lines if not line.startswith("#"))
    return {word: float(score) for word, score in pairs}


def is_too_common(entry: dict, level: str = DEFAULT_LEVEL) -> bool:
    if entry.get("keep_common"):
        return False
    lemma = entry["lemma"].strip()
    # Phrases are made of common words, so their score says nothing useful.
    if not lemma.isalpha():
        return False
    return _common_words().get(lemma.lower(), 0.0) > MAX_ZIPF[level]


def split_common(entries: list[dict], level: str = DEFAULT_LEVEL) -> tuple[list[dict], list[str]]:
    """Separate entries worth keeping from words too common for this level."""
    kept, too_common = [], []
    for e in entries:
        if is_too_common(e, level):
            too_common.append(e["word"])
        else:
            kept.append(e)
    return kept, too_common


def dedupe_entries(entries: list[dict], known: set[str]) -> list[dict]:
    """Drop entries whose lemma is already known, or repeated within entries."""
    result, seen_lemmas = [], set()
    for e in entries:
        lemma = e["lemma"].lower()
        if lemma in known or lemma in seen_lemmas:
            continue
        seen_lemmas.add(lemma)
        result.append(e)
    return result


def write_deck(entries: list[dict], deck_name: str, out_path: Path, seen_file: Path) -> dict:
    """Dedupe against seen_file, write the .apkg if there's anything new, and
    record the new lemmas. Returns {"card_count", "out_path", "words"}."""
    known = load_seen(seen_file)
    new_entries = dedupe_entries(entries, known)
    if not new_entries:
        return {"card_count": 0, "out_path": None, "words": []}

    build_deck(new_entries, deck_name).write_to_file(str(out_path))
    save_seen(seen_file, known | {e["lemma"].lower() for e in new_entries})
    return {
        "card_count": len(new_entries),
        "out_path": str(out_path),
        "words": [e["word"] for e in new_entries],
    }


def make_deck_from_files(
    input_paths: list[Path],
    deck_name: str,
    out_path: Path,
    seen_file: Path,
    model: str = DEFAULT_MODEL,
    client: anthropic.Anthropic | None = None,
    level: str = DEFAULT_LEVEL,
    max_per_page: int = DEFAULT_MAX_PER_PAGE,
) -> dict:
    """End-to-end: extract vocab from files (via the Claude API), then write_deck.

    level is the reader's CEFR level; only words above it are picked.
    max_per_page caps cards per image or PDF page, or per ~6000-character
    section for formats without pages (txt/md/docx).

    Returns {"card_count", "out_path", "words", "too_common"}.
    """
    if level not in CEFR_LEVELS:
        raise ValueError(f"不支援的程度: {level}(可用: {', '.join(CEFR_LEVELS)})")
    if max_per_page < 1:
        raise ValueError("每頁上限必須至少是 1")

    client = client or anthropic.Anthropic()
    known = load_seen(seen_file)

    all_entries: list[dict] = []
    too_common: set[str] = set()
    seen_this_run: set[str] = set()
    for path in input_paths:
        for chunk in chunks_for_file(path):
            already = known | seen_this_run
            entries = extract_entries(client, model, chunk, already, level, max_per_page)
            entries, common = split_common(entries, level)
            too_common |= {w.lower() for w in common}
            # The prompt asks for the limit too, but the model may overshoot it.
            new_entries = dedupe_entries(entries, already)[:max_per_page]
            seen_this_run |= {e["lemma"].lower() for e in new_entries}
            all_entries.extend(new_entries)

    result = write_deck(all_entries, deck_name, out_path, seen_file)
    return {**result, "too_common": sorted(too_common)}
