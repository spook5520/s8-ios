#!/usr/bin/env python3
"""Redirect start_first_cpu's XNUELTE1 entry marker into the mapped DIAG_BASE page.

The dreamlte UEFI firmware maps DIAG_BASE (0x92000000) but not the kernel's
original A5XELTE_MARKER_PA (0x91fff100), so loader.c's pa_translates() guard
skipped the previous-run entry marker and could not tell "kernel never entered"
from "kernel entered and died".  Rewrite the two movk immediates in
MOV64 x10, A5XELTE_MARKER_PA so the same 8-byte "XNUELTE1" stamp lands at
0x92003F40: inside the mapped ramoops page, past the loader log's DIAG_MAX
(0x3f00) limit, so it survives into the next loader run.

usage: patch-entry-marker.py KERNEL
"""
import struct
import sys

OLD_PA = 0x91fff100
NEW_PA = 0x92003f40
OLD = (0xf2b23fea, 0xf29e200a)   # movk x10,#0x91ff,lsl#16 ; movk x10,#0xf100
NEW = (0xf2b2400a, 0xf287e80a)   # movk x10,#0x9200,lsl#16 ; movk x10,#0x3f40


def decode_movk_x10(w):
    assert (w & 0x1f) == 10 and (w >> 23) == 0x1e5, f"not movk x10: {w:#x}"
    return ((w >> 5) & 0xffff) << (((w >> 21) & 3) * 16)


def main():
    assert decode_movk_x10(OLD[0]) | decode_movk_x10(OLD[1]) == OLD_PA
    assert decode_movk_x10(NEW[0]) | decode_movk_x10(NEW[1]) == NEW_PA
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    path = sys.argv[1]
    data = bytearray(open(path, "rb").read())
    old, new = struct.pack("<II", *OLD), struct.pack("<II", *NEW)
    n = data.count(old)
    if n != 1:
        raise SystemExit(f"expected exactly 1 marker sequence, found {n}")
    i = data.index(old)
    data[i:i + len(old)] = new
    with open(path, "wb") as f:
        f.write(data)
    print(f"entry marker: {OLD_PA:#x} -> {NEW_PA:#x} (1 patch at file offset {i:#x})")


if __name__ == "__main__":
    main()
