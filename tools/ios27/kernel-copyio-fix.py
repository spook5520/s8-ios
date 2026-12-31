#!/usr/bin/env python3
"""Repair the __TEXT,__copyio_vectors recovery table after a Linux (cctools ld64) link.

Why: machine_routines_asm.s writes each entry as

    .quad  Lcre_start - _copyio_recover_table
    .quad  end_addr   - _copyio_recover_table
    .quad  recovery   - _copyio_recover_table

A subtractor whose two symbols live in different sections (the code in
__TEXT_EXEC, the table in __TEXT) is resolved by the linker. On macOS Apple's
ld64 resolves it correctly; cctools ld64 on the Linux build leaves every
diff biased by

    bias = 2**36 - (__TEXT vmaddr - LOW_GLOBAL_BASE_ADDRESS)

so find_copyio_recovery_entry() matches no caller: the first copyin/copyout
fault on a page not yet mapped is a Kernel data abort instead of the
recovery (v53..v61 on dreamlte: __bcopyout+0xc0 in load_init_program_at_path).
All 54 targets are small offsets inside __TEXT_EXEC (__bcopyin..__bcopyout);
the bias is derivable from the image base alone, and the repair is checked
before anything is written. Idempotent: a table that already resolves into
__TEXT_EXEC is left alone.

usage: kernel-copyio-fix.py KERNEL [-o OUT]
"""
import struct
import sys

LC_SEGMENT_64 = 0x19
LC_SYMTAB = 0x2
LOW_GLOBAL_BASE_ADDRESS = 0xFFFF_FFF0_0000_0000
MASK36 = (1 << 36) - 1
ENTRY = 24


def parse(d):
    ncmds, = struct.unpack_from("<I", d, 16)
    off = 32
    segs, secs, symtab = {}, {}, None
    for _ in range(ncmds):
        cmd, size = struct.unpack_from("<II", d, off)
        if cmd == LC_SEGMENT_64:
            name = d[off + 8:off + 24].split(b"\0")[0].decode()
            va, vsz, fo, fsz = struct.unpack_from("<QQQQ", d, off + 24)
            segs[name] = (va, vsz, fo, fsz)
            nsects, = struct.unpack_from("<I", d, off + 64)
            so = off + 72
            for _ in range(nsects):
                sn = d[so:so + 16].split(b"\0")[0].decode()
                sg = d[so + 16:so + 32].split(b"\0")[0].decode()
                addr, sz, foff = struct.unpack_from("<QQI", d, so + 32)
                secs[(sg, sn)] = (addr, sz, foff)
                so += 80
        elif cmd == LC_SYMTAB:
            symtab = struct.unpack_from("<IIII", d, off + 8)
        off += size
    return segs, secs, symtab


def symbol(d, symtab, want):
    symoff, nsyms, stroff, strsize = symtab
    st = d[stroff:stroff + strsize]
    for j in range(nsyms):
        strx, typ, sect, desc, val = struct.unpack_from("<IBBHQ", d, symoff + j * 16)
        end = st.find(b"\0", strx)
        if st[strx:end].decode("utf-8", "replace") == want:
            return val
    return None


def targets_ok(vals, table, exec_lo, exec_hi):
    if len(vals) % 3:
        return False
    for i in range(0, len(vals), 3):
        a, b, c = vals[i], vals[i + 1], vals[i + 2]
        if a >= b:
            return False
        for v in (a, b, c):
            t = (table + v) & ((1 << 64) - 1)
            if not (exec_lo <= t < exec_hi) or t & 3:
                return False
    return True


def main(argv):
    if len(argv) not in (2, 4) or (len(argv) == 4 and argv[2] != "-o"):
        sys.exit(__doc__.split("usage:")[-1].strip())
    src = argv[1]
    dst = argv[3] if len(argv) == 4 else src
    d = bytearray(open(src, "rb").read())
    segs, secs, symtab = parse(d)
    assert symtab, "no LC_SYMTAB"
    for need in ("__TEXT", "__TEXT_EXEC"):
        assert need in segs, "no %s segment" % need
    assert ("__TEXT", "__copyio_vectors") in secs, "no __TEXT,__copyio_vectors section"
    image_base = segs["__TEXT"][0]
    exec_lo, exec_vsz = segs["__TEXT_EXEC"][0], segs["__TEXT_EXEC"][1]
    exec_hi = exec_lo + exec_vsz
    table = symbol(d, symtab, "_copyio_recover_table")
    table_end = symbol(d, symtab, "_copyio_recover_table_end")
    assert table is not None and table_end is not None, "copyio table symbols missing"
    sec_addr, sec_size, sec_off = secs[("__TEXT", "__copyio_vectors")]
    assert sec_addr == table, "table symbol %#x != section %#x" % (table, sec_addr)
    n = (table_end - table) // ENTRY
    assert n > 0 and n * ENTRY <= sec_size, (n, sec_size)

    vals = list(struct.unpack_from("<%dQ" % (n * 3), d, sec_off))
    if targets_ok(vals, table, exec_lo, exec_hi):
        print("copyio-fix: %d entries already resolve into __TEXT_EXEC; left alone" % n)
        if dst != src:
            open(dst, "wb").write(d)
        return 0

    bias = (image_base - LOW_GLOBAL_BASE_ADDRESS) & MASK36
    fixed = [(v + bias) & MASK36 for v in vals]
    if not targets_ok(fixed, table, exec_lo, exec_hi):
        sys.exit("copyio-fix: %d entries do not resolve with bias %#x (image base %#x); refusing to write"
                 % (n, bias, image_base))
    struct.pack_into("<%dQ" % (n * 3), d, sec_off, *fixed)
    open(dst, "wb").write(d)
    print("copyio-fix: %d entries repaired (image base %#x, bias %#x): %#x -> %#x"
          % (n, image_base, bias, vals[0], fixed[0]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
