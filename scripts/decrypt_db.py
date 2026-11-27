#!/usr/bin/env python3
"""
微信 4.x (macOS) SQLCipher 4 数据库解密器。纯标准库，无第三方依赖。

参数（微信 4.1 实测确认）:
  page_size = 4096, reserve = 80 (IV16 + HMAC64)
  AES-256-CBC + HMAC-SHA512
  raw-key 模式: enc_key 直接作为 AES key（不做 PBKDF2 派生）
  mac_key = PBKDF2-HMAC-SHA512(enc_key, file_salt ^ 0x3A, 2, 32)

用法:
  python3 decrypt_db.py keys.json <db_storage_dir> <out_dir>
"""

import ctypes
import hashlib
import hmac as hmac_mod
import json
import os
import sqlite3
import struct
import sys

# ── CommonCrypto 绑定 ────────────────────────────────────────────────
# macOS 26 上该路径依然有效（系统库位于 dyld shared cache）
_cc = ctypes.CDLL("/usr/lib/system/libcommonCrypto.dylib")

CCCrypt = _cc.CCCrypt
CCCrypt.restype = ctypes.c_int
CCCrypt.argtypes = [
    ctypes.c_uint32,  # op: 0=encrypt, 1=decrypt
    ctypes.c_uint32,  # alg: 0=AES
    ctypes.c_uint32,  # options: 0=CBC no padding
    ctypes.c_void_p,  # key
    ctypes.c_size_t,  # keyLength
    ctypes.c_void_p,  # iv
    ctypes.c_void_p,  # dataIn
    ctypes.c_size_t,  # dataInLength
    ctypes.c_void_p,  # dataOut
    ctypes.c_size_t,  # dataOutAvailable
    ctypes.c_void_p,  # dataOutMoved
]

kCCDecrypt = 1
kCCAlgorithmAES = 0
kCCOptionsCBCNoPadding = 0

PAGE_SIZE = 4096
SALT_SIZE = 16
IV_SIZE = 16
HMAC_SIZE = 64
RESERVE_SIZE = 80
SQLITE_HDR = b"SQLite format 3\x00"


def aes_cbc_decrypt(key: bytes, iv: bytes, ciphertext: bytes) -> bytes:
    buf = ctypes.create_string_buffer(len(ciphertext) + 16)
    moved = ctypes.c_size_t(0)
    status = CCCrypt(
        kCCDecrypt, kCCAlgorithmAES, kCCOptionsCBCNoPadding,
        key, len(key), iv,
        ciphertext, len(ciphertext),
        buf, len(buf), ctypes.byref(moved),
    )
    if status != 0:
        raise RuntimeError("CCCrypt 失败 status=%d" % status)
    return buf.raw[:moved.value]


def derive_mac_key(enc_key: bytes, salt: bytes) -> bytes:
    mac_salt = bytes(b ^ 0x3A for b in salt)
    return hashlib.pbkdf2_hmac("sha512", enc_key, mac_salt, 2, dklen=32)


def verify_page1_hmac(db_path: str, enc_key: bytes) -> bool:
    with open(db_path, "rb") as f:
        page = f.read(PAGE_SIZE)
    if len(page) < PAGE_SIZE:
        return False
    salt = page[:SALT_SIZE]
    mac_key = derive_mac_key(enc_key, salt)
    h = hmac_mod.new(mac_key, page[SALT_SIZE:PAGE_SIZE - RESERVE_SIZE + IV_SIZE],
                     hashlib.sha512)
    h.update(struct.pack("<I", 1))
    return h.digest() == page[PAGE_SIZE - HMAC_SIZE:PAGE_SIZE]


def decrypt_page(enc_key: bytes, page_data: bytes, pgno: int) -> bytes:
    iv = page_data[PAGE_SIZE - RESERVE_SIZE:PAGE_SIZE - RESERVE_SIZE + IV_SIZE]
    if pgno == 1:
        encrypted = page_data[SALT_SIZE:PAGE_SIZE - RESERVE_SIZE]
        return SQLITE_HDR + aes_cbc_decrypt(enc_key, iv, encrypted) + b"\x00" * RESERVE_SIZE
    encrypted = page_data[:PAGE_SIZE - RESERVE_SIZE]
    return aes_cbc_decrypt(enc_key, iv, encrypted) + b"\x00" * RESERVE_SIZE


def decrypt_database(db_path: str, out_path: str, enc_key: bytes, quiet=False) -> bool:
    if not verify_page1_hmac(db_path, enc_key):
        if not quiet:
            print("  [ERROR] HMAC 校验失败，拒绝解密")
        return False

    size = os.path.getsize(db_path)
    total_pages = size // PAGE_SIZE
    if size % PAGE_SIZE:
        total_pages += 1

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(db_path, "rb") as fin, open(out_path, "wb") as fout:
        for pgno in range(1, total_pages + 1):
            page = fin.read(PAGE_SIZE)
            if not page:
                break
            if len(page) < PAGE_SIZE:
                page = page + b"\x00" * (PAGE_SIZE - len(page))
            fout.write(decrypt_page(enc_key, page, pgno))
    return True


def main():
    if len(sys.argv) < 4:
        print(__doc__)
        sys.exit(2)

    keys_file, db_dir, out_dir = sys.argv[1], sys.argv[2], sys.argv[3]
    with open(keys_file, encoding="utf-8") as f:
        keys = json.load(f)

    if not keys:
        print("[!] keys.json 为空")
        sys.exit(1)

    print("待解密 %d 个库 → %s\n" % (len(keys), out_dir))
    ok = fail = 0
    for rel in sorted(keys):
        src = os.path.join(db_dir, rel)
        dst = os.path.join(out_dir, rel)
        if not os.path.exists(src):
            print("  跳过(源不存在): %s" % rel)
            fail += 1
            continue
        mb = os.path.getsize(src) / 1048576.0
        enc_key = bytes.fromhex(keys[rel]["enc_key"])
        if decrypt_database(src, dst, enc_key):
            tables = []
            try:
                con = sqlite3.connect(dst)
                tables = [r[0] for r in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")]
                con.close()
            except Exception as e:
                print("  [WARN] sqlite 校验异常: %s" % e)
            for suf in ("-shm", "-wal"):
                if os.path.exists(dst + suf):
                    os.remove(dst + suf)
            print("  [OK] %-34s %.1fMB  %d 张表" % (rel, mb, len(tables)))
            ok += 1
        else:
            print("  [FAIL] %s" % rel)
            fail += 1

    print("\n完成: 成功 %d, 失败 %d" % (ok, fail))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
