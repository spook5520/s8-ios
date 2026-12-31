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
No PC-relative instruction is ever relocated to a thunk of another section.

The BL sites are found by their target symbol rather than by fixed offsets, so
the probes survive source changes inside _oslog_init_firehose (for example the
OSLOG-FH printf diagnostics of xnu/12377/60-oslog-firehose-diag.patch, which
move every call site):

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

# (pre_code, post_code, target symbol, occurrence index, description)
SITES = [
    (0xF0, 0x3C, '_PE_parse_boot_argn', 0, 'PE_parse_boot_argn(firehose_chunk_count)'),
    (0x0F, 0xC3, '_PE_parse_boot_argn', 1, 'PE_parse_boot_argn(firehose_io_pages)'),
    (0xAA, 0x55, '___firehose_kernel_configuration_valid', 0, '___firehose_kernel_configuration_valid'),
    (0xCC, 0x33, '_kmem_alloc_guard', 0, 'kmem_alloc_guard'),
    (0x66, 0x99, '___firehose_buffer_create', 0, '___firehose_buffer_create'),
]
PRINTF_CODES = (0x5A, 0xA5)
CODES = [0x00] + [c for pre, post, _, _, _ in SITES for c in (pre, post)] + list(PRINTF_CODES)
for i, a in enumerate(CODES):
    for b in CODES[i + 1:]:
        assert bin(a ^ b).count('1') >= 4, (hex(a), hex(b))


