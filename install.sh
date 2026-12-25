#!/usr/bin/env bash
#
# word2nibomo 一鍵安裝(macOS)。在終端機貼上這一行:
#
#   curl -fsSL https://raw.githubusercontent.com/dob730/anki/HEAD/install.sh | bash
#
# 直接帶英文程度(例如 B1),就不會再問:
#
#   curl -fsSL https://raw.githubusercontent.com/dob730/anki/HEAD/install.sh | bash -s -- --level B1
#
# 會做四件事:下載專案、建立 Python 環境裝好套件、在桌面放捷徑並註冊到 Claude Desktop、登入 Nibomo。
# 不需要先裝 git 或 Python。可以重複執行,重跑就是更新。
# 既有的 Claude Desktop 設定會先備份再合併,不會蓋掉你其他的設定。
set -euo pipefail

REPO_URL="https://github.com/dob730/anki"
TARBALL_URL="${TARBALL_URL:-$REPO_URL/archive/HEAD.tar.gz}"
# Not in Documents: iCloud may sync it, and macOS makes each app ask to read it.
# Earlier versions used other folders, so keep updating that copy if it exists.
if [ -z "${INSTALL_DIR:-}" ]; then
  INSTALL_DIR="$HOME/word2nibomo"
  for old_dir in "$HOME/Documents/anki" "$HOME/word2anki"; do
    [ ! -f "$old_dir/mcp_server.py" ] || INSTALL_DIR="$old_dir"
  done
fi
CONFIG_DIR="$HOME/Library/Application Support/Claude"
CONFIG_FILE="$CONFIG_DIR/claude_desktop_config.json"
NIBOMO_KEY="$HOME/.word2nibomo_key"
PYTHON_DIRS="/opt/homebrew/bin:/usr/local/bin:/Library/Frameworks/Python.framework/Versions/Current/bin"

say()  { printf '%s\n' "$*"; }
die()  { printf '\n✗ %s\n' "$*" >&2; exit 1; }

usage() {
  cat <<'USAGE'
word2nibomo 一鍵安裝(macOS)

  curl -fsSL https://raw.githubusercontent.com/dob730/anki/HEAD/install.sh | bash

直接帶英文程度,例如 B1:

  curl -fsSL https://raw.githubusercontent.com/dob730/anki/HEAD/install.sh | bash -s -- --level B1

選項(接在 bash -s -- 後面):
  --level B1       你的英文程度,只會挑比這個程度難的字。不加的話安裝時會問你。
USAGE
  level_examples
  cat <<'USAGE'
  --api-key KEY    只有要用 make_vocab_deck 批次處理整本書時才需要,平常用不到。
USAGE
}

level_examples() {
  cat <<'LEVELS'
    A2  多益 225 起   略過 evidence    留下 improve
    B1  多益 550 起   略過 improve     留下 salary
    B2  多益 785 起   略過 salary      留下 reluctant
    C1  多益 945 起   略過 reluctant   留下 coherent
LEVELS
}

valid_level() { case "$1" in A1|A2|B1|B2|C1|C2) return 0 ;; *) return 1 ;; esac; }
has_terminal() { { : </dev/tty; } 2>/dev/null; }
upper()       { printf '%s' "$1" | tr '[:lower:]' '[:upper:]'; }

# Print a Python 3.10+ if there is one. macOS itself only ships 3.9, and without
# the Command Line Tools /usr/bin/python3 is a stub that opens an install dialog.
find_python() {
  local name dir path dirs="$PATH:$PYTHON_DIRS" IFS=:
  for name in python3 python3.14 python3.13 python3.12 python3.11 python3.10; do
    for dir in $dirs; do
      path="$dir/$name"
      [ "$dir" != "/usr/bin" ] && [ -x "$path" ] || continue
      if "$path" -c 'import sys, venv, ensurepip; sys.exit(sys.version_info < (3, 10))' >/dev/null 2>&1; then
        printf '%s' "$path"
        return 0
      fi
    done
  done
  return 1
}

# The level already saved by an earlier install, if any.
saved_level() {
  [ -f "$CONFIG_FILE" ] || return 0
  sed -nE 's/.*"(VOCAB|WORD2ANKI)_LEVEL": *"([A-C][12])".*/\2/p' "$CONFIG_FILE" | head -n 1
}

