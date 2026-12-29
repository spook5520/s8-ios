#!/usr/bin/env python3
# SPDX-License-Identifier: MIT-0
"""Fetch the n104ap iOS 27 OS / SystemOS / AppOS images from Apple's IPSW on the fly.

Only HTTP Range requests are used: ZIP64 end of central directory, the central
directory, BuildManifest.plist and the four members needed by prepare-root-inputs.sh
and build-root.sh. The 10.9 GB IPSW itself is never downloaded whole.

AEA decryption uses Apple's public FCS key service URL carried in each archive's
own authenticated metadata (apple_aea.py). Nothing of Apple's is committed or uploaded;
outputs stay in the CI job's local workspace and are deleted from the runner when the
ephemeral job finishes.

usage: fetch_inputs.py OUT_DIR
env:
  IOS27_IPSW_URL  IPSW URL (default: 24B156 iPhone12,1 from api.ipsw.me pin below)
  IOS27_BUILD     expected build (default 24B156)
"""
import json
import os
import plistlib
import struct
import subprocess
import sys
import time
import urllib.request
import zlib
from concurrent.futures import ThreadPoolExecutor, as_completed

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import apple_aea  # noqa: E402

DEFAULT_URL = (
    "https://updates.cdn-apple.com/2026FallFCS/b815e3f4-2fd8-44f9-bfd2-2c1ebf096892/"
    "iPhone12,1_27.2.1_24B156_Restore.ipsw"
)
CHUNK = 8 << 20          # 8 MiB range blocks


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def url_size(url):
    req = urllib.request.Request(url, method="HEAD")
    with urllib.request.urlopen(req, timeout=60) as r:
        return int(r.headers["Content-Length"])


def get_range(url, start, end, retries=10):
    """GET inclusive byte range [start, end] and verify exact length + Content-Range."""
    want = end - start + 1
    if want <= 0:
        return b""
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"Range": f"bytes={start}-{end}"})
            with urllib.request.urlopen(req, timeout=180) as r:
                if r.status != 206:
                    raise OSError(f"expected 206, got {r.status}")
                cr = r.headers.get("Content-Range", "")
                if not cr.startswith(f"bytes {start}-{end}/"):
                    raise OSError(f"bad Content-Range {cr!r} for {start}-{end}")
                buf = bytearray()
                while True:
                    b = r.read(1 << 20)
                    if not b:
                        break
                    buf.extend(b)
                if len(buf) != want:
                    raise OSError(f"short read {len(buf)} != {want} for {start}-{end}")
                return bytes(buf)
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(min(20.0, 1.5 * (2 ** min(attempt, 4))))
    raise RuntimeError(f"range {start}-{end} failed after {retries} tries: {last}")


def parse_zip64(url, total):
    tail_start = max(0, total - 256 * 1024)
    tail = get_range(url, tail_start, total - 1)
    pos = tail.rfind(b"PK\x05\x06")
    if pos < 0:
        raise RuntimeError("EOCD not found in IPSW tail")
    eocd = tail[pos:pos + 22]
    (_, dnum, cdisk, edisk, etot, csize, coff, _) = struct.unpack("<4s4H2IH", eocd)
    if coff == 0xFFFFFFFF or csize == 0xFFFFFFFF or etot == 0xFFFF:
        lpos = pos - 20
        if lpos < 0 or tail[lpos:lpos + 4] != b"PK\x06\x07":
            raise RuntimeError("ZIP64 locator missing")
        _, ldisk, zoff, zdisks = struct.unpack_from("<4sIQI", tail, lpos)
        fixed = get_range(url, zoff, zoff + 55)
        if fixed[:4] != b"PK\x06\x06":
            raise RuntimeError("ZIP64 EOCD signature missing")
        rec_len = 12 + struct.unpack_from("<Q", fixed, 4)[0]
        zrec = fixed if rec_len <= len(fixed) else get_range(url, zoff, zoff + rec_len - 1)
        etot, csize, coff = struct.unpack_from("<QQQ", zrec, 32)
        log(f"ZIP64 EOCD: entries={etot} cd_size={csize} cd_off={coff}")
    if not (0 < csize < 128 * 1024 * 1024) or not (0 < etot < 100000):
        raise RuntimeError(f"implausible central directory size={csize} entries={etot}")
    cd = get_range(url, coff, coff + csize - 1)
    entries = {}
    p = 0
    for _ in range(etot):
        if p + 46 > len(cd) or cd[p:p + 4] != b"PK\x01\x02":
            raise RuntimeError(f"bad central directory entry at {p}")
        method = struct.unpack_from("<H", cd, p + 10)[0]
        crc = struct.unpack_from("<I", cd, p + 16)[0]
        csize, usize = struct.unpack_from("<II", cd, p + 20)
        fnlen, exlen, cmlen = struct.unpack_from("<HHH", cd, p + 28)
        lho = struct.unpack_from("<I", cd, p + 42)[0]
        end = p + 46 + fnlen + exlen + cmlen
        if end > len(cd):
            raise RuntimeError("central directory entry overruns buffer")
        name = cd[p + 46:p + 46 + fnlen].decode("utf-8")
        if csize == 0xFFFFFFFF or usize == 0xFFFFFFFF or lho == 0xFFFFFFFF:
            ep = p + 46 + fnlen
            eend = ep + exlen
            found = False
            while ep + 4 <= eend:
                tag, sz = struct.unpack_from("<HH", cd, ep)
                if ep + 4 + sz > eend:
                    break
                if tag == 0x0001:
                    vp, vend = ep + 4, ep + 4 + sz
                    if usize == 0xFFFFFFFF:
                        usize = struct.unpack_from("<Q", cd, vp)[0]
                        vp += 8
                    if csize == 0xFFFFFFFF:
                        csize = struct.unpack_from("<Q", cd, vp)[0]
                        vp += 8
                    if lho == 0xFFFFFFFF:
                        lho = struct.unpack_from("<Q", cd, vp)[0]
                        vp += 8
                    found = True
                    break
                ep += 4 + sz
            if not found:
                raise RuntimeError(f"ZIP64 extra field missing for {name}")
        entries[name] = dict(method=method, crc=crc, csize=csize, usize=usize, lho=lho)
        p = end
    return entries


