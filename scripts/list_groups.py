#!/usr/bin/env python3
"""
列出解密后数据库中的全部微信群聊，供选择目标群。

用法:
  python3 list_groups.py <解密输出目录> [--count]

  --count   额外统计每群消息条数（需遍历消息库，稍慢）

说明:
  - 群列表来自 session/session.db 的 SessionTable（username 以 @chatroom 结尾）
  - 群名称来自 contact/contact.db 的 contact 表 nick_name 字段
  - 消息条数来自 message/message_*.db 中名为 Msg_<md5(群ID)> 的表
"""

import hashlib
import os
import sqlite3
import sys
import time

MSG_DBS = ("message_0.db", "message_1.db", "message_2.db", "message_3.db",
           "biz_message_0.db", "biz_message_1.db", "biz_message_2.db")


def _conn(path):
    if os.path.exists(path):
        return sqlite3.connect(path)
    return None


def collect_msg_counts(out_dir):
    """{群ID: 消息条数}，遍历所有消息库并【跨分片累加】。

    微信 4.x 按时间把消息切到多个分片（message_0/1/2...，每个约一年），
    同一个群的历史横跨多个分片，必须累加而不是覆盖。
    """
    counts = {}
    mdir = os.path.join(out_dir, "message")
    if not os.path.isdir(mdir):
        return counts
    for fn in sorted(os.listdir(mdir)):
        if not fn.endswith(".db"):
            continue
        con = _conn(os.path.join(mdir, fn))
        if not con:
            continue
        tabs = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Msg_%'")]
        for t in tabs:
            try:
                n = con.execute('SELECT count(*) FROM "%s"' % t).fetchone()[0]
            except sqlite3.Error:
                continue
            key = t[4:]                      # 去掉 "Msg_" 前缀（4 个字符）
            counts[key] = counts.get(key, 0) + n
        con.close()
    return counts


def list_groups(out_dir, with_count=False):
    sess = _conn(os.path.join(out_dir, "session", "session.db"))
    if not sess:
        print("[ERROR] 找不到 %s/session/session.db" % out_dir)
        return 1
    rows = sess.execute(
        "SELECT username, last_timestamp FROM SessionTable "
        "WHERE username LIKE '%@chatroom' ORDER BY last_timestamp DESC").fetchall()
    sess.close()

    names = {}
    con = _conn(os.path.join(out_dir, "contact", "contact.db"))
    if con:
        for u, n in con.execute("SELECT username, nick_name FROM contact"):
            if u:
                names[u] = (n or "").strip()
        con.close()

    counts = collect_msg_counts(out_dir) if with_count else {}

    print("%-32s %-26s %8s  %s" % ("群名称", "群ID", "消息数", "最后活跃"))
    print("-" * 84)
    for u, ts in rows:
        label = names.get(u) or "(未命名群)"
        n = counts.get(hashlib.md5(u.encode()).hexdigest(), 0)
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else "-"
        print("%-32s %-26s %8s  %s" % (label[:30], u, n if with_count else "-", when))
    print("-" * 84)
    print("共 %d 个群聊" % len(rows))
    if not with_count:
        print("（加 --count 参数可统计每群消息条数）")
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(2)
    sys.exit(list_groups(sys.argv[1], "--count" in sys.argv))