# Everything runs from main, called on the last line, so a download that is cut
# off halfway through "curl | bash" does nothing instead of half an install.
main() {
  local api_key="" level="" answer="" default_level script_dir="" repo_dir python backup

  while [ $# -gt 0 ]; do
    case "$1" in
      --api-key)
        api_key="${2:-}"
        [ -n "$api_key" ] || die "--api-key 後面要接金鑰"
        shift 2
        ;;
      --level)
        level="$(upper "${2:-}")"
        valid_level "$level" || die "--level 後面要接 A1、A2、B1、B2、C1 或 C2"
        shift 2
        ;;
      -h|--help) usage; exit 0 ;;
      *) die "不認得的參數:$1" ;;
    esac
  done

  [ "$(uname)" = "Darwin" ] || die "這支腳本只支援 macOS。"

  # --- 1. 英文程度 ---
  if [ -z "$level" ]; then
    default_level="$(saved_level)"
    level="${default_level:-B2}"
    # Under "curl | bash" stdin is the script itself, so ask on the terminal.
    if has_terminal; then
      say "你的英文程度?只會挑比這個程度難的字。"
      level_examples
      printf '輸入程度,例如 B1(直接按 Enter 用 %s):' "$level"
      read -r answer </dev/tty || answer=""
      answer="$(upper "$answer")"
      if valid_level "$answer"; then
        level="$answer"
      elif [ -n "$answer" ]; then
        say "    看不懂「$answer」,先用 $level,之後重跑可以再改"
      fi
    fi
  fi
  say "==> 英文程度:$level"

  # --- 2. 找到專案(從專案資料夾執行就用現有的,否則下載) ---
  if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
    script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  fi
  if [ -n "$script_dir" ] && [ -f "$script_dir/mcp_server.py" ]; then
    repo_dir="$script_dir"
    say "==> 使用現有專案:$repo_dir"
  else
    repo_dir="$INSTALL_DIR"
    if [ -d "$repo_dir/.git" ]; then
      say "==> 更新現有專案:$repo_dir"
      git -C "$repo_dir" pull --ff-only >/dev/null 2>&1 || say "    (沒更新到,繼續用現有版本)"
    else
      if [ -d "$repo_dir" ] && [ ! -f "$repo_dir/mcp_server.py" ] && [ -n "$(ls -A "$repo_dir")" ]; then
        die "$repo_dir 已經有別的東西,為了不弄亂它先停下來。換個位置再試:
  curl -fsSL https://raw.githubusercontent.com/dob730/anki/HEAD/install.sh | INSTALL_DIR=\"\$HOME/word2nibomo-app\" bash"
      fi
      say "==> 下載專案到 $repo_dir"
      mkdir -p "$repo_dir"
      curl -fsSL --retry 2 "$TARBALL_URL" | tar -xz --strip-components=1 -C "$repo_dir" \
        || die "下載失敗,請確認網路後再試一次。"
    fi
  fi

  # Files saved under the tool's old name.
  if [ -f "$HOME/.word2anki_nibomo_key" ] && [ ! -e "$NIBOMO_KEY" ]; then
    mv "$HOME/.word2anki_nibomo_key" "$NIBOMO_KEY"
  fi
  if [ -f "$HOME/.word2anki_seen_words.txt" ] && [ ! -e "$HOME/.word2nibomo_seen_words.txt" ]; then
    mv "$HOME/.word2anki_seen_words.txt" "$HOME/.word2nibomo_seen_words.txt"
  fi

  # --- 3. Python 環境 ---
  if "$repo_dir/.venv/bin/python" -c 'import sys, pip; sys.exit(sys.version_info < (3, 10))' >/dev/null 2>&1; then
    say "==> 沿用現有的 Python 環境"
  elif python="$(find_python)"; then
    say "==> 建立 Python 環境"
    "$python" -m venv --clear "$repo_dir/.venv"
  else
    # uv brings its own Python. Both stay inside the project folder, so
    # deleting the folder removes them and nothing else on the Mac changes.
    say "==> 這台 Mac 沒有夠新的 Python,下載一份專用的"
    curl -fsSL --retry 2 https://astral.sh/uv/install.sh \
      | env UV_UNMANAGED_INSTALL="$repo_dir/.uv" sh >/dev/null 2>&1 \
      || die "Python 下載失敗,請確認網路後再試一次。"
    UV_PYTHON_INSTALL_DIR="$repo_dir/.uv/python" "$repo_dir/.uv/uv" venv \
      --managed-python --python 3.13 --seed --clear "$repo_dir/.venv" \
      || die "Python 下載失敗,請確認網路後再試一次。"
  fi

  say "==> 安裝套件(通常一到兩分鐘,網路慢會更久;進度條有在動就是正常的)"
  "$repo_dir/.venv/bin/python" -m pip install --disable-pip-version-check \
    -r "$repo_dir/requirements.txt" \
    || die "套件沒有裝好,請確認網路後重跑一次,已經下載好的不用重抓。"
  (cd "$repo_dir" && .venv/bin/python -c "import mcp_server") \
    || die "套件裝好了,但工具啟動失敗。請把上面的錯誤訊息貼給 Claude 看。"

  # --- 4. 註冊到 Claude Desktop ---
  say "==> 設定 Claude Desktop"
  mkdir -p "$CONFIG_DIR"
  if [ -f "$CONFIG_FILE" ]; then
    backup="$CONFIG_FILE.backup.$(date +%Y%m%d%H%M%S)"
    cp "$CONFIG_FILE" "$backup"
    say "    原設定已備份:$(basename "$backup")"
  fi

  CONFIG_FILE="$CONFIG_FILE" REPO_DIR="$repo_dir" API_KEY="$api_key" LEVEL="$level" \
    "$repo_dir/.venv/bin/python" - <<'PYEOF'
