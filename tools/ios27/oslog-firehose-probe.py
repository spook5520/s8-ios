#!/usr/bin/env python3
"""Instrument _oslog_init_firehose with robust pmsg slot-85 site probes.

The function comes from libfirehose_kernel.a (no source in the xnu tree), so we
patch its instructions in the linked Mach-O. Each probe writes an 8-byte
repeated code into pmsg slot 85 through the static TTBR1 alias installed before
TTBR0 teardown:

    A5_PMSG_VA = VM_MIN_KERNEL_ADDRESS + ARM_TT_L2_SIZE = 0xffffffe000200000
    slot 85 VA = A5_PMSG_VA + 0x4100 + 85 * 16 = 0xffffffe000204650

Codes are chosen with pairwise Hamming distance >= 4 and repeated in all 8
bytes of the slot, so majority-per-bit decoding survives ramoops bit flips.
Both pre-call and post-call sites are instrumented.

    code  site
    0x00  entry
    0xF0  pre  PE_parse_boot_argn("firehose_chunk_count")
    0x3C  post PE_parse_boot_argn("firehose_chunk_count") returned
    0x0F  pre  PE_parse_boot_argn("firehose_io_pages")
    0xC3  post PE_parse_boot_argn("firehose_io_pages") returned
    0xAA  pre  ___firehose_kernel_configuration_valid
    0x55  post configuration_valid returned
    0xCC  pre  kmem_alloc_guard
    0x33  post kmem_alloc_guard returned
    0x66  pre  ___firehose_buffer_create
    0x99  post firehose_buffer_create returned
    0x5A  pre  printf("Firehose configured")
    0xA5  post printf returned / epilogue

Original instructions execute verbatim inside each thunk with X10/X11/X30
preserved, so the only behavioural change is one 8-byte store + dsb sy.
"""
import hashlib
import struct
import sys

SLOT85_VA = 0xFFFFFFE000204650
TEXT_BASE = 0xFFFFFFF007004000

# Relative to _oslog_init_firehose; (offset, code, description, is_bl)
SITES = [
    (0x00, 0x00, 'entry', False),
    (0x4C, 0xF0, 'PE_parse_boot_argn(firehose_chunk_count)', True),
    (0x50, 0x3C, 'firehose_chunk_count returned', False),
    (0x74, 0x0F, 'PE_parse_boot_argn(firehose_io_pages)', True),
    (0x78, 0xC3, 'firehose_io_pages returned', False),
    (0x94, 0xAA, '___firehose_kernel_configuration_valid', True),
    (0x98, 0x55, 'configuration_valid returned', False),
    (0x108, 0xCC, 'kmem_alloc_guard', True),
    (0x10C, 0x33, 'kmem_alloc_guard returned', False),
    (0x128, 0x66, '___firehose_buffer_create', True),
    (0x12C, 0x99, 'firehose_buffer_create returned', False),
    (0x144, 0x5A, 'printf(Firehose configured)', True),
    (0x148, 0xA5, 'printf returned / epilogue', False),
]
CODES = [c for _, c, _, _ in SITES]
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
    for rel, code, desc, is_bl in SITES:
        site_va = va + rel
        site_fo = fo + rel
        w, = struct.unpack_from('<I', d, site_fo)
        body = []
        if code == 0:
            # Entry: X10/X11 are not live yet; write code 0 then original prologue.
            body = write_slot_words(0) + [orig_entry, 0xD65F03C0]
        else:
            # Save X10/X11 (and X30 for BL) around the store so the original
            # instruction sees exactly the register state it would otherwise see.
            pro = [
                0xD10083FF,                                      # SUB SP, SP, #0x20
                0xA9000000 | (11 << 10) | (31 << 5) | 10,        # STP X10, X11, [SP]
                0xF9000800 | (31 << 5) | 30,                     # STR X30, [SP,#0x10]
            ]
            ep = [
                0xA9400000 | (11 << 10) | (31 << 5) | 10,        # LDP X10, X11, [SP]
                0xF9400800 | (31 << 5) | 30,                     # LDR X30, [SP,#0x10]
                0x910083FF,                                      # ADD SP, SP, #0x20
            ]
            if is_bl:
                assert (w & 0xFC000000) == 0x94000000, (desc, hex(w))
                disp = w & 0x03FFFFFF
                if disp & (1 << 25):
                    disp -= (1 << 26)
                target = site_va + disp * 4
                bl_va = kd[1] + cur + len(pro + write_slot_words(code) + ep) * 4 - kd_fo
                body = pro + write_slot_words(code) + ep + [
                    bl(target - bl_va),
                    0xD65F03C0,                                  # RET -> site_va + 4
                ]
            else:
                assert (w & 0xFC000000) != 0x14000000 and (w & 0xFF000010) != 0x54000000, \
                    ('PC-relative branch cannot be relocated to thunk', desc, hex(w))
                body = pro + write_slot_words(code) + ep + [
                    w,                                           # original instruction
                    0xD65F03C0,                                  # RET -> site_va + 4
                ]
        assert cur + len(body) * 4 <= pool_end, 'probe pool exhausted'
        tva = kd[1] + cur - kd_fo
        print(f'  code {code:02x}: {desc:44s} site {site_va:#x} -> thunk {tva:#x} ({len(body) * 4} B)')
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
