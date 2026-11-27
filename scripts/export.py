#!/usr/bin/env python3
"""
按群名导出微信群聊记录。

用法:
    python3 export.py "群名"
    python3 export.py "群名" --since 2026-09-01
    python3 export.py "群名" --until 2026-11-01 --out ~/Desktop
    python3 export.py --list

输出:
    <群名>_聊天记录.json   结构化，给程序或 AI 用
    <群名>_聊天记录.md     可读文本，直接打开看

只做导出。拿到记录之后要做什么，不归这里管。
"""

import argparse
import datetime as dt
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT_DIR = HERE / "out"
KEYS = HERE / "keys.json"

sys.path.insert(0, str(HERE))
import export_chat  # noqa: E402


# ── 终端输出 ──────────────────────────────────────────────────────────
def info(msg):
    print(msg)
    sys.stdout.flush()


def die(msg, code=1):
    print("[错误] " + msg, file=sys.stderr)
    sys.exit(code)


# ── 数据准备 ──────────────────────────────────────────────────────────
def ensure_data():
    """确保 keys.json 与明文库就绪。缺密钥时明确告诉用户下一步。"""
    if not KEYS.exists():
        die(
            "还没有数据库密钥。\n"
            "  第一次使用需要先运行（会关闭并重开微信，需重新登录）：\n"
            "    bash %s/extract.sh" % HERE
        )
    if not (OUT_DIR / "session" / "session.db").exists():
        info("用已有密钥解密数据库…")
        r = subprocess.run(["bash", str(HERE / "refresh.sh")])
        if r.returncode != 0:
            die("解密失败。若密钥已失效（重新登录过微信），需重跑 extract.sh")


def read_groups():
    """返回 [{username, name, last_ts}]，按最后活跃倒序。"""
    import sqlite3

    sess = OUT_DIR / "session" / "session.db"
    con = sqlite3.connect(str(sess))
    rows = con.execute(
        "SELECT username, last_timestamp FROM SessionTable "
        "WHERE username LIKE '%@chatroom' ORDER BY last_timestamp DESC"
    ).fetchall()
    con.close()

    names = {}
    cpath = OUT_DIR / "contact" / "contact.db"
    if cpath.exists():
        con = sqlite3.connect(str(cpath))
        for u, n in con.execute("SELECT username, nick_name FROM contact"):
            if u:
                names[u] = (n or "").strip()
        con.close()

    return [
        {"username": u, "name": names.get(u) or "(未命名群)", "last_ts": ts or 0}
        for u, ts in rows
    ]


def _norm(s):
    return re.sub(r"\s+", "", (s or "")).lower()


def resolve(groups, query):
    """按群名找群：精确 → 包含 → 模糊。多候选时列出让用户选。"""
    q = _norm(query)

    exact = [g for g in groups if _norm(g["name"]) == q]
    if exact:
        return exact[0]

    partial = [g for g in groups if q in _norm(g["name"])]
    if len(partial) == 1:
        return partial[0]
    if len(partial) > 1:
        partial.sort(key=lambda g: len(g["name"]))
        info("群名「%s」匹配到 %d 个群：" % (query, len(partial)))
        for g in partial[:15]:
            info("  %-30s %s" % (g["name"][:28], g["username"]))
        die("请把群名写得更具体一些，或直接用上面的群 ID")

    close = difflib.get_close_matches(
        query, [g["name"] for g in groups], n=3, cutoff=0.35
    )
    if close:
        info("没有找到「%s」。最接近的是：" % query)
        for nm in close:
            g = next(x for x in groups if x["name"] == nm)
            info("  %-30s %s" % (nm[:28], g["username"]))
    else:
        info("没有找到「%s」。可用的群有 %d 个：" % (query, len(groups)))
        for g in groups[:20]:
            info("  %-30s %s" % (g["name"][:28], g["username"]))
    die("换个群名再试，或用 --list 看全部")


# ── 输出格式 ──────────────────────────────────────────────────────────
def safe_name(s):
    s = re.sub(r'[\\/:*?"<>|\n\r\t]+', "_", s).strip("_ .")
    return (s or "群聊")[:60]


def ts_str(ts, fmt="%Y-%m-%d %H:%M"):
    return dt.datetime.fromtimestamp(ts).strftime(fmt)


