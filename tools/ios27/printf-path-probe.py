#!/usr/bin/env python3
"""Instrument the printf -> console output path with pmsg slot-84 site probes.

The first printf() executed during boot is _oslog_init_firehose's
"Firehose configured: %u chunks, %u io pages" (kernel_bootstrap_log uses
kprintf instead). Each BL thunk writes a repeated 8-bit pre-code before the
original call and a post-code after it returns, into pmsg slot 84 via the
static TTBR1 alias:

    A5_PMSG_VA = 0xffffffe000200000
    slot 84 VA = A5_PMSG_VA + 0x4100 + 84 * 16 = 0xffffffe000204640

Codes are from a 16-code set with pairwise Hamming distance >= 4, repeated in
all 8 bytes of the slot. Caller's X30 is restored after BL so the thunk returns
to the original call site.
"""
import hashlib
import struct
import sys

SLOT84_VA = 0xFFFFFFE000204640
TEXT_BASE = 0xFFFFFFF007004000
BASE = 0xFFFFFFF007000000

# (VA offset from TEXT_BASE-0x4000, pre_code, post_code, description)
SITES = [
    (0x3AC9A0, 0x00, 0x0F, 'printf -> vsnprintf'),
    (0x3AD8D8, 0x33, 0x3C, 'vsnprintf -> printf buffer flush'),
    (0x57EF2C, 0x55, 0x5A, 'flush -> diagnostic output'),
    (0x57F600, 0x66, 0x69, 'output -> early return check'),
    (0x57F67C, 0x96, 0x99, 'output -> lock acquire'),
    (0x57F6C0, 0xA5, 0xAA, 'output -> disable preemption'),
    (0x57F73C, 0xC3, 0xCC, 'output -> console write'),
    (0x57F2E8, 0xF0, 0xFF, 'console write -> serial putc'),
]
CODES = [c for _, pre, post, _ in SITES for c in (pre, post)]
for i, a in enumerate(CODES):
    for b in CODES[i + 1:]:
        assert bin(a ^ b).count('1') >= 4, (hex(a), hex(b))


def bl(off):
    assert -(1 << 27) <= off < (1 << 27), off
    return 0x94000000 | ((off // 4) & 0x3FFFFFF)


def mov_imm64(reg, val):
    out = []
    for shift in (0, 16, 32, 48):
        part = (val >> shift) & 0xFFFF
        if part or shift == 0:
            out.append((0xD2800000 if shift == 0 else 0xF2A00000 if shift == 16 else
                        0xF2C00000 if shift == 32 else 0xF2E00000) | (part << 5) | reg)
    return out


def write_slot_words(code, tmp=10):
    val = code * 0x0101010101010101
    return mov_imm64(tmp, SLOT84_VA) + mov_imm64(11, val) + [
        0xF9000000 | (tmp << 5) | 11,    # STR X11, [X10]
        0xD5033F9F,                      # DSB SY
    ]


def save_regs():
    return [
        0xD100C3FF,                      # SUB SP, SP, #0x30
        0xA9000000 | (11 << 10) | (31 << 5) | 10,
        0xF9000800 | (31 << 5) | 30,     # STR X30, [SP,#0x10]
    ]


def restore_pre():
    return [0xA9400000 | (11 << 10) | (31 << 5) | 10]


def post_probe(code):
    return [
        0xA9020000 | (11 << 10) | (31 << 5) | 10,   # STP X10, X11, [SP,#0x20]
    ] + write_slot_words(code) + [
        0xA9420000 | (11 << 10) | (31 << 5) | 10,   # LDP X10, X11, [SP,#0x20]
        0xF9400800 | (31 << 5) | 30,                # LDR X30, [SP,#0x10]
        0x9100C3FF,                                 # ADD SP, SP, #0x30
    ]


def main():
    path = sys.argv[1]
    dry = '--dry-run' in sys.argv
    d = bytearray(open(path, 'rb').read())
    ncmds, = struct.unpack_from('<I', d, 16)
    off = 32
    kd = None
    for i in range(ncmds):
        cmd, sz = struct.unpack_from('<II', d, off)
        if cmd == 0x19:
            name, va, vs, fo, fs, mp, ip, ns, fl = struct.unpack_from('<16sQQQQIIII', d, off + 8)
            if name.rstrip(b'\0') == b'__KLD':
                kd = (va, fo, fs)
        off += sz
    kd_va, kd_fo, kd_fsz = kd
    last = max((i + 4 for i in range(0, kd_fsz - 3, 4)
                if d[kd_fo + i:kd_fo + i + 4] != b'\0\0\0\0'), default=0)
    pool = (kd_fo + last + 15) & ~15
    pool_end = kd_fo + kd_fsz
    print(f'__KLD probe pool {pool:#x}..{pool_end:#x}')
    cur = pool
    for rel, pre, post, desc in SITES:
        site_va = BASE + rel
        site_fo = site_va - TEXT_BASE
        w, = struct.unpack_from('<I', d, site_fo)
        assert (w & 0xFC000000) == 0x94000000, (desc, hex(w))
        disp = w & 0x03FFFFFF
        if disp & (1 << 25):
            disp -= (1 << 26)
        target = site_va + disp * 4
        pro = save_regs() + write_slot_words(pre) + restore_pre()
        bl_va = kd_va + cur + len(pro) * 4 - kd_fo
        body = pro + [bl(target - bl_va)] + post_probe(post) + [0xD65F03C0]
        assert cur + len(body) * 4 <= pool_end, 'probe pool exhausted'
        tva = kd_va + cur - kd_fo
        print(f'  code {pre:02x}/{post:02x}: {desc:34s} site {site_va:#x} -> thunk {tva:#x}')
        if not dry:
            struct.pack_into('<I', d, site_fo, bl(tva - site_va))
            for k, tw in enumerate(body):
                struct.pack_into('<I', d, cur + k * 4, tw)
        cur += len(body) * 4
    if dry:
        print('dry run: no file written')
        return
    open(path, 'wb').write(d)
    print('wrote', path, len(d), hashlib.sha256(d).hexdigest())


if __name__ == '__main__':
    main()