def bl(off):
    assert -(1 << 27) <= off < (1 << 27), off
    return 0x94000000 | ((off // 4) & 0x3FFFFFF)


def is_bl(w):
    return (w & 0xFC000000) == 0x94000000


def bl_target(w, va):
    disp = w & 0x03FFFFFF
    if disp & (1 << 25):
        disp -= (1 << 26)
    return va + disp * 4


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


def adrp_page(w, va):
    """Return (Rd, page_addr) for ADRP, else None."""
    if (w & 0x9F000000) != 0x90000000:
        return None
    immlo = (w >> 29) & 3
    immhi = (w >> 5) & 0x7FFFF
    imm = (immhi << 2) | immlo
    if imm & (1 << 20):
        imm -= (1 << 21)
    return w & 0x1F, (va & ~0xFFF) + (imm << 12)


def add_imm(w):
    """Return (Rd, Rn, imm) for 64-bit ADD (immediate), else None."""
    if (w & 0xFF800000) != 0x91000000:
        return None
    imm12 = (w >> 10) & 0xFFF
    if (w >> 22) & 1:
        imm12 <<= 12
    return w & 0x1F, (w >> 5) & 0x1F, imm12


def load_segments(d):
    ncmds, = struct.unpack_from('<I', d, 16)
    off = 32
    segs = []
    for _ in range(ncmds):
        cmd, sz = struct.unpack_from('<II', d, off)
        if cmd == 0x19:
            name, va, vs, fo, fs, mp, ip, ns, fl = struct.unpack_from('<16sQQQQIIII', d, off + 8)
            segs.append((name.rstrip(b'\0').decode(), va, vs, fo, fs, mp, ip))
        off += sz
    return segs


def fo_to_va(segs, pos):
    for _name, va, _vs, fo, fs, _mp, _ip in segs:
        if fo <= pos < fo + fs:
            return va + (pos - fo)
    return None


def find_printf_string_site(d, segs, fo, func_va, text, scan=0x800):
    """Find the BL to printf whose X0 format string is the given literal."""
    needle = text.encode()
    str_va = None
    pos = d.find(needle)
    while pos != -1:
        str_va = fo_to_va(segs, pos)
        if str_va is not None:
            break
        pos = d.find(needle, pos + 1)
    if str_va is None:
        return None
    adrp_x = {}
    for k in range(0, scan, 4):
        w, = struct.unpack_from('<I', d, fo + k)
        va = func_va + k
        a = adrp_page(w, va)
        if a is not None:
            adrp_x[a[0]] = a[1]
            continue
        add = add_imm(w)
        if add is not None and add[0] == 0 and add[1] == 0 and adrp_x.get(0) is not None:
            if adrp_x[0] + add[2] == str_va:
                # printf is normally the next BL; allow a couple of mov args.
                for m in range(k + 4, min(k + 24, scan), 4):
                    w2, = struct.unpack_from('<I', d, fo + m)
                    if is_bl(w2):
                        return m
                    if adrp_page(w2, func_va + m) is not None:
                        break
        if is_bl(w):
            adrp_x.pop(0, None)
    return None


def main():
    path = sys.argv[1]
    dry = '--dry-run' in sys.argv
    d = bytearray(open(path, 'rb').read())
    ncmds, = struct.unpack_from('<I', d, 16)
    off = 32
    symtab = None
    segs = load_segments(d)
    for i in range(ncmds):
        cmd, sz = struct.unpack_from('<II', d, off)
        if cmd == 0x2:
            symtab = struct.unpack_from('<IIII', d, off + 8)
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
    print(f'_oslog_init_firehose {va:#x}, entry {orig_entry:#010x}')

    wanted = {}
    for n, (_pre, _post, target, idx, _desc) in enumerate(SITES):
        wanted.setdefault(target, []).append((idx, n))
    found = {}
    seen = {}
    for k in range(0, 0x800, 4):
        site_va = va + k
        w, = struct.unpack_from('<I', d, fo + k)
        if not is_bl(w):
            continue
        tgt = bl_target(w, site_va)
        for target, reqs in wanted.items():
            if syms.get(target) == tgt:
                n_seen = seen.get(target, 0)
                seen[target] = n_seen + 1
                for idx, n in reqs:
                    if idx == n_seen and n not in found:
                        found[n] = k
    missing = [SITES[n][4] for n in range(len(SITES)) if n not in found]
    if missing:
        raise SystemExit('site(s) not found in _oslog_init_firehose: ' + ', '.join(missing))
    sites = [(found[n], pre, post, desc)
             for n, (pre, post, _target, _idx, desc) in enumerate(SITES)]

    p = find_printf_string_site(d, segs, fo, va, 'Firehose configured')
    if p is None:
        print('  note: printf("Firehose configured") site not found; skipping it')
    else:
        sites.append((p, PRINTF_CODES[0], PRINTF_CODES[1], 'printf(Firehose configured)'))
        print(f'  printf("Firehose configured") BL at +{p:#x}')
    sites.sort()

    kd = [s for s in segs if s[0] == '__KLD'][0]
    kd_fo, kd_fsz = kd[3], kd[4]
    last = max((i + 4 for i in range(0, kd_fsz - 3, 4)
                if d[kd_fo + i:kd_fo + i + 4] != b'\0\0\0\0'), default=0)
    pool = (kd_fo + last + 15) & ~15
    pool_end = kd_fo + kd_fsz
    print(f'__KLD probe pool {pool:#x}..{pool_end:#x}')

    # Entry thunk: write code 0, then perform the original first instruction.
    entry_ok = ((orig_entry & 0xFC000000) not in (0x14000000, 0x94000000)
                and (orig_entry & 0xFFFFFC1F) != 0xD61F0000
                and orig_entry != 0xD65F03C0)
    cur = pool
    if entry_ok:
        body = write_slot_words(0) + [orig_entry, 0xD65F03C0]
        assert cur + len(body) * 4 <= pool_end, 'probe pool exhausted'
        tva = kd[1] + cur - kd_fo
        print(f'  code 00: entry                                        '
              f'site {va:#x} -> thunk {tva:#x} ({len(body) * 4} B)')
        if not dry:
            struct.pack_into('<I', d, fo, bl(tva - va))
            for k, tw in enumerate(body):
                struct.pack_into('<I', d, cur + k * 4, tw)
        cur += len(body) * 4
    else:
        print('  note: entry is a branch; entry probe skipped')

    for rel, pre, post, desc in sites:
        site_va = va + rel
        site_fo = fo + rel
        w, = struct.unpack_from('<I', d, site_fo)
        assert is_bl(w), (desc, hex(w))
        target = bl_target(w, site_va)
        pro = save_regs() + write_slot_words(pre) + restore_pre()
        bl_va = kd[1] + cur + len(pro) * 4 - kd_fo
        body = pro + [
            bl(target - bl_va),
        ] + post_probe(post) + [
            0xD65F03C0,                                  # RET -> site_va + 4 (caller's X30)
        ]
        assert cur + len(body) * 4 <= pool_end, 'probe pool exhausted'
        tva = kd[1] + cur - kd_fo
        print(f'  code {pre:02x}/{post:02x}: {desc:42s} '
              f'site {site_va:#x} (+{rel:#x}) -> thunk {tva:#x} ({len(body) * 4} B)')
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
