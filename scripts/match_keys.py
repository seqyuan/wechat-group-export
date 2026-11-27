#!/usr/bin/env python3
"""
把 lldb 捕获的密钥候选与微信数据库做 HMAC 核对，产出 keys.json。

判定依据是最终裁判：用候选值推出的密钥去校验目标库 page 1 的
HMAC-SHA512，吻合才算命中。

两条派生路径（覆盖微信 4.1.x 的全部已知机制）：
  A. raw key 路径（4.1.x 早期 / raw-key 模式）
       enc_key 直接就是 AES key
  B. passphrase 路径（4.1.10+ 主路径）
       enc_key = PBKDF2-HMAC-SHA512(passphrase, file_salt, 256000, 32)
       注意这里用的是【原始 salt】，不做 XOR 0x3A

  两条路径的 mac_key 都相同：
       mac_key = PBKDF2-HMAC-SHA512(enc_key, file_salt ^ 0x3A, 2, 32)

用法:
  python3 match_keys.py <captured.txt> <db_storage_dir> <keys.json> [--deep]
"""

import hashlib
import hmac as hmac_mod
import json
import os
import re
import struct
import sys
import time

PAGE_SIZE = 4096
SALT_SIZE = 16
IV_SIZE = 16
HMAC_SIZE = 64
RESERVE_SIZE = 80
PASSPHRASE_ROUNDS = 256000

KEY_RE = re.compile(r"([0-9a-fA-F]{64})")
PBKDF_RE = re.compile(
    r"rounds=(\d+)\s+pwlen=(\d+)\s+rawkey=([0-9a-f]{64})\s+salt=([0-9a-f]{32}|\?)")


def derive_mac_key(enc_key: bytes, salt: bytes) -> bytes:
    mac_salt = bytes(b ^ 0x3A for b in salt)
    return hashlib.pbkdf2_hmac("sha512", enc_key, mac_salt, 2, dklen=32)


def verify_page1(db_path: str, enc_key: bytes) -> bool:
    try:
        with open(db_path, "rb") as f:
            page = f.read(PAGE_SIZE)
    except OSError:
        return False
    if len(page) < PAGE_SIZE:
        return False
    salt = page[:SALT_SIZE]
    mac_key = derive_mac_key(enc_key, salt)
    h = hmac_mod.new(mac_key, page[SALT_SIZE:PAGE_SIZE - RESERVE_SIZE + IV_SIZE],
                     hashlib.sha512)
    h.update(struct.pack("<I", 1))
    return h.digest() == page[PAGE_SIZE - HMAC_SIZE:PAGE_SIZE]


def read_file_salt(db_path: str):
    try:
        with open(db_path, "rb") as f:
            return f.read(SALT_SIZE)
    except OSError:
        return None


def collect_candidates(captured: str):
    """返回 (raw_candidates, passphrase_candidates)，均为 {hex: 来源集合}。

    注意：捕获文件的行形如 `AESKEY len=32 key=<64hex>`，
    没有方括号前缀 —— 这里按【第一个空白分隔的 token】取标签。
    """
    raw, ph = {}, {}
    with open(captured, errors="ignore") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            parts = line.split()
            tag = parts[0] if parts else ""

            # PBKDF 行：password 参数既可能是 raw key，也可能是 passphrase
            m = PBKDF_RE.search(line)
            if m:
                rounds, pwlen = int(m.group(1)), int(m.group(2))
                key, salt = m.group(3).lower(), m.group(4)
                if pwlen == 32:
                    ph.setdefault(key, set()).add("PBKDF(rounds=%d)" % rounds)
                if rounds == 2:
                    raw.setdefault(key, set()).add("PBKDF(r2)")

            # AESKEY / AESKEY_M / AESKEY_C 行：几乎可以肯定是 enc_key
            if tag.startswith("AESKEY"):
                for mm in KEY_RE.finditer(line):
                    raw.setdefault(mm.group(1).lower(), set()).add(tag)

    return raw, ph


def collect_dbs(db_dir: str):
    out = []
    for root, _d, files in os.walk(db_dir):
        for fn in files:
            if fn.endswith(".db"):
                p = os.path.join(root, fn)
                try:
                    if os.path.getsize(p) >= PAGE_SIZE:
                        out.append(p)
                except OSError:
                    pass
    return sorted(out)


def main():
    if len(sys.argv) < 4:
        print(__doc__)
        sys.exit(2)

    captured, db_dir, out_json = sys.argv[1], sys.argv[2], sys.argv[3]
    deep = "--deep" in sys.argv

    if not os.path.exists(captured):
        print("[!] 捕获文件不存在: %s" % captured)
        sys.exit(1)
    if not os.path.isdir(db_dir):
        print("[!] db_storage 不存在: %s" % db_dir)
        sys.exit(1)

    raw, ph = collect_candidates(captured)
    dbs = collect_dbs(db_dir)

    print("捕获候选: raw key %d 个 / passphrase %d 个；目标数据库 %d 个"
          % (len(raw), len(ph), len(dbs)))
    print("-" * 74)

    if deep:
        # 深度模式：把所有候选都当作 passphrase 试一遍
        for k, tags in raw.items():
            ph.setdefault(k, set()).update(tags)
        print("[deep] 已把全部候选纳入 passphrase 尝试")

    keys = {}
    unmatched = []

    # ── 阶段 A：raw key 直接校验（毫秒级）──────────────────────────
    t0 = time.time()
    for db in dbs:
        rel = os.path.relpath(db, db_dir)
        hit = None
        for khex in raw:
            if verify_page1(db, bytes.fromhex(khex)):
                hit = khex
                break
        if hit:
            keys[rel] = {"enc_key": hit, "mode": "raw_key",
                         "source": sorted(raw[hit])}
            print("  [OK ] %-30s raw_key  %s…" % (rel, hit[:16]))
        else:
            unmatched.append(db)
    print("阶段 A 完成（%.1fs）：命中 %d，待定 %d"
          % (time.time() - t0, len(keys), len(unmatched)))

    # ── 阶段 B：passphrase → PBKDF2(256000) 派生 ──────────────────
    if unmatched and ph:
        print("\n阶段 B：passphrase 派生（PBKDF2-HMAC-SHA512, %d 轮，每库约 0.2s）"
              % PASSPHRASE_ROUNDS)
        still = []
        for db in unmatched:
            rel = os.path.relpath(db, db_dir)
            salt = read_file_salt(db)
            if not salt:
                still.append(rel)
                continue
            hit = None
            for khex in ph:
                enc = hashlib.pbkdf2_hmac("sha512", bytes.fromhex(khex), salt,
                                          PASSPHRASE_ROUNDS, dklen=32)
                if verify_page1(db, enc):
                    hit = (khex, enc)
                    break
            if hit:
                keys[rel] = {"enc_key": hit[1].hex(), "mode": "passphrase_pbkdf2",
                             "passphrase_source": sorted(ph[hit[0]])}
                print("  [OK ] %-30s passphrase→PBKDF2  %s…"
                      % (rel, hit[1].hex()[:16]))
            else:
                still.append(rel)
        unmatched = still
    elif unmatched:
        print("\n[!] 无 passphrase 候选，跳过阶段 B")

    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(keys, f, indent=2, ensure_ascii=False)

    print("-" * 74)
    print("结果: %d/%d 命中 → %s" % (len(keys), len(dbs), out_json))
    if unmatched:
        print("未命中: " + ", ".join(os.path.basename(x) for x in unmatched[:10])
              + (" …" if len(unmatched) > 10 else ""))
    return 0 if keys else 1


if __name__ == "__main__":
    sys.exit(main())
