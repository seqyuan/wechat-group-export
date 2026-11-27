#!/bin/bash
# ============================================================================
# 微信 4.x (macOS Intel x86_64) 数据库密钥提取 → 匹配 → 解密  一键脚本
#
# 原理: 微信 4.1+ 的 SQLCipher 密钥不常驻内存，只在打开数据库的瞬间出现在
#       CPU 寄存器中。本脚本在微信【进程创建瞬间】附着调试器并在
#       Apple CommonCrypto 上下断点，当场读取密钥寄存器。
#
# 前置: SIP 的 Debugging Restrictions 已关闭
#       （csrutil enable --without debug，重启后生效）
#
# 用法: bash extract.sh [db_storage路径]
# ============================================================================

set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
CAPTURE="/tmp/wxkey_captured_x86.txt"
LLDB_LOG="/tmp/wxkey_lldb.log"
DOCS="$HOME/Library/Containers/com.tencent.xinWeChat/Data/Documents"
DB_BASE="$DOCS/xwechat_files"
OUT_DIR="$HERE/out"

# Python 解释器自动探测：PYTHON_BIN 环境变量 > WorkBuddy 托管环境 > 系统 python3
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
echo "  微信数据库密钥提取器  (macOS / Intel x86_64)"
echo "=========================================================="
echo

# ── 前置检查 ─────────────────────────────────────────────────────────
if ! csrutil status 2>&1 | grep -q "Debugging Restrictions: disabled"; then
    echo "[ERROR] 调试限制未关闭。"
    echo "        请先在恢复模式执行: csrutil enable --without debug 并重启"
    csrutil status 2>&1 | sed 's/^/        /'
    exit 1
fi
echo "[✓] SIP 调试限制: 已关闭"

for f in run_wxkey.py match_keys.py decrypt_db.py; do
    [ -f "$HERE/$f" ] || { echo "[ERROR] 缺少 $f"; exit 1; }
done
echo "[✓] 工具文件齐全"

if ! command -v lldb >/dev/null 2>&1; then
    echo "[ERROR] 未找到 lldb，请先执行: xcode-select --install"
    exit 1
fi
echo "[✓] lldb 可用"

# ── 定位数据库目录 ───────────────────────────────────────────────────
DB_DIR="${1:-}"
if [ -z "$DB_DIR" ]; then
    # 用各账号 session.db 的修改时间判定【当前活跃账号】。
    # 不用 stat 格式串 —— 部分 shell 环境下 "%m %N" 会被损坏成字面量。
    _SESS=$(ls -dt "$DB_BASE"/*/db_storage/session/session.db 2>/dev/null | head -1)
    if [ -n "$_SESS" ]; then
        DB_DIR="${_SESS%/session/session.db}"
    fi
fi
if [ -z "$DB_DIR" ] || [ ! -d "$DB_DIR" ]; then
    echo "[ERROR] 未找到 db_storage 目录"
    exit 1
fi
echo "[✓] 数据库目录: ${DB_DIR/#$HOME/~}"
echo "    共 $(find "$DB_DIR" -name '*.db' | wc -l | tr -d ' ') 个 .db 文件"
echo

# ── 重启微信以捕获密钥 ───────────────────────────────────────────────
echo "--- 阶段 1/3: 捕获密钥 ---"
echo "[*] 正在关闭微信（数据会自动落盘，不会丢失）…"
osascript -e 'tell application "WeChat" to quit' 2>/dev/null || true
sleep 3
if pgrep -x WeChat >/dev/null 2>&1; then
    echo "[*] 优雅退出超时，强制关闭"
    killall WeChat 2>/dev/null || true
    sleep 2
fi
if pgrep -x WeChat >/dev/null 2>&1; then
    echo "[ERROR] 无法关闭微信，请手动退出后重试"
    exit 1
fi
echo "[✓] 微信已退出"

: > "$CAPTURE"

echo "[*] 启动调试器等待微信进程创建…"
lldb -b \
    -o "command script import $HERE/run_wxkey.py" \
    -o "script run_wxkey.run(lldb.debugger, proc_name='WeChat', attach_by='name', idle=6.0, hard=300.0)" \
    -o "quit" > "$LLDB_LOG" 2>&1 &
LLDB_PID=$!

sleep 4
echo "[*] 启动微信…"
open -a "/Applications/WeChat.app"

echo
echo "  ============================================================"
echo "   >>> 请立即在微信窗口中【完成登录】（可能需要手机扫码）<<<"
echo "   脚本会一直等待，直到捕获到 32 字节数据库密钥为止。"
echo "   登录完成后无需任何操作，脚本会自动收尾并继续解密。"
echo "  ============================================================"
echo

echo "[*] 捕获中（微信打开数据库时会实时命中）…"
wait $LLDB_PID 2>/dev/null
echo "[✓] 捕获阶段结束"

sleep 2
if pgrep -x WeChat >/dev/null 2>&1; then
    echo "[✓] 微信已恢复运行 (PID $(pgrep -x WeChat | head -1))"
else
    echo "[!] 微信未在运行，正在重新启动…"
    open -a "/Applications/WeChat.app"
fi

N_CAP=$(grep -c . "$CAPTURE" 2>/dev/null || echo 0)
echo "    捕获记录: $N_CAP 条"
if [ "$N_CAP" -gt 0 ]; then
    echo "    样例:"
    grep -E "AESKEY|PBKDF" "$CAPTURE" | head -3 | sed 's/^/      /'
fi
echo

if [ "$N_CAP" -eq 0 ]; then
    echo "[ERROR] 未捕获到任何加密调用。可能原因:"
    echo "        1. 微信启动时未打开数据库（如需要重新扫码登录）"
    echo "        2. 调试器附着时机过晚"
    echo "      调试日志尾部:"
    tail -15 "$LLDB_LOG" | sed 's/^/        /'
    exit 1
fi

# ── 匹配密钥 ─────────────────────────────────────────────────────────
echo "--- 阶段 2/3: 匹配密钥到数据库 ---"
"$PY" "$HERE/match_keys.py" "$CAPTURE" "$DB_DIR" "$HERE/keys.json"
RC=$?
echo

if [ $RC -ne 0 ]; then
    echo "[ERROR] 密钥匹配失败"
    exit 1
fi

# ── 解密 ─────────────────────────────────────────────────────────────
echo "--- 阶段 3/3: 解密数据库 ---"
"$PY" "$HERE/decrypt_db.py" "$HERE/keys.json" "$DB_DIR" "$OUT_DIR"
RC=$?
echo

echo "=========================================================="
if [ $RC -eq 0 ]; then
    echo "  完成！明文数据库位于:"
    echo "    ${OUT_DIR/#$HOME/~}"
    echo "  密钥文件: ${HERE}/keys.json"
else
    echo "  解密存在失败项，请检查上方输出"
fi
echo "=========================================================="
