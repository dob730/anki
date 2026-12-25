#!/usr/bin/env python3
"""
Turn book pages (images) or electronic documents (.txt/.md/.pdf/.docx)
into an Anki deck (.apkg) of vocabulary cards.

Usage:
    export ANTHROPIC_API_KEY=sk-...
    python make_anki_deck.py chapter1.pdf photo_of_page.jpg -d "Book: Sapiens Ch1"

Repeated runs against the same --seen-file skip words you already made
cards for, so you can feed in a book chapter by chapter over time.
"""
import argparse
import sys
from pathlib import Path

import vocab_core as core


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("inputs", nargs="+", type=Path, help="圖片(jpg/png/webp/gif)或文件(txt/md/pdf/docx)")
    ap.add_argument("-d", "--deck", required=True, help="Anki 牌組名稱,例如 'Book::Sapiens::Ch1'")
    ap.add_argument("-o", "--out", type=Path, help="輸出 .apkg 路徑(預設依牌組名稱產生)")
    ap.add_argument("--seen-file", type=Path, default=Path("seen_words.txt"), help="已學過字根的記錄檔,用於跨次去重")
    ap.add_argument("--model", default=core.DEFAULT_MODEL)
    ap.add_argument("--level", type=str.upper, choices=core.CEFR_LEVELS, default=core.DEFAULT_LEVEL,
                    help="你的 CEFR 程度,只挑高於這個程度的字(預設 %(default)s)")
    ap.add_argument("--max-per-page", type=int, default=core.DEFAULT_MAX_PER_PAGE,
                    help="每頁最多幾張卡;txt/md/docx 以每段約 6000 字元計(預設 %(default)s)")
    args = ap.parse_args()
    if args.max_per_page < 1:
        ap.error("--max-per-page 必須至少是 1")

    out_path = args.out or Path(args.deck.replace("::", "_").replace(" ", "_") + ".apkg")
    for path in args.inputs:
        print(f"[{path.name}] 讀取中...", file=sys.stderr)

    result = core.make_deck_from_files(
        args.inputs, args.deck, out_path, args.seen_file, args.model,
        level=args.level, max_per_page=args.max_per_page,
    )

    if result["card_count"] == 0:
        print("沒有找到新的生字,沒有產生牌組。", file=sys.stderr)
        return

    print(f"完成: {result['card_count']} 張卡 -> {result['out_path']}", file=sys.stderr)


if __name__ == "__main__":
    main()
