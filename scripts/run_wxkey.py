"""
微信 4.x (macOS Intel x86_64) 数据库密钥提取器 —— 由 lldb 加载执行。

背景
----
微信 4.1+ 的 SQLCipher 32 字节密钥【不以明文常驻进程内存】
（实测 8.3GB 内存全扫 + 崩溃转储逐字节盲扫均 0 命中）。
密钥只在微信调用 Apple CommonCrypto 打开数据库的瞬间出现在 CPU 寄存器里。
因此必须：在进程创建瞬间附着 → 挂 CommonCrypto 断点 → 当场读寄存器。

寄存器约定（x86_64 System V，本文件已从原版 ARM64 适配）
--------------------------------------------------------
  CCCryptorCreate(op, alg, opt, KEY, KLEN, iv, ref)
      ARM64: x0 x1 x2 x3 x4 x5 x6      x86_64: rdi rsi rdx RCX R8 r9 [rsp+8]
  CCCryptorCreateWithMode(op, mode, alg, pad, iv, KEY, KLEN, ...)
      x86_64: rdi rsi rdx rcx r8 R9 [rsp+8]
  CCKeyDerivationPBKDF(alg, PWD, PLEN, SALT, SLEN, prf, rounds, dk, dklen)
      ARM64: x0 x1 x2 x3 x4 x5 x6 x7   x86_64: rdi RSI RDX RCX R8 r9 [rsp+8]
  CCHmacInit(ctx, alg, KEY, KLEN)
      ARM64: x0 x1 x2 x3                x86_64: rdi rsi RDX RCX

用法（由 extract.sh 驱动，勿手动调用）
--------------------------------------
  lldb -b -o "command script import run_wxkey.py" \
          -o "script run_wxkey.run(lldb.debugger)" -o "quit"
"""

import time

import lldb

CAPTURE_FILE = "/tmp/wxkey_captured_x86.txt"
PROC_NAME = "WeChat"
IDLE_TIMEOUT = 6.0     # 拿到首个 32 字节库密钥后，空闲超过该秒数即收尾
HARD_TIMEOUT = 300.0   # 总时长上限（留足用户登录/扫码的时间）
ATTACH_WAIT = 120.0    # 等待进程出现的上限

_seen = set()
_count = [0]
_n32 = [0]          # 32 字节密钥数量 —— 只有它才是库密钥，16/24 字节都是无关噪音
_last = [0.0]


# ── 基础设施 ─────────────────────────────────────────────────────────

def _log(line):
    """去重并追加写入捕获文件。"""
    if line in _seen:
        return
    _seen.add(line)
    _count[0] += 1
    _last[0] = time.time()
    if "key=" in line and len(line.rsplit("key=", 1)[1].strip()) == 64:
        _n32[0] += 1
    try:
        with open(CAPTURE_FILE, "a") as f:
            f.write(line + "\n")
    except OSError:
        pass
    print("[wxkey] " + line, flush=True)


def _read(proc, ptr, n):
    if not ptr or n <= 0 or n > 256:
        return None
    err = lldb.SBError()
    d = proc.ReadMemory(ptr, n, err)
    return d.hex() if err.Success() else None


def _r(frame, name):
    return frame.FindRegister(name).GetValueAsUnsigned()


def _stk(frame, idx):
    """读第 (6+idx+1) 个参数。idx=0 → 第 7 个参数，位于 [rsp+8]。"""
    err = lldb.SBError()
    sp = frame.FindRegister("rsp").GetValueAsUnsigned()
    if not sp:
        return 0
    d = frame.GetThread().GetProcess().ReadMemory(sp + 8 + idx * 8, 8, err)
    if not err.Success() or len(d) != 8:
        return 0
    return int.from_bytes(d, "little")


# ── 断点回调 ─────────────────────────────────────────────────────────

def bp_cryptor_create(frame, loc, internal):
    p = frame.GetThread().GetProcess()
    kp, kl = _r(frame, "rcx"), _r(frame, "r8")
    if kp and kl in (16, 24, 32):
        h = _read(p, kp, int(kl))
        if h:
            _log("AESKEY len=%d key=%s" % (kl, h))
    return False


def bp_cryptor_create_with_mode(frame, loc, internal):
    p = frame.GetThread().GetProcess()
    kp, kl = _r(frame, "r9"), _stk(frame, 0)
    if kp and kl in (16, 24, 32):
        h = _read(p, kp, int(kl))
        if h:
            _log("AESKEY_M len=%d key=%s" % (kl, h))
    return False


def bp_pbkdf(frame, loc, internal):
    p = frame.GetThread().GetProcess()
    pp, pl = _r(frame, "rsi"), _r(frame, "rdx")
    sap, sal = _r(frame, "rcx"), _r(frame, "r8")
    rounds = _stk(frame, 0)
    if pp and 0 < pl <= 64:
        ph = _read(p, pp, int(pl))
        sh = _read(p, sap, int(sal)) if 0 < sal <= 64 else None
        if ph:
            _log("PBKDF rounds=%d pwlen=%d rawkey=%s salt=%s"
                 % (rounds, pl, ph, sh or "?"))
    return False


