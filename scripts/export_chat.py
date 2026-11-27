#!/usr/bin/env python3
"""
把解密后的微信 4.x 群聊/会话导出为结构化 JSON。

要点
----
- 消息内容可能是明文，也可能是 zstd 压缩（WCDB_CT_message_content == 4）。
- 群消息正文带发送者前缀：`<wxid>:\n<正文>`。
- 发送者：real_sender_id → 消息库 Name2Id.rowid → 微信 ID → 联系人昵称。
- local_type 编码为 `子类型 << 32 | 基础类型`，基础类型取 local_type % 2**32。

用法:
  python3 export_chat.py <out_dir> <group_username> [输出json]
"""

import hashlib
import json
import os
import re
import sqlite3
import sys
import xml.etree.ElementTree as ET

try:
    import zstandard
    _dctx = zstandard.ZstdDecompressor()
except ImportError:                      # 未装 zstandard 时优雅降级
    zstandard = None
    _dctx = None
    print("[!] 未安装 zstandard，压缩消息将无法解压。"
          "建议执行: python3 -m pip install zstandard", file=sys.stderr)

BASE_TYPES = {
    1: "文本", 3: "图片", 34: "语音", 37: "好友请求", 42: "名片",
    43: "视频", 47: "表情", 48: "位置", 49: "应用消息",
    50: "通话", 10000: "系统消息", 10002: "系统消息",
}

APPMSG_TYPES = {
    4: "视频号", 5: "链接", 6: "文件", 7: "群公告", 8: "表情",
    17: "实时位置", 19: "聊天记录", 24: "笔记", 33: "小程序",
    36: "小程序", 44: "音乐", 51: "视频号", 57: "引用回复",
    62: "视频号", 63: "直播", 87: "公告", 2000: "转账",
    2001: "红包",
}


def to_text(v):
    """把 message_content 统一还原成 str。"""
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, (bytes, bytearray)):
        b = bytes(v)
        if b[:4] == b"\x28\xb5\x2f\xfd":        # zstd 魔数
            if _dctx is None:
                return "[压缩消息：安装 zstandard 后可解压]"
            try:
                b = _dctx.decompress(b)
            except Exception:
                try:
                    b = _dctx.decompress(b, max_output_size=8 << 20)
                except Exception:
                    return b.decode("utf-8", "replace")
        return b.decode("utf-8", "replace")
    return str(v)


def split_sender(text):
    """群消息形如 `wxid_xxx:\\n正文`，拆出发送者与正文。"""
    m = re.match(r"^([A-Za-z0-9_\-@\.]{3,64}):\n", text)
    if m:
        return m.group(1), text[m.end():]
    return None, text


def classify(local_type, body):
    base = local_type % (2 ** 32)
    name = BASE_TYPES.get(base, "类型%d" % base)
    sub = ""
    if base == 49 and body.lstrip().startswith("<?xml"):
        try:
            root = ET.fromstring(body[body.index("<?xml"):])
            node = root.find(".//appmsg/type")
            if node is not None:
                sub = APPMSG_TYPES.get(int(node.text), "appmsg-%s" % node.text)
        except Exception:
            sub = "应用消息"
    if sub:
        name = sub
    return name


def extract_title(body, name):
    """从 appmsg XML / 文本里提取最能代表内容的一行。"""
    if body.lstrip().startswith("<?xml"):
        try:
            root = ET.fromstring(body[body.index("<?xml"):])
            for tag in ("title", "des", "url"):
                n = root.find(".//" + tag)
                if n is not None and n.text and n.text.strip():
                    return n.text.strip()
        except Exception:
            pass
        return ""
    return body.strip()


def load_names(out_dir):
    """wxid → 展示名（优先备注，其次昵称）。"""
    p = os.path.join(out_dir, "contact", "contact.db")
    d = {}
    con = sqlite3.connect(p)
    for u, nick, remark in con.execute(
            "SELECT username, nick_name, remark FROM contact"):
        if u:
            d[u] = (remark or "").strip() or (nick or "").strip() or u
    con.close()
    return d


def find_group_tables(out_dir, username):
    """按 md5(群ID) 定位消息表，返回所有分片中的 (db路径, 表名)。

    微信 4.x 按时间把消息切到 message_0/1/2/... 多个分片（每个约一年），
    同一个群的历史会横跨多个分片，必须全部合并。
    """
    h = "Msg_" + hashlib.md5(username.encode()).hexdigest()
    hits = []
    for fn in sorted(os.listdir(os.path.join(out_dir, "message"))):
        if not fn.endswith(".db"):
            continue
        p = os.path.join(out_dir, "message", fn)
        try:
            con = sqlite3.connect(p)
            ok = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                (h,)).fetchone()
            con.close()
        except sqlite3.Error:
            continue
        if ok:
            hits.append((p, h))
    return hits


def export(out_dir, username, out_json):
    tables = find_group_tables(out_dir, username)
    if not tables:
        print("[!] 未找到群 %s 的消息表" % username)
        return 1

    names = load_names(out_dir)
    msgs = []
    seen = set()
    unknown = {}
    shard_info = []

    for db_path, tab in tables:
        con = sqlite3.connect(db_path)
        # Name2Id 的 rowid 是【分片内局部】的，必须逐分片解析发送者
        id2name = {r[0]: r[1] for r in
                   con.execute("SELECT rowid, user_name FROM Name2Id")}
        sql = ('SELECT local_id, create_time, real_sender_id, local_type, '
               'message_content FROM "%s"' % tab)
        rows = con.execute(sql).fetchall()
        con.close()

        mn = mx = None
        for lid, ts, sid, lt, mc in rows:
            text = to_text(mc)
            sender, body = split_sender(text)
            wxid = sender or id2name.get(sid, "")
            shown = names.get(wxid, wxid)
            kind = classify(lt, body)
            sig = (ts, lid, wxid, text[:200])
            if sig in seen:          # 分片边界可能有重复
                continue
            seen.add(sig)
            msgs.append({
                "local_id": lid,
                "ts": ts,
                "sender_id": sid,
                "sender_wxid": wxid,
                "sender_name": shown,
                "base_type": lt % (2 ** 32),
                "kind": kind,
                "text": extract_title(body, kind) if kind != "文本" else body.strip(),
                "raw_len": len(text),
            })
            if wxid not in names:
                unknown[wxid] = unknown.get(wxid, 0) + 1
            mn = ts if mn is None else min(mn, ts)
            mx = ts if mx is None else max(mx, ts)
        shard_info.append((os.path.basename(db_path), len(rows), mn, mx))

    msgs.sort(key=lambda m: (m["ts"], m["local_id"]))

    out = {"chatroom": username, "table": tables[0][1], "count": len(msgs),
           "shards": [{"db": s[0], "rows": s[1],
                       "from": s[2], "to": s[3]} for s in shard_info],
           "messages": msgs}
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)

    print("导出 %d 条消息 → %s" % (len(msgs), out_json))
    for nm, n, mn, mx in shard_info:
        import time as _t
        print("  分片 %-18s %6d 行  %s ~ %s" % (
            nm, n,
            _t.strftime("%Y-%m-%d", _t.localtime(mn)) if mn else "-",
            _t.strftime("%Y-%m-%d", _t.localtime(mx)) if mx else "-"))
    if unknown:
        print("未收录昵称的发送者 %d 个（显示为 wxid）" % len(unknown))
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(2)
    od, gu = sys.argv[1], sys.argv[2]
    oj = sys.argv[3] if len(sys.argv) > 3 else "chat.json"
    sys.exit(export(od, gu, oj))
