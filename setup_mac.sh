#!/usr/bin/env bash
# One-shot setup for macOS: install dependencies into a local venv and
# register the word2anki MCP server with Claude Desktop.
#
#   bash setup_mac.sh
#
# Safe to re-run. Your existing claude_desktop_config.json is backed up and
# merged (other MCP servers you already have are left alone).
set -euo pipefail

API_KEY=""
while [ $# -gt 0 ]; do
  case "$1" in
    --api-key)
      API_KEY="${2:-}"
      if [ -z "$API_KEY" ]; then
        echo "--api-key 後面要接金鑰" >&2
        exit 1
      fi
      shift 2
      ;;
    -h|--help)
      sed -n '2,8p' "${BASH_SOURCE[0]}"
      exit 0
      ;;
    *)
      echo "未知的參數: $1" >&2
      exit 1
      ;;
  esac
done

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="$REPO_DIR/.venv"
CONFIG_DIR="$HOME/Library/Application Support/Claude"
CONFIG_FILE="$CONFIG_DIR/claude_desktop_config.json"

echo "==> 建立 venv 並安裝套件 ($VENV_DIR)"
python3 -m venv "$VENV_DIR"
"$VENV_DIR/bin/pip" install --quiet --upgrade pip
"$VENV_DIR/bin/pip" install --quiet -r "$REPO_DIR/requirements.txt"

echo "==> 註冊 MCP server 到 Claude Desktop"
mkdir -p "$CONFIG_DIR"
if [ -f "$CONFIG_FILE" ]; then
  BACKUP="$CONFIG_FILE.backup.$(date +%Y%m%d%H%M%S)"
  cp "$CONFIG_FILE" "$BACKUP"
  echo "    既有設定已備份到: $BACKUP"
else
  echo '{}' > "$CONFIG_FILE"
fi

VENV_PYTHON="$VENV_DIR/bin/python3" \
SERVER_SCRIPT="$REPO_DIR/mcp_server.py" \
CONFIG_FILE="$CONFIG_FILE" \
API_KEY="$API_KEY" \
"$VENV_DIR/bin/python3" <<'PYTHON'
import json
import os
from pathlib import Path

config_file = Path(os.environ["CONFIG_FILE"])
try:
    config = json.loads(config_file.read_text(encoding="utf-8") or "{}")
except json.JSONDecodeError:
    raise SystemExit(f"設定檔不是合法的 JSON,請先修正或刪除: {config_file}")

servers = config.setdefault("mcpServers", {})
# Keep an API key you already configured (only needed for make_vocab_deck),
# unless this run supplies a new one via --api-key.
env = dict(servers.get("word2anki", {}).get("env", {}))
if os.environ.get("API_KEY"):
    env["ANTHROPIC_API_KEY"] = os.environ["API_KEY"]

servers["word2anki"] = {
    "command": os.environ["VENV_PYTHON"],
    "args": [os.environ["SERVER_SCRIPT"]],
}
if env:
    servers["word2anki"]["env"] = env

config_file.write_text(json.dumps(config, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
print(f"    已寫入: {config_file}")
PYTHON

cat <<EOF

==> 完成

接下來:
  1. 完全結束 Claude Desktop 再重新開啟(不是關視窗,是整個離開)
  2. 對話裡把書頁照片拖進去,說「把這張圖的生字做成 Book::Ch1 的牌組」
  3. 產生的 .apkg 匯入 Anki

若要用 make_vocab_deck 批次處理硬碟上整本書的檔案,需要 API key,執行:
  bash setup_mac.sh --api-key sk-ant-...
或自行在 $CONFIG_FILE 的 word2anki 區塊加上:
  "env": { "ANTHROPIC_API_KEY": "sk-ant-..." }

命令列用法(不透過 Claude Desktop):
  $VENV_DIR/bin/python3 $REPO_DIR/word2anki.py 檔案.pdf -d "Book::Ch1"
EOF
