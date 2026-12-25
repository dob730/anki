#!/usr/bin/env python3
"""
MCP server exposing word2nibomo as tools, so Claude Desktop / Claude Code
can turn book pages or documents into an Anki deck directly from chat.

Two ways to use it:

1. Drag/attach a photo straight into the chat. Claude can already read the
   image itself (no API key needed for this) - just ask it to pick out the
   vocabulary and call `build_deck_from_entries` with what it found.
2. Point it at files already on disk (a whole scanned book, PDFs, docx...)
   and call `make_vocab_deck` - this has the server itself call the Claude
   API to do the reading, so it needs ANTHROPIC_API_KEY configured.

`send_to_nibomo` takes the same entries as `build_deck_from_entries` but puts
the cards straight into the Nibomo app instead of writing a file. Run
nibomo.py once in a terminal to log in first.

Setup (Claude Desktop, claude_desktop_config.json):
    {
      "mcpServers": {
        "word2nibomo": {
          "command": "python3",
          "args": ["/absolute/path/to/mcp_server.py"],
          "env": {"ANTHROPIC_API_KEY": "sk-ant-..."}
        }
      }
    }
"""
from pathlib import Path
from typing import Annotated, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field

import nibomo
import vocab_core as core

mcp = MCPServer("word2nibomo")

DEFAULT_SEEN_FILE = core.DEFAULT_SEEN_FILE
DEFAULT_OUT_DIR = Path.home() / "Downloads"


class VocabEntry(BaseModel):
    word: str = Field(description="詞在原文中的樣子")
    lemma: str = Field(description="字典原形,全小寫,用於去重")
    pos: str = Field(description="詞性縮寫,如 n./v./adj./adv./phr.")
    definition: str = Field(description="簡潔的繁體中文釋義")
    example_en: str = Field(description="一句自創、使用該詞的英文例句")
    example_zh: str = Field(description="example_en 的繁體中文翻譯")
    keep_common: bool = Field(default=False, description=core.KEEP_COMMON_DESCRIPTION)


# When Claude picks the words itself, the tool schema is the only place it can
# learn the user's standard, so the defaults are spelled out here.
PickedEntries = Annotated[
    list[VocabEntry],
    Field(
        description=(
            f"生字清單。挑字標準(使用者在對話中另有要求時,以使用者為準):"
            f"使用者的英文程度是 CEFR {core.DEFAULT_LEVEL},只挑高於這個程度的字,"
            f"除非較簡單的字在文中有特殊用法;每頁最多 {core.DEFAULT_MAX_PER_PAGE} 個,"
            f"優先挑最值得學的,寧缺勿濫,不必湊滿;{core.PHRASE_RULE};跳過人名、地名等專有名詞。"
            "使用者直接指定的字一律收錄,不受以上限制,並把 keep_common 設為 true。"
        )
    ),
]


def _resolve(out_path: str | None, seen_file: str | None, deck_name: str) -> tuple[Path, Path]:
    if out_path:
        resolved_out = Path(out_path).expanduser()
    else:
        # The host launches this server with an unpredictable working directory,
        # so a relative default would drop the deck somewhere the user can't find.
        filename = deck_name.replace("::", "_").replace(" ", "_") + ".apkg"
        resolved_out = DEFAULT_OUT_DIR / filename
    resolved_out.parent.mkdir(parents=True, exist_ok=True)
    resolved_seen = Path(seen_file).expanduser() if seen_file else DEFAULT_SEEN_FILE
    return resolved_out, resolved_seen


@mcp.tool()
def build_deck_from_entries(
    entries: PickedEntries,
    deck_name: str,
    out_path: str | None = None,
    seen_file: str | None = None,
) -> dict:
    """把已經整理好的生字清單包成 Anki .apkg 牌組。

    只有使用者明確說要 Anki 或 .apkg 檔案時才用這個;一般要做單字卡時用 send_to_nibomo。

    用途:你(Claude)已經直接看過使用者貼在對話裡的圖片或文字、自己挑出生字、
    寫好釋義和例句了,不需要再呼叫任何 API,直接把整理好的清單丟進這個工具產生檔案。

    Args:
        entries: 生字清單,每筆需包含 word/lemma/pos/definition/example_en/example_zh。
        deck_name: Anki 牌組名稱,可用 '::' 做巢狀牌組,例如 'Book::Sapiens::Ch1'。
        out_path: 輸出 .apkg 的路徑,不填則依牌組名稱存到使用者的「下載」資料夾。
        seen_file: 記錄已學過字根的檔案路徑,用於跨次去重;不填則用固定的家目錄檔案。

    Returns:
        {"card_count": 新卡片數, "out_path": 產生的檔案路徑, "words": 新字清單, "too_common": 太常見而濾掉的字}。
        card_count 為 0 代表這批字都已經學過或太常見,沒有產生檔案。
    """
    resolved_out, resolved_seen = _resolve(out_path, seen_file, deck_name)
    entry_dicts, too_common = core.split_common([e.model_dump() for e in entries])
    result = core.write_deck(entry_dicts, deck_name, resolved_out, resolved_seen)
    return {**result, "too_common": too_common}


