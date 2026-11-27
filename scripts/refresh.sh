#!/bin/bash
# ============================================================================
#  refresh.sh —— 用已有密钥重新解密最新数据（不需要再关 SIP、不需要 lldb）
#
#  适用场景：
#    你在手机上做了「聊天记录迁移到电脑」，本地库变大了，
#    想重新解密并导出——此时密钥没变（同一账号、未重新登录），
#    直接复用 keys.json 即可。
#
#  用法: bash refresh.sh [db_storage路径]
# ============================================================================

set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
KEYS="$HERE/keys.json"
OUT_DIR="$HERE/out"
DOCS="$HOME/Library/Containers/com.tencent.xinWeChat/Data/Documents"
DB_BASE="$DOCS/xwechat_files"

_pick_python() {
    local c
    for c in "${PYTHON_BIN:-}" \
             "$HOME/.workbuddy/binaries/python/envs/default/bin/python" \
             "$HOME"/.workbuddy/binaries/python/versions/*/bin/python3 \
             "$(command -v python3 2>/dev/null)"; do
        [ -n "$c" ] && [ -x "$c" ] && { printf '%s' "$c"; return 0; }
    done
    return 1
}
if ! PY="$(_pick_python)"; then
    echo "[ERROR] 未找到可用的 python3，请设置 PYTHON_BIN 环境变量"
    exit 1
fi

echo "=========================================================="
echo "  重新解密（复用已有密钥，无需 SIP / lldb）"
echo "=========================================================="

if [ ! -s "$KEYS" ]; then
    echo "[ERROR] 找不到密钥文件 $KEYS"
    echo "        请先跑 extract.sh 完成首次提取"
    exit 1
fi
echo "[✓] 密钥文件: $(basename "$KEYS")（$(grep -o '"enc_key"' "$KEYS" | wc -l | tr -d ' ') 个库）"

# ── 定位数据库目录（默认取最近活跃账号）─────────────────────────────
DB_DIR="${1:-}"
if [ -z "$DB_DIR" ]; then
    _SESS=$(ls -dt "$DB_BASE"/*/db_storage/session/session.db 2>/dev/null | head -1)
    [ -n "$_SESS" ] && DB_DIR="${_SESS%/session/session.db}"
fi
if [ -z "$DB_DIR" ] || [ ! -d "$DB_DIR" ]; then
    echo "[ERROR] 未找到 db_storage 目录"
    exit 1
fi
echo "[✓] 数据目录: ${DB_DIR/#$HOME/~}"

# ── 快照：微信运行中直接读主库可能与 WAL 不一致，先整份拷出来 ────────
SNAP="$(mktemp -d /tmp/wxkey_snap.XXXXXX)"
trap 'rm -rf "$SNAP"' EXIT
echo "[*] 正在拷贝快照（含 -wal / -shm）…"
rsync -a \
    --include='*/' \
    --include='*.db' --include='*.db-wal' --include='*.db-shm' \
    --exclude='*' \
    "$DB_DIR"/ "$SNAP"/ 2>/dev/null || {
        echo "[WARN] rsync 失败，改用 cp 逐个拷贝"
        (cd "$DB_DIR" && find . -name '*.db' -o -name '*.db-wal' -o -name '*.db-shm' \
            | while read -r f; do mkdir -p "$SNAP/$(dirname "$f")"; cp "$f" "$SNAP/$f"; done)
    }
echo "[✓] 快照: $(find "$SNAP" -name '*.db' | wc -l | tr -d ' ') 个库"

# ── 重新解密 ─────────────────────────────────────────────────────────
echo
echo "--- 重新解密 ---"
"$PY" "$HERE/decrypt_db.py" "$KEYS" "$SNAP" "$OUT_DIR"
RC=$?

echo
if [ $RC -eq 0 ]; then
    echo "=========================================================="
    echo "  完成！明文数据库已刷新: ${OUT_DIR/#$HOME/~}"
    echo "  下一步（列出群 / 导出 / 出报告）:"
    echo "    $PY $HERE/list_groups.py out --count"
    echo "    $PY $HERE/export_chat.py out <群ID> out/chat.json"
    echo "    $PY $HERE/analyze_chat.py out/chat.json out/report.html"
    echo "=========================================================="
else
    echo "[WARN] 存在解密失败项，若大量失败说明密钥已失效（重新登录过微信），"
    echo "       请重新执行 extract.sh 抓取密钥。"
fi