import json, os, sys
from pathlib import Path

cfg = Path(os.environ["CONFIG_FILE"])
repo = os.environ["REPO_DIR"]
text = cfg.read_text(encoding="utf-8") if cfg.exists() else ""
try:
    config = json.loads(text.strip() or "{}")
except json.JSONDecodeError:
    sys.exit(f"✗ Claude Desktop 的設定檔不是合法的 JSON,請先修好或刪掉:{cfg}")

servers = config.setdefault("mcpServers", {})
# The tool used to be called word2anki: carry its settings over to the new name.
old = servers.pop("word2anki", {})
env = {**old.get("env", {}), **servers.get("word2nibomo", {}).get("env", {})}
env.pop("WORD2ANKI_LEVEL", None)
env["VOCAB_LEVEL"] = os.environ["LEVEL"]
if os.environ.get("API_KEY"):
    env["ANTHROPIC_API_KEY"] = os.environ["API_KEY"]

servers["word2nibomo"] = {
    "command": f"{repo}/.venv/bin/python",
    "args": [f"{repo}/mcp_server.py"],
    "env": env,
}

cfg.write_text(json.dumps(config, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
PYEOF

  # --- 5. 桌面捷徑:給沒有 Claude Desktop 的人,用別的 AI 複製貼上 ---
  if [ -d "$HOME/Desktop" ]; then
    printf '#!/bin/bash\ncd %q && VOCAB_LEVEL=%s exec .venv/bin/python app.py\n' "$repo_dir" "$level" \
      > "$HOME/Desktop/拍課本.command"
    chmod +x "$HOME/Desktop/拍課本.command"
  fi

  # --- 6. 登入 Nibomo ---
  if [ ! -s "$NIBOMO_KEY" ] && has_terminal; then
    say ""
    say "==> 登入 Nibomo(會寄一組驗證碼到你的信箱;想晚點再登入就直接按 Enter)"
    "$repo_dir/.venv/bin/python" "$repo_dir/nibomo.py" </dev/tty || true
  fi

  say ""
  say "✓ 安裝完成"
  say ""
  if [ ! -s "$NIBOMO_KEY" ]; then
    say "還沒登入 Nibomo。準備好之後,在終端機貼上這一行:"
    say "    \"$repo_dir/.venv/bin/python\" \"$repo_dir/nibomo.py\""
    say ""
  fi
  if [ ! -d "/Applications/Claude.app" ]; then
    say "還沒看到 Claude Desktop,先裝好:https://claude.ai/download"
    say ""
  fi
  say "開始用:"
  say "    1. 按 Cmd+Q 結束 Claude Desktop 再打開(不是只關視窗)"
  say "    2. 把課本照片拖進新對話,跟它說「把這頁的生字送到 Nibomo」"
  say "    3. 打開 Nibomo 複習"
  say ""
  say "沒有 Claude?點兩下桌面的「拍課本」,用 Gemini、ChatGPT 也可以,只是要複製貼上。"
  say ""
}

main "$@"; exit