@mcp.tool()
def send_to_nibomo(entries: PickedEntries, deck_name: str) -> dict:
    """把已經整理好的生字清單直接送進 Nibomo App,iPhone 和 Mac 同步後就能複習,不產生檔案。

    用途:使用者要做單字卡時預設用這個,不必再問要哪一種。只有使用者明確說要 Anki 檔案時,
    才改用 build_deck_from_entries。
    已經在 Nibomo 裡的字會自動略過。以前只做過 Anki 卡片的字不算,照樣會送。
    失敗時重送同一批是安全的,不會產生重複的卡片。

    Args:
        entries: 生字清單,每筆需包含 word/lemma/pos/definition/example_en/example_zh。
        deck_name: Nibomo 牌組名稱,沒有的話會自動建立。使用者沒指定時,直接照頁面上的單元編號和標題取,
            例如 'Unit 3 Travel stories',不用問使用者。

    Returns:
        {"card_count": 新卡片數, "deck_name": 牌組名稱, "words": 送出的字, "skipped": 已存在而略過的字,
        "too_common": 太常見而濾掉的字}。
    """
    kept, too_common = core.split_common([e.model_dump() for e in entries])
    entry_dicts = core.dedupe_entries(kept, set())
    try:
        result = nibomo.send_entries(entry_dicts, deck_name)
    except nibomo.NibomoError as e:
        # Only ToolError messages reach the client; other exceptions are masked.
        raise ToolError(str(e)) from e
    known = core.load_seen(DEFAULT_SEEN_FILE)
    core.save_seen(DEFAULT_SEEN_FILE, known | {e["lemma"].lower() for e in entry_dicts})
    return {**result, "too_common": too_common}


@mcp.tool()
def delete_nibomo_deck(deck_name: str, confirm_count: int | None = None) -> dict:
    """永久刪除 Nibomo 的一個牌組,連同裡面所有的卡片和複習進度,無法復原。

    先不帶 confirm_count 呼叫一次,只會回報牌組裡有哪些卡片,不會刪除。
    使用者確認要刪這個牌組和這個張數後,再把張數填進 confirm_count 真正刪除。

    Args:
        deck_name: 牌組名稱,要和 Nibomo 裡的完全一樣。
        confirm_count: 使用者確認要刪除的卡片張數;和實際張數不同就不會刪。

    Returns:
        {"deleted": 是否已刪除, "deck_name": 牌組名稱, "card_count": 卡片數, "words": 卡片上的字}。
    """
    try:
        return nibomo.delete_deck(deck_name, confirm_count)
    except nibomo.NibomoError as e:
        raise ToolError(str(e)) from e


@mcp.tool()
def make_vocab_deck(
    file_paths: list[str],
    deck_name: str,
    out_path: str | None = None,
    seen_file: str | None = None,
    level: Literal["A1", "A2", "B1", "B2", "C1", "C2"] = core.DEFAULT_LEVEL,
    max_per_page: Annotated[int, Field(ge=1)] = core.DEFAULT_MAX_PER_PAGE,
) -> dict:
    """從硬碟上的書頁圖片或文件(pdf/docx/txt/md/jpg/png/webp/gif)萃取生字,
    產生 Anki .apkg 牌組。這個工具會自己呼叫 Claude API 處理每一頁,
    適合一次丟一整批檔案(例如整本書掃描頁),需要設定 ANTHROPIC_API_KEY。

    Args:
        file_paths: 本機檔案的絕對路徑清單。
        deck_name: Anki 牌組名稱,可用 '::' 做巢狀牌組,例如 'Book::Sapiens::Ch1'。
        out_path: 輸出 .apkg 的路徑,不填則依牌組名稱存到使用者的「下載」資料夾。
        seen_file: 記錄已學過字根的檔案路徑,用於跨次去重;不填則用固定的家目錄檔案。
        level: 使用者的 CEFR 英文程度,只挑高於這個程度的字。
        max_per_page: 每頁最多幾張卡。圖片和 PDF 以頁計;txt/md/docx 沒有頁,以每段約 6000 字元計。

    Returns:
        {"card_count": 新卡片數, "out_path": 產生的檔案路徑, "words": 新字清單, "too_common": 太常見而濾掉的字}。
    """
    paths = [Path(p).expanduser() for p in file_paths]
    missing = [str(p) for p in paths if not p.exists()]
    if missing:
        raise FileNotFoundError(f"找不到檔案: {', '.join(missing)}")

    resolved_out, resolved_seen = _resolve(out_path, seen_file, deck_name)
    return core.make_deck_from_files(
        paths, deck_name, resolved_out, resolved_seen, level=level, max_per_page=max_per_page
    )


@mcp.tool()
def list_known_words(seen_file: str | None = None) -> list[str]:
    """列出目前已經記錄為「學過」的字根清單(不會再被做成新卡片的字)。"""
    resolved_seen = Path(seen_file).expanduser() if seen_file else DEFAULT_SEEN_FILE
    return sorted(core.load_seen(resolved_seen))


if __name__ == "__main__":
    mcp.run()