def to_markdown(msgs, group_name, total):
    if not msgs:
        return "# %s\n\n（该时间范围内没有消息）\n" % group_name

    lo, hi = msgs[0]["ts"], msgs[-1]["ts"]
    out = [
        "# %s" % group_name,
        "",
        "> %d 条消息　|　%s ~ %s" % (total, ts_str(lo, "%Y-%m-%d"), ts_str(hi, "%Y-%m-%d")),
        "> 导出时间 %s" % dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "",
    ]

    cur = None
    for m in msgs:
        d = ts_str(m["ts"], "%Y-%m-%d")
        if d != cur:
            out.append("")
            out.append("## " + d)
            out.append("")
            cur = d

        t = ts_str(m["ts"], "%H:%M")
        who = m.get("sender_name") or m.get("sender_wxid") or "未知"
        kind = m.get("kind") or "文本"
        text = (m.get("text") or "").strip()

        if kind in ("文本", "引用回复"):
            out.append("**%s** %s" % (who, t))
            out.append("")
            out.append(text)
            out.append("")
        elif kind == "系统消息":
            continue
        elif kind == "表情":
            continue
        else:
            label = "〔%s〕" % kind
            out.append("**%s** %s %s%s" % (who, t, label, (" " + text[:200]) if text else ""))
            out.append("")

    return "\n".join(out) + "\n"


# ── 主流程 ────────────────────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser(add_help=True, description="按群名导出微信群聊记录")
    ap.add_argument("group", nargs="?", help="群名称（可只写一部分）或群 ID")
    ap.add_argument("--since", help="起始日期 YYYY-MM-DD")
    ap.add_argument("--until", help="结束日期 YYYY-MM-DD")
    ap.add_argument("--out", default=".", help="输出目录，默认当前目录")
    ap.add_argument("--json-only", action="store_true", help="只输出 JSON")
    ap.add_argument("--list", action="store_true", help="列出全部群聊")
    args = ap.parse_args()

    if not args.group and not args.list:
        ap.print_help()
        return 2

    ensure_data()
    groups = read_groups()

    if args.list:
        info("%-32s %-28s %s" % ("群名称", "群ID", "最后活跃"))
        info("-" * 82)
        for g in groups:
            when = ts_str(g["last_ts"], "%Y-%m-%d %H:%M") if g["last_ts"] else "-"
            info("%-32s %-28s %s" % (g["name"][:30], g["username"], when))
        info("-" * 82)
        info("共 %d 个群聊" % len(groups))
        return 0

    g = resolve(groups, args.group)
    info("群：%s" % g["name"])

    # 导出到临时文件，再按时间范围过滤
    tmp = HERE / "_tmp_export.json"
    rc = export_chat.export(str(OUT_DIR), g["username"], str(tmp))
    if rc != 0 or not tmp.exists():
        die("导出失败，没有找到该群的消息表")

    data = json.loads(tmp.read_text(encoding="utf-8"))
    tmp.unlink()
    msgs = data["messages"]

    since = until = None
    if args.since:
        since = dt.datetime.strptime(args.since, "%Y-%m-%d").timestamp()
    if args.until:
        until = dt.datetime.strptime(args.until, "%Y-%m-%d").timestamp() + 86399

    if since is not None:
        msgs = [m for m in msgs if m["ts"] >= since]
    if until is not None:
        msgs = [m for m in msgs if m["ts"] <= until]

    if not msgs:
        die("该时间范围内没有消息。去掉 --since/--until 再试")

    outdir = Path(args.out).expanduser().resolve()
    outdir.mkdir(parents=True, exist_ok=True)
    base = safe_name(g["name"])

    jpath = outdir / (base + "_聊天记录.json")
    payload = {
        "group": g["name"],
        "username": g["username"],
        "count": len(msgs),
        "exported_at": dt.datetime.now().isoformat(timespec="seconds"),
        "shards": data.get("shards", []),
        "messages": msgs,
    }
    jpath.write_text(
        json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8"
    )

    paths = [jpath]
    mpath = None
    if not args.json_only:
        mpath = outdir / (base + "_聊天记录.md")
        mpath.write_text(to_markdown(msgs, g["name"], len(msgs)), encoding="utf-8")
        paths.append(mpath)

    lo, hi = msgs[0]["ts"], msgs[-1]["ts"]
    info("")
    info("条数：%d" % len(msgs))
    info("范围：%s ~ %s" % (ts_str(lo, "%Y-%m-%d"), ts_str(hi, "%Y-%m-%d")))
    info("输出：")
    for p in paths:
        info("  %s  (%.1f MB)" % (p, p.stat().st_size / 1024 / 1024))
    return 0


if __name__ == "__main__":
    sys.exit(main())