def member_data_offset(url, e):
    lh = get_range(url, e["lho"], e["lho"] + 29)
    if lh[:4] != b"PK\x03\x04":
        raise RuntimeError(f"bad local file header at {e['lho']}")
    fnlen, exlen = struct.unpack_from("<HH", lh, 26)
    return e["lho"] + 30 + fnlen + exlen


def fetch_member(url, e, dst_part):
    off = member_data_offset(url, e)
    csize = e["csize"]
    if csize == 0 or e["usize"] > 64 * 1024 * 1024 * 1024:
        raise RuntimeError(f"implausible member csize={csize} usize={e['usize']}")
    fd = os.open(dst_part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    try:
        os.ftruncate(fd, csize)
        tasks = [(i, i * CHUNK, min(csize, (i + 1) * CHUNK) - 1)
                 for i in range((csize + CHUNK - 1) // CHUNK)]
        done = 0
        lock = __import__("threading").Lock()

        def work(s_rel, e_rel):
            return get_range(url, off + s_rel, off + e_rel)

        t0 = time.time()
        with ThreadPoolExecutor(max_workers=16) as pool:
            futs = {pool.submit(work, a, b): (a, b) for _, a, b in tasks}
            for fut in as_completed(futs):
                a, b = futs[fut]
                data = fut.result()
                os.pwrite(fd, data, a)
                with lock:
                    done += len(data)
                    if done % (512 << 20) < CHUNK or done == csize:
                        dt = time.time() - t0
                        log(f"  {os.path.basename(dst_part)}: {done / (1 << 30):.2f}/{csize / (1 << 30):.2f} GiB "
                            f"({done / 1048576 / max(dt, 0.01):.0f} MiB/s)")
        os.fsync(fd)
    finally:
        os.close(fd)


def main():
    out = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else "inputs")
    os.makedirs(out, exist_ok=True)
    url = os.environ.get("IOS27_IPSW_URL", DEFAULT_URL)
    want_build = os.environ.get("IOS27_BUILD", "24B156")
    device_class = os.environ.get("DEVICE_CLASS", "n104ap")

    log(f"probing {url}")
    total = url_size(url)
    log(f"IPSW size {total} bytes")
    entries = parse_zip64(url, total)
    log(f"central directory: {len(entries)} entries")

    bm_name = "BuildManifest.plist"
    bm_e = entries[bm_name]
    bm_off = member_data_offset(url, bm_e)
    bm_raw = get_range(url, bm_off, bm_off + bm_e["csize"] - 1)
    if bm_e["method"] == 8:
        d = zlib.decompressobj(-15)
        bm_bytes = d.decompress(bm_raw) + d.flush()
    elif bm_e["method"] == 0:
        bm_bytes = bm_raw
    else:
        raise RuntimeError(f"unsupported BuildManifest method {bm_e['method']}")
    if len(bm_bytes) != bm_e["usize"] or (zlib.crc32(bm_bytes) & 0xFFFFFFFF) != bm_e["crc"]:
        raise RuntimeError("BuildManifest CRC/size mismatch")
    with open(os.path.join(out, "BuildManifest.plist"), "wb") as f:
        f.write(bm_bytes)
    bm = plistlib.loads(bm_bytes)
    if bm.get("ProductBuildVersion") != want_build:
        raise RuntimeError(f"IPSW build {bm.get('ProductBuildVersion')} != wanted {want_build}")

    paths = None
    for ident in bm["BuildIdentities"]:
        info = ident.get("Info", {})
        if info.get("DeviceClass") == device_class and info.get("RestoreBehavior") == "Erase":
            m = ident["Manifest"]
            paths = (
                m["OS"]["Info"]["Path"],
                m["Cryptex1,SystemOS"]["Info"]["Path"],
                m["Cryptex1,AppOS"]["Info"]["Path"],
            )
            break
    if not paths:
        raise RuntimeError(f"no {device_class} Erase identity in BuildManifest")
    log(f"{device_class} Erase members: {paths}")

    # Cross-check expected image names from tools/ios27/builds/<build>.conf
    conf = os.path.join(HERE, "..", "builds", f"{want_build}.conf")
    kv = {}
    with open(conf, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line.startswith("export "):
                line = line[7:]
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                kv[k.strip()] = v.split("#", 1)[0].strip()
    for key, path in zip(("OS_DMG", "SYSTEMOS_DMG", "APPOS_DMG"), paths):
        base = path.split("/")[-1]
        # The BuildManifest names the AEA-encrypted images with a .aea suffix
        # while builds/<build>.conf lists the plain .dmg names.
        cmp_base = base[:-4] if base.endswith(".aea") else base
        expected = kv.get(key, "")
        if expected and cmp_base != expected:
            raise RuntimeError(f"BuildManifest {key} {base} != {conf} {expected}")

    jobs = list(zip(paths, ("os.dmg", "systemos.dmg", "appos.dmg")))
    for path, outname in jobs:
        e = entries.get(path)
        if not e:
            raise RuntimeError(f"{path} missing from central directory")
        dst = os.path.join(out, outname)
        arc = os.path.join(out, path.split("/")[-1])
        part = arc + ".part"
        if not os.path.exists(dst):
            log(f"downloading {path} (method={e['method']}, csize={e['csize']}, usize={e['usize']})")
            fetch_member(url, e, part)
            os.replace(part, arc)
            # For stored (.aea, method 0) entries the ZIP CRC32 covers the archive bytes.
            if e["method"] == 0:
                crc = 0
                with open(arc, "rb") as f:
                    while True:
                        b = f.read(16 << 20)
                        if not b:
                            break
                        crc = zlib.crc32(b, crc)
                if (crc & 0xFFFFFFFF) != e["crc"]:
                    raise RuntimeError(f"ZIP CRC32 mismatch for {arc}: {crc & 0xffffffff:08x} != {e['crc']:08x}")
                log(f"ZIP CRC32 verified for {arc}")

            if arc.endswith(".aea"):
                profile, _, values = apple_aea.metadata(arc)
                log(f"decrypting {arc} (profile={profile}) with Apple FCS key service")
                pem = apple_aea.fcs_key_pem(values)
                key = apple_aea.archive_key(values, pem)
                last_pct = [-1]

                def prog(done, size):
                    pct = int(done * 100 / max(size, 1))
                    if pct >= last_pct[0] + 10:
                        last_pct[0] = pct
                        log(f"  decrypt {outname}: {pct}%")

                size, sha = apple_aea.decrypt(arc, dst + ".plain", key, progress=prog, workers=8)
                os.replace(dst + ".plain", dst)
                os.remove(arc)
                log(f"decrypted {outname}: {size} bytes sha256={sha}")
            else:
                if e["method"] == 8:
                    with open(arc, "rb") as f:
                        raw = f.read()
                    d = zlib.decompressobj(-15)
                    data = d.decompress(raw) + d.flush()
                else:
                    with open(arc, "rb") as f:
                        data = f.read()
                if len(data) != e["usize"] or (zlib.crc32(data) & 0xFFFFFFFF) != e["crc"]:
                    raise RuntimeError(f"CRC/size mismatch for {outname}")
                with open(dst + ".tmp", "wb") as f:
                    f.write(data)
                os.replace(dst + ".tmp", dst)
                os.remove(arc)
                log(f"wrote {outname}: {len(data)} bytes (CRC32 verified)")
        else:
            log(f"reusing existing {dst}")

        # No quarantine flag must be attached (build-full-root.sh checks).
        subprocess.run(["xattr", "-c", dst], check=False)
        log(f"{outname}: {os.path.getsize(dst)} bytes, quarantine cleared")

    for f in os.listdir(out):
        if f.endswith(".part"):
            raise RuntimeError(f"leftover partial download {f}")
    with open(os.path.join(out, "SOURCE.txt"), "w", encoding="utf-8") as f:
        f.write(f"made by tools/ios27/ci/fetch_inputs.py from {url.rsplit('/', 1)[-1]}, build {want_build}\n")
        for outname in ("os.dmg", "systemos.dmg", "appos.dmg"):
            p = os.path.join(out, outname)
            h = subprocess.check_output(["shasum", "-a", "256", p]).decode().strip()
            f.write(h + "\n")
    log("inputs ready: SOURCE.txt, os.dmg, systemos.dmg, appos.dmg")


if __name__ == "__main__":
    main()
