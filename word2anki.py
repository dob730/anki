#!/usr/bin/env python3
"""
Turn book pages (images) or electronic documents (.txt/.md/.pdf/.docx)
into an Anki deck (.apkg) of vocabulary cards.

Usage:
    export ANTHROPIC_API_KEY=sk-...
    python word2anki.py chapter1.pdf photo_of_page.jpg -d "Book: Sapiens Ch1"

Repeated runs against the same --seen-file skip words you already made
cards for, so you can feed in a book chapter by chapter over time.
"""
import argparse
import base64
import hashlib
import json
import sys
from pathlib import Path

import anthropic
import pymupdf
import genanki
from docx import Document

IMAGE_MEDIA_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
}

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
                    },
                    "required": ["word", "lemma", "pos", "definition", "example_en", "example_zh"],
                },
            }
        },
        "required": ["entries"],
    },
}

PROMPT_TEMPLATE = """你是英文學習卡片編輯。從附上的內容(可能是書頁圖片或純文字段落)中,\
找出值得做成單字卡的英文單字或片語。

規則:
- 跳過最基礎的高頻功能詞、代名詞、冠詞、極簡單單字(the/a/is/dog/cat 等),\
除非它在文中有特殊、不常見的用法。
- 不要挑選下列「已經學過」清單中出現的字根(lemma),就算它們又出現在這段內容裡: {known}
- 同一個字根在這段內容中只回傳一次。
- example_en 請自創一句完整例句示範用法,不要整句照抄原文。
- 如果這段內容沒有值得學習的生字,回傳空的 entries 陣列。

只呼叫 emit_vocabulary 工具回傳結果,不要輸出其他文字。"""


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
                    chunks.extend({"type": "text", "text": t} for t in chunk_text(text))
                else:
                    png_bytes = page.get_pixmap(dpi=200).tobytes("png")
                    chunks.append(image_chunk(png_bytes, "image/png"))
        return chunks

    raise ValueError(f"不支援的檔案類型: {path}")


def extract_entries(client: anthropic.Anthropic, model: str, chunk: dict, known: set[str]) -> list[dict]:
    prompt = PROMPT_TEMPLATE.format(known=", ".join(sorted(known)) or "(無)")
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


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("inputs", nargs="+", type=Path, help="圖片(jpg/png/webp/gif)或文件(txt/md/pdf/docx)")
    ap.add_argument("-d", "--deck", required=True, help="Anki 牌組名稱,例如 'Book::Sapiens::Ch1'")
    ap.add_argument("-o", "--out", type=Path, help="輸出 .apkg 路徑(預設依牌組名稱產生)")
    ap.add_argument("--seen-file", type=Path, default=Path("seen_words.txt"), help="已學過字根的記錄檔,用於跨次去重")
    ap.add_argument("--model", default="claude-sonnet-5")
    args = ap.parse_args()

    out_path = args.out or Path(args.deck.replace("::", "_").replace(" ", "_") + ".apkg")
    known = load_seen(args.seen_file)
    client = anthropic.Anthropic()

    all_entries: list[dict] = []
    seen_this_run: set[str] = set()
    for path in args.inputs:
        chunks = chunks_for_file(path)
        print(f"[{path.name}] {len(chunks)} 個片段送出處理...", file=sys.stderr)
        for chunk in chunks:
            for entry in extract_entries(client, args.model, chunk, known | seen_this_run):
                lemma = entry["lemma"].lower()
                if lemma in known or lemma in seen_this_run:
                    continue
                seen_this_run.add(lemma)
                all_entries.append(entry)

    if not all_entries:
        print("沒有找到新的生字,沒有產生牌組。", file=sys.stderr)
        return

    build_deck(all_entries, args.deck).write_to_file(str(out_path))
    save_seen(args.seen_file, known | seen_this_run)
    print(f"完成: {len(all_entries)} 張卡 -> {out_path}", file=sys.stderr)


if __name__ == "__main__":
    main()
