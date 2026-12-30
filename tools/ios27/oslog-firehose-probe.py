#!/usr/bin/env python3
"""Instrument _oslog_init_firehose with pmsg slot-85 site probes.

The function comes from libfirehose_kernel.a (no source in the xnu tree), so we
patch its BL sites in the linked Mach-O. Each probe writes a small code into
pmsg slot 85 through the static TTBR1 alias installed before TTBR0 teardown:

    A5_PMSG_VA = VM_MIN_KERNEL_ADDRESS + ARM_TT_L2_SIZE = 0xffffffe000200000
    slot 85 VA = A5_PMSG_VA + 0x4100 + 85 * 16 = 0xffffffe000204650

Codes:
    0  function entry
    1  PE_parse_boot_argn("firehose_chunk_count")
    2  PE_parse_boot_argn("firehose_io_pages")
    3  ___firehose_kernel_configuration_valid()
    4  kmem_alloc_guard()
    5  ___firehose_buffer_create()
    6  printf("Firehose configured: ...")

Original BL targets are executed verbatim inside each thunk, so the only
behavioural change is one 8-byte store + dsb sy per site.
"""
import hashlib
import struct
import sys

SLOT85_VA = 0xFFFFFFE000204650
TEXT_BASE = 0xFFFFFFF007004000

# Relative to _oslog_init_firehose; (offset, code, description)
SITES = [
    (0x00, 0, 'entry'),
    (0x4C, 1, 'PE_parse_boot_argn(firehose_chunk_count)'),
    (0x74, 2, 'PE_parse_boot_argn(firehose_io_pages)'),
    (0x94, 3, '___firehose_kernel_configuration_valid'),
    (0x108, 4, 'kmem_alloc_guard'),
    (0x128, 5, '___firehose_buffer_create'),
    (0x144, 6, 'printf(Firehose configured)'),
]


def bl(off):
    assert -(1 << 27) <= off < (1 << 27), off
    return 0x94000000 | ((off // 4) & 0x3FFFFFF)


def mov_imm64(reg, val):
    out = []
    for shift in (0, 16, 32, 48):
        part = (val >> shift) & 0xFFFF
        if part:
            out.append((0xD2800000 if shift == 0 else 0xF2A00000 if shift == 16 else
                        0xF2C00000 if shift == 32 else 0xF2E00000) | (part << 5) | reg)
    return out


def write_slot_words(code, tmp=10):
    return mov_imm64(tmp, SLOT85_VA) + [
        0xD2800000 | (code << 5) | 11,   # MOV X11, #code
        0xF9000000 | (tmp << 5) | 11,    # STR X11, [X10]
        0xD5033F9F,                      # DSB SY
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

    cur = pool
    for rel, code, desc in SITES:
        site_va = va + rel
        site_fo = fo + rel
        w, = struct.unpack_from('<I', d, site_fo)
        body = []
        if code == 0:
            # Entry: write code 0, then perform the original SUB SP, SP, #0x50.
            body = write_slot_words(0) + [orig_entry, 0xD65F03C0]
        else:
            assert (w & 0xFC000000) == 0x94000000, (desc, hex(w))
            # Sign-extend the 26-bit BL displacement explicitly.
            disp = w & 0x03FFFFFF
            if disp & (1 << 25):
                disp -= (1 << 26)
            target = site_va + disp * 4
            pro = write_slot_words(code) + [
                0xD10083FF,                                      # SUB SP, SP, #0x20
                0xA9000000 | (30 << 10) | (31 << 5) | 9,        # STP X9, X30, [SP]
            ]
            bl_va = kd[1] + cur + len(pro) * 4 - kd_fo
            body = pro + [
                bl(target - bl_va),                              # BL original target
                0xA9400000 | (30 << 10) | (31 << 5) | 9,        # LDP X9, X30, [SP]
                0x910083FF,                                      # ADD SP, SP, #0x20
                0xD65F03C0,                                      # RET -> site_va + 4
            ]
        assert cur + len(body) * 4 <= pool_end, 'probe pool exhausted'
        tva = kd[1] + cur - kd_fo
        print(f'  code {code}: {desc:42s} site {site_va:#x} -> thunk {tva:#x} ({len(body) * 4} B)')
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
