#!/usr/bin/env python3
"""Instrument _oslog_init_firehose with robust pmsg slot-85 site probes.

The function comes from libfirehose_kernel.a (no source in the xnu tree), so we
patch its BL sites in the linked Mach-O. Each thunk writes a repeated 8-byte
code into pmsg slot 85 through the static TTBR1 alias installed before TTBR0
teardown, once before the original call (pre-code) and once after it returns
(post-code):

    A5_PMSG_VA = VM_MIN_KERNEL_ADDRESS + ARM_TT_L2_SIZE = 0xffffffe000200000
    slot 85 VA = A5_PMSG_VA + 0x4100 + 85 * 16 = 0xffffffe000204650

Codes are chosen with pairwise Hamming distance >= 4 and repeated in all 8
bytes of the slot, so majority-per-bit decoding survives ramoops bit flips.
No PC-relative instruction is ever relocated to a thunk.

    code  site
    0x00  entry
    0xF0 / 0x3C  PE_parse_boot_argn("firehose_chunk_count")   pre / post
    0x0F / 0xC3  PE_parse_boot_argn("firehose_io_pages")      pre / post
    0xAA / 0x55  ___firehose_kernel_configuration_valid      pre / post
    0xCC / 0x33  kmem_alloc_guard                            pre / post
    0x66 / 0x99  ___firehose_buffer_create                   pre / post
    0x5A / 0xA5  printf("Firehose configured")               pre / post

X10/X11/X30 are saved and restored around every store, so the original call
receives exactly the register state it would have without instrumentation.
"""
import hashlib
import struct
import sys

SLOT85_VA = 0xFFFFFFE000204650
TEXT_BASE = 0xFFFFFFF007004000

# Relative to _oslog_init_firehose; (offset, pre_code, post_code, description)
SITES = [
    (0x4C, 0xF0, 0x3C, 'PE_parse_boot_argn(firehose_chunk_count)'),
    (0x74, 0x0F, 0xC3, 'PE_parse_boot_argn(firehose_io_pages)'),
    (0x94, 0xAA, 0x55, '___firehose_kernel_configuration_valid'),
    (0x108, 0xCC, 0x33, 'kmem_alloc_guard'),
    (0x128, 0x66, 0x99, '___firehose_buffer_create'),
    (0x144, 0x5A, 0xA5, 'printf(Firehose configured)'),
]
CODES = [0x00] + [c for _, pre, post, _ in SITES for c in (pre, post)]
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
    # Repeat the 8-bit code across all 8 bytes of the slot for majority decoding.
    val = code * 0x0101010101010101
    return mov_imm64(tmp, SLOT85_VA) + mov_imm64(11, val) + [
        0xF9000000 | (tmp << 5) | 11,    # STR X11, [X10]
        0xD5033F9F,                      # DSB SY
    ]


def save_regs():
    # 0x30-byte frame: [SP]=pre-call X10/X11, [SP,#0x10]=caller's X30,
    # [SP,#0x20]=post-call X10/X11. Caller's X30 MUST be restored after BL,
    # because BL overwrites X30 with the address of the next instruction.
    return [
        0xD100C3FF,                                      # SUB SP, SP, #0x30
        0xA9000000 | (11 << 10) | (31 << 5) | 10,        # STP X10, X11, [SP]
        0xF9000800 | (31 << 5) | 30,                     # STR X30, [SP,#0x10]
    ]


def restore_pre():
    return [
        0xA9400000 | (11 << 10) | (31 << 5) | 10,        # LDP X10, X11, [SP]
    ]


def post_probe(code):
    return [
        0xA9020000 | (11 << 10) | (31 << 5) | 10,        # STP X10, X11, [SP,#0x20]
    ] + write_slot_words(code) + [
        0xA9420000 | (11 << 10) | (31 << 5) | 10,        # LDP X10, X11, [SP,#0x20]
        0xF9400800 | (31 << 5) | 30,                     # LDR X30, [SP,#0x10] (caller's LR)
        0x9100C3FF,                                      # ADD SP, SP, #0x30
    ]


def main():
    path = sys.argv[1]
    dry = '--dry-run' in sys.argv
    d = bytearray(open(path, 'rb').read())
    ncmds, = struct.unpack_from('<I', d, 16)
    off = 32
    symtab = None
    segs = []
    for i in range(ncmds):
        cmd, sz = struct.unpack_from('<II', d, off)
        if cmd == 0x2:
            symtab = struct.unpack_from('<IIII', d, off + 8)
        elif cmd == 0x19:
            name, va, vs, fo, fs, mp, ip, ns, fl = struct.unpack_from('<16sQQQQIIII', d, off + 8)
            segs.append((name.rstrip(b'\0').decode(), va, vs, fo, fs, mp, ip))
        off += sz
    symoff, nsyms, stroff, strsize = symtab
    syms = {}
    for i in range(nsyms):
        strx, typ, sect, desc, val = struct.unpack_from('<IBBHQ', d, symoff + i * 16)
        if (typ & 0x0E) == 0x0E and val:
            syms[d[stroff + strx:stroff + strx + 80].split(b'\0')[0].decode()] = val
    va = syms['_oslog_init_firehose']
    fo = va - TEXT_BASE
    orig_entry, = struct.unpack_from('<I', d, fo)
    assert orig_entry == 0xD10143FF, hex(orig_entry)  # SUB SP, SP, #0x50

    kd = [s for s in segs if s[0] == '__KLD'][0]
    kd_fo, kd_fsz = kd[3], kd[4]
    last = max((i + 4 for i in range(0, kd_fsz - 3, 4)
                if d[kd_fo + i:kd_fo + i + 4] != b'\0\0\0\0'), default=0)
    pool = (kd_fo + last + 15) & ~15
    pool_end = kd_fo + kd_fsz
    print(f'_oslog_init_firehose {va:#x}, __KLD probe pool {pool:#x}..{pool_end:#x}')

    # Entry thunk: write code 0, then perform the original SUB SP, SP, #0x50.
    body = write_slot_words(0) + [orig_entry, 0xD65F03C0]
    assert pool + len(body) * 4 <= pool_end, 'probe pool exhausted'
    tva = kd[1] + pool - kd_fo
    print(f'  code 00: entry                                        site {va:#x} -> thunk {tva:#x} ({len(body) * 4} B)')
    if not dry:
        struct.pack_into('<I', d, fo, bl(tva - va))
        for k, tw in enumerate(body):
            struct.pack_into('<I', d, pool + k * 4, tw)
    cur = pool + len(body) * 4

    for rel, pre, post, desc in SITES:
        site_va = va + rel
        site_fo = fo + rel
        w, = struct.unpack_from('<I', d, site_fo)
        assert (w & 0xFC000000) == 0x94000000, (desc, hex(w))
        disp = w & 0x03FFFFFF
        if disp & (1 << 25):
            disp -= (1 << 26)
        target = site_va + disp * 4
        pro = save_regs() + write_slot_words(pre) + restore_pre()
        bl_va = kd[1] + cur + len(pro) * 4 - kd_fo
        body = pro + [
            bl(target - bl_va),
        ] + post_probe(post) + [
            0xD65F03C0,                                  # RET -> site_va + 4 (caller's X30)
        ]
        assert cur + len(body) * 4 <= pool_end, 'probe pool exhausted'
        tva = kd[1] + cur - kd_fo
        print(f'  code {pre:02x}/{post:02x}: {desc:42s} site {site_va:#x} -> thunk {tva:#x} ({len(body) * 4} B)')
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
