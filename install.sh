#!/usr/bin/env bash
#
# word2anki 一鍵安裝(macOS)
#
#   bash install.sh
#
# 會做三件事:下載專案、建立 Python 環境裝好套件、把工具註冊到 Claude Desktop。
# 可以重複執行。既有的 Claude Desktop 設定會先備份再合併,不會蓋掉你其他的設定。
set -euo pipefail

# 只有要用 make_vocab_deck 批次處理整本書時才需要 API key,平常用不到。
API_KEY=""
while [ $# -gt 0 ]; do
  case "$1" in
    --api-key)
      API_KEY="${2:-}"
      [ -n "$API_KEY" ] || { echo "--api-key 後面要接金鑰" >&2; exit 1; }
      shift 2
      ;;
    -h|--help)
      sed -n '2,8p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      echo "不認得的參數:$1" >&2
      exit 1
      ;;
  esac
done

REPO_URL="https://github.com/dob730/anki.git"
INSTALL_DIR="${INSTALL_DIR:-$HOME/Documents/anki}"
CONFIG_DIR="$HOME/Library/Application Support/Claude"
CONFIG_FILE="$CONFIG_DIR/claude_desktop_config.json"

say()  { printf '%s\n' "$*"; }
die()  { printf '\n✗ %s\n' "$*" >&2; exit 1; }

[ "$(uname)" = "Darwin" ] || die "這支腳本只支援 macOS。Windows 請照說明網頁上的手動步驟設定。"

# --- 1. 找到專案(已經 clone 過就用現有的,否則下載) ---
SCRIPT_DIR=""
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
  SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi

if [ -n "$SCRIPT_DIR" ] && [ -f "$SCRIPT_DIR/mcp_server.py" ]; then
  REPO_DIR="$SCRIPT_DIR"
  say "==> 使用現有專案:$REPO_DIR"
else
  command -v git >/dev/null 2>&1 || die "找不到 git,請先在終端機執行:xcode-select --install"
  if [ -d "$INSTALL_DIR/.git" ]; then
    say "==> 更新現有專案:$INSTALL_DIR"
    git -C "$INSTALL_DIR" pull --ff-only >/dev/null 2>&1 || say "    (沒更新到,繼續用現有版本)"
  else
    say "==> 下載專案到 $INSTALL_DIR"
    mkdir -p "$(dirname "$INSTALL_DIR")"
    git clone --depth 1 "$REPO_URL" "$INSTALL_DIR" >/dev/null 2>&1 \
      || die "下載失敗。可能是這個 GitHub 專案還沒設成公開,或是網路不通。"
  fi
  REPO_DIR="$INSTALL_DIR"
fi

# --- 2. Python 環境 ---
command -v python3 >/dev/null 2>&1 || die "找不到 python3,請先在終端機執行:xcode-select --install"

say "==> 建立 Python 環境並安裝套件(第一次大約需要一到兩分鐘)"
python3 -m venv "$REPO_DIR/.venv"
"$REPO_DIR/.venv/bin/pip" install --quiet --upgrade pip
"$REPO_DIR/.venv/bin/pip" install --quiet -r "$REPO_DIR/requirements.txt"

# --- 3. 註冊到 Claude Desktop ---
say "==> 設定 Claude Desktop"
mkdir -p "$CONFIG_DIR"
if [ -f "$CONFIG_FILE" ]; then
  BACKUP="$CONFIG_FILE.backup.$(date +%Y%m%d%H%M%S)"
  cp "$CONFIG_FILE" "$BACKUP"
  say "    原設定已備份:$(basename "$BACKUP")"
else
  printf '{}' > "$CONFIG_FILE"
fi

CONFIG_FILE="$CONFIG_FILE" REPO_DIR="$REPO_DIR" API_KEY="$API_KEY" "$REPO_DIR/.venv/bin/python" <<'PYEOF'
import json, os, sys
from pathlib import Path

cfg = Path(os.environ["CONFIG_FILE"])
repo = os.environ["REPO_DIR"]
try:
    config = json.loads(cfg.read_text(encoding="utf-8") or "{}")
except json.JSONDecodeError:
    sys.exit(f"✗ Claude Desktop 的設定檔不是合法的 JSON,請先修好或刪掉:{cfg}")

servers = config.setdefault("mcpServers", {})
env = dict(servers.get("word2anki", {}).get("env", {}))
if os.environ.get("API_KEY"):
    env["ANTHROPIC_API_KEY"] = os.environ["API_KEY"]

servers["word2anki"] = {
    "command": f"{repo}/.venv/bin/python",
    "args": [f"{repo}/mcp_server.py"],
}
if env:
    servers["word2anki"]["env"] = env

cfg.write_text(json.dumps(config, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
PYEOF

# --- 4. 檢查其他需要的 App ---
MISSING=""
[ -d "/Applications/Claude.app" ] || MISSING="$MISSING\n    · Claude Desktop — https://claude.ai/download"
[ -d "/Applications/Anki.app" ]   || MISSING="$MISSING\n    · Anki — https://apps.ankiweb.net"

say ""
say "✓ 安裝完成"
say ""
if [ -n "$MISSING" ]; then
  say "還缺這些 App,裝好再用:"
  printf "%b\n" "$MISSING"
  say ""
fi
say "接下來:"
say "    1. 完全結束 Claude Desktop 再重開(按 Cmd+Q,不是只關視窗)"
say "    2. 開新對話,把課本某一頁的照片拖進去"
say "    3. 跟它說「把這頁的生字做成 Anki 卡片」,它會產生一個 .apkg 牌組檔"
say "    4. 到「下載」資料夾把那個 .apkg 點兩下,Anki 就會匯入"
say ""
