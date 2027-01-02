#!/usr/bin/env python3
"""Rewrite ARMv8.1 LSE / LRCPC atomics in the iOS 27 XNU kernel Mach-O to ARMv8.0 LL/SC.

Why: darwin-xnu-build compiles libfirehose_kernel.a with Apple clang's default
arm64e/armv8.5 target, which emits LSE atomics (CAS, LDADD, ...) into the kernel's
__TEXT_EXEC. Exynos 8895 (Cortex-A53 + Mongoose M2) is ARMv8.0 and has no LSE.
sleh.c only calls sweet_a64e_emulate()/sweet_lse_emulate() for PSR64_IS_USER64
traps; a kernel-mode LSE instruction panics with "Undefined kernel instruction".
The first one hit is `cas x19, x8, [x24]` in ___firehose_buffer_create + 0x238.

This tool reuses the LL/SC encoder of tools/ios27/lse/lse-rewrite.py:
  - LDAPR{B,H,,} -> LDAR{B,H,,} in place (1:1, stronger ordering)
  - every other LSE word at VA P becomes `BL thunk`, with thunk placed in the
    zero tail of the RX __KLD segment (within +-128 MiB of P). Each thunk is a
    self-contained LL/SC sequence that ends with RET (returning to P+4).
No section sizes or load commands change; the kernel stays a valid Mach-O.

usage: kernel-lse-fix.py IN_KERNELOUT [OUT_KERNEL] [--dry-run]
"""
import importlib.util
import os
import struct
import sys
import types

# lse-rewrite.py imports numpy only for its shared-cache modes; supply a stub so
# its instruction encoder can be reused without requiring numpy on this host.
sys.modules.setdefault("numpy", types.ModuleType("numpy"))
_LSE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lse", "lse-rewrite.py")
_spec = importlib.util.spec_from_file_location("lse_rewrite", _LSE)
lse = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lse)

LC_SEGMENT_64 = 0x19
RET = 0xD65F03C0


def bl(off):
    assert -(1 << 27) <= off < (1 << 27), off
    return 0x94000000 | ((off // 4) & 0x3FFFFFF)


def segments(d):
    ncmds, = struct.unpack_from("<I", d, 16)
    o = 32
    out = []
    for _ in range(ncmds):
        cmd, sz = struct.unpack_from("<II", d, o)
        if cmd == LC_SEGMENT_64:
            name = d[o + 8:o + 24].rstrip(b"\0").decode()
            va, vsz, fo, fsz, maxp, initp = struct.unpack_from("<QQQQII", d, o + 24)
            out.append((name, va, vsz, fo, fsz, maxp, initp))
        o += sz
    return out


def ldar_word(w):
    # a64e-rewrite.py: LDAPR{B,H,,} -> LDAR{B,H,,} in place
    assert (w & 0x3FFFFC00) == 0x38BFC000, hex(w)
    return (w & 0xC00003FF) | 0x08DFFC00


def main():
    args = [a for a in sys.argv[1:] if a != "--dry-run"]
    dry = "--dry-run" in sys.argv[1:]
    if not args:
        raise SystemExit(__doc__)
    src = args[0]
    dst = args[1] if len(args) > 1 else src
    d = bytearray(open(src, "rb").read())
    assert d[:4] == b"\xcf\xfa\xed\xfe", "not a 64-bit Mach-O"
    segs = segments(d)
    byname = {s[0]: s for s in segs}
    tx_name, tx_va, tx_vsz, tx_fo, tx_fsz = byname["__TEXT_EXEC"][:5]
    kd_name, kd_va, kd_vsz, kd_fo, kd_fsz = byname["__KLD"][:5]
    assert byname["__TEXT_EXEC"][5] & 4 and byname["__KLD"][5] & 4, "need RX segments"

    # Free zero tail of __KLD, 16-byte aligned.
    kd = d[kd_fo:kd_fo + kd_fsz]
    last = max((i + 4 for i in range(0, len(kd) - 3, 4) if kd[i:i + 4] != b"\0\0\0\0"), default=0)
    pool = (kd_fo + last + 15) & ~15
    pool_end = kd_fo + kd_fsz
    print(f"__KLD thunk pool: file {pool:#x}..{pool_end:#x} ({pool_end - pool} bytes)")

    sites = []
    # Only RX executable segments can hold kernel instructions.
    for name, va, vsz, fo, fsz, maxp, initp in segs:
        if not (maxp & 4) or not (initp & 4):
            continue
        for off in range(fo, fo + fsz - 3, 4):
            w = int.from_bytes(d[off:off + 4], "little")
            if lse.lse_kind(w) is not None:
                sites.append((name, va + off - fo, off, w))

    print(f"found {len(sites)} ARMv8.1+ atomic / LRCPC sites")
    cur = pool
    for name, pva, off, w in sites:
        kind = lse.lse_kind(w)
        rt, rn, rs = w & 31, (w >> 5) & 31, (w >> 16) & 31
        if kind == "ldapr":
            nw = ldar_word(w)
            print(f"  {name} {pva:#x}: {kind:5s} {w:08x} -> LDAR {nw:08x} (in place)")
            if not dry:
                struct.pack_into("<I", d, off, nw)
            continue
        # B site -> thunk -> B back to P+4 (never BL): a BL clobbers x30, and a
        # leaf function without a prologue saving x30 still needs it for its own
        # ret (that is the firehose flush hang: x30 became P+4 and the last ret
        # looped on the compare).
        words = lse.stub_words(w, redzone=0, sp_extra=0, ret=False)
        assert words, f"cannot encode {w:08x} at {pva:#x}"
        size = (len(words) + 1) * 4
        tva = kd_va + cur - kd_fo
        delta = tva - pva
        assert -(1 << 27) <= delta < (1 << 27), "thunk out of branch range"
        assert cur + size <= pool_end, "thunk pool exhausted"
        print(f"  {name} {pva:#x}: {kind:5s} {w:08x} -> B {tva:#x} ({size} B thunk)")
        if not dry:
            struct.pack_into("<I", d, off, lse.b(delta))
            for k, tw in enumerate(words):
                struct.pack_into("<I", d, cur + k * 4, tw)
            struct.pack_into("<I", d, cur + len(words) * 4,
                             lse.b(pva + 4 - (tva + 4 * len(words))))
        cur += size

    # Post-check: no LSE site remains in any executable segment.
    left = []
    for name, va, vsz, fo, fsz, maxp, initp in segs:
        if not (maxp & 4) or not (initp & 4):
            continue
        for off in range(fo, fo + fsz - 3, 4):
            w = int.from_bytes(d[off:off + 4], "little")
            if lse.lse_kind(w) is not None:
                left.append((name, hex(va + off - fo), hex(w)))
    assert not left, f"LSE sites left: {left}"
    if not dry:
        open(dst, "wb").write(d)
        print(f"wrote {dst}: {len(d)} bytes, sha256 {__import__('hashlib').sha256(d).hexdigest()}")
    else:
        print("dry run: no file written")


if __name__ == "__main__":
    main()