def bp_cccrypt(frame, loc, internal):
    """CCCrypt(op, alg, opt, KEY, KLEN, iv, dataIn, ...)

    one-shot 版本，key 与 CCCryptorCreate 同位置（rcx/r8）。
    社区实测（Intel + 微信 4.1）确认微信也会走这个函数。
    """
    p = frame.GetThread().GetProcess()
    kp, kl = _r(frame, "rcx"), _r(frame, "r8")
    if kp and kl in (16, 24, 32):
        h = _read(p, kp, int(kl))
        if h:
            _log("AESKEY_C len=%d key=%s" % (kl, h))
    return False


# 说明：不 hook CCHmacInit —— SQLCipher 每校验一页都会调用一次，频率极高
# 会把微信拖慢一个数量级，而它给出的 mac_key 并非解密所需的 enc_key。
BREAKPOINT_SPECS = [
    ("CCCryptorCreate", "run_wxkey.bp_cryptor_create"),
    ("CCCryptorCreateWithMode", "run_wxkey.bp_cryptor_create_with_mode"),
    ("CCCrypt", "run_wxkey.bp_cccrypt"),
    ("CCKeyDerivationPBKDF", "run_wxkey.bp_pbkdf"),
]


def _install_breakpoints(dbg):
    for sym, func in BREAKPOINT_SPECS:
        dbg.HandleCommand(
            "breakpoint set -n %s --skip-prologue false" % sym)
        dbg.HandleCommand("breakpoint command add -F %s" % func)


# ── 主流程 ───────────────────────────────────────────────────────────

def run(debugger, proc_name=PROC_NAME, idle=IDLE_TIMEOUT, hard=HARD_TIMEOUT,
        attach_by="name"):
    """等待/附着目标进程，捕获密钥，然后优雅 detach。"""
    dbg = debugger
    dbg.SetAsync(True)

    try:
        open(CAPTURE_FILE, "w").close()
    except OSError:
        pass

    if attach_by == "name":
        print("[wxkey] 等待 %s 启动…" % proc_name, flush=True)
        dbg.HandleCommand("process attach --name %s --waitfor" % proc_name)
    else:
        print("[wxkey] 附着到 pid=%s…" % proc_name, flush=True)
        dbg.HandleCommand("process attach --pid %s" % proc_name)

    proc = None
    t0 = time.time()
    while time.time() - t0 < ATTACH_WAIT:
        time.sleep(0.3)
        t = dbg.GetSelectedTarget()
        if t.IsValid():
            p = t.GetProcess()
            if p.IsValid() and p.GetState() == lldb.eStateStopped:
                proc = p
                break

    if proc is None:
        print("[wxkey] 失败：%.0fs 内未能附着" % ATTACH_WAIT, flush=True)
        return 1

    print("[wxkey] 已附着 pid=%d，安装断点…" % proc.GetProcessID(), flush=True)
    _install_breakpoints(dbg)

    nbp = dbg.GetSelectedTarget().GetNumBreakpoints()
    print("[wxkey] 断点已就绪(%d 个)，放行进程开始捕获" % nbp, flush=True)
    proc.Continue()

    t_start = time.time()
    t_tick = t_start
    reason = "unknown"
    while True:
        time.sleep(0.4)
        st = proc.GetState()
        if st in (lldb.eStateExited, lldb.eStateDetached, lldb.eStateInvalid,
                  lldb.eStateCrashed):
            reason = "进程状态异常 state=%s" % st
            break
        now = time.time()

        # 关键：只有【已经拿到 32 字节库密钥】之后，空闲超时才生效。
        # 否则（微信尚未登录、数据库尚未打开）会一直等下去，给用户留出登录时间。
        if _n32[0] and (now - _last[0]) > idle:
            reason = "已捕获 32 字节库密钥，空闲 %.1fs 收尾" % (now - _last[0])
            break
        if (now - t_start) > hard:
            reason = "达到总时长上限 %.0fs" % hard
            break
        if now - t_tick > 20:
            t_tick = now
            print("[wxkey] 等待中… 已记录 %d 条（32字节库密钥 %d 个）"
                  % (_count[0], _n32[0]), flush=True)

    if proc.GetState() == lldb.eStateRunning:
        proc.Stop()
        time.sleep(0.4)

    err = proc.Detach()
    print("[wxkey] 收尾(%s)，已 detach err=%s，共捕获 %d 条"
          % (reason, err.GetCString() if err.Fail() else "-", _count[0]),
          flush=True)
    return 0


def __lldb_init_module(debugger, internal_dict):
    pass
