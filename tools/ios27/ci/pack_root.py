#!/usr/bin/env python3
# SPDX-License-Identifier: MIT-0
"""Sparse-aware, per-record AES-256-GCM encrypted stream of the built HFSX root image.

Why: the repository is public and compliance rules forbid uploading unencrypted Apple
user space. Records are compressed with zstd (pip zstandard) and encrypted with
AES-256-GCM using a random 32-byte key supplied only via a GitHub Actions secret
(never printed or stored in the workspace). The decryption key stays on the owner's PC.

Stream format (byte stream split into part_XXXXX.bin files at record boundaries):
  magic  b"IOS27RT1" (8 bytes) + u32 header_len + JSON header
         { "block_size": B, "total_blocks": N, "img_size": S }
  then N records, in block order:
    zero block:    <B=0> (1 byte, no payload follows)
    nonzero block: <BBII: kind=1, flags(bit0: zstd-compressed), plain_len, blob_len>
                   blob = nonce(12) || AESGCM(key).encrypt(nonce, body, aad)
                   aad  = struct.pack('<QI', block_index, plain_len)

usage: pack_root.py ROOT_IMG OUT_DIR
env: ROOT_IMG_KEY_HEX  64 hex chars (32-byte key); PART_MB max part size (default 1800)
"""
import hashlib
import json
import os
import struct
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import zstandard

BLOCK = 16 << 20
HEADER_MAGIC = b"IOS27RT1"


def log(m):
    print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)


def part_entry(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while True:
            b = f.read(16 << 20)
            if not b:
                break
            h.update(b)
    return {"name": os.path.basename(p), "size": os.path.getsize(p), "sha256": h.hexdigest()}


def main():
    img = os.path.abspath(sys.argv[1])
    out_dir = os.path.abspath(sys.argv[2])
    os.makedirs(out_dir, exist_ok=True)
    key_hex = os.environ.get("ROOT_IMG_KEY_HEX", "").strip()
    if len(key_hex) != 64:
        raise SystemExit("ROOT_IMG_KEY_HEX must be 64 hex characters")
    key = bytes.fromhex(key_hex)
    aes = AESGCM(key)
    part_max = int(os.environ.get("PART_MB", "1800")) << 20

    img_size = os.path.getsize(img)
    total_blocks = (img_size + BLOCK - 1) // BLOCK
    hdr_json = json.dumps({
        "block_size": BLOCK,
        "total_blocks": total_blocks,
        "img_size": img_size,
    }).encode()
    log(f"packing {img}: {img_size} bytes, {total_blocks} blocks of {BLOCK >> 20} MiB")

    def compress_block(args):
        idx, raw = args
        cctx = zstandard.ZstdCompressor(level=15)
        c = cctx.compress(raw)
        # Only use compression when it actually shrinks the block
        return idx, raw, c if len(c) < len(raw) else None

    raw_sha = hashlib.sha256()
    nonzero_blocks = 0
    total_plain = 0
    total_blob = 0

    parts = []
    part_idx = 0
    cur_f = None
    cur_size = 0

    def open_part():
        nonlocal cur_f, cur_size, part_idx
        path = os.path.join(out_dir, f"part_{part_idx:05d}.bin")
        part_idx += 1
        cur_f = open(path, "wb")
        cur_size = 0
        parts.append(path)

    open_part()
    # Write stream header (never split from first record logic; small)
    header_blob = HEADER_MAGIC + struct.pack("<I", len(hdr_json)) + hdr_json
    cur_f.write(header_blob)
    cur_size += len(header_blob)

    t0 = time.time()
    with open(img, "rb") as f, ThreadPoolExecutor(max_workers=8) as pool:
        for batch_start in range(0, total_blocks, 16):
            batch = []
            for bidx in range(batch_start, min(total_blocks, batch_start + 16)):
                raw = f.read(BLOCK)
                raw_sha.update(raw)
                batch.append((bidx, raw))
            # zero blocks handled inline without thread overhead
            results = []
            futures = [pool.submit(compress_block, item) if any(item[1]) else None for item in batch]
            for item, fut in zip(batch, futures):
                if fut is None:
                    results.append((item[0], item[1], None, True))
                else:
                    idx, raw, comp = fut.result()
                    results.append((idx, raw, comp, False))

            for idx, raw, comp, is_zero in results:
                total_plain += len(raw)
                if is_zero:
                    rec = struct.pack("<B", 0)
                else:
                    nonce = os.urandom(12)
                    body = comp if comp is not None else raw
                    ct = aes.encrypt(nonce, body, struct.pack("<QI", idx, len(raw)))
                    blob = nonce + ct
                    # flags: bit0 = compressed with zstd (else raw); always AES-GCM encrypted
                    flags = 1 if comp is not None else 0
                    rec = struct.pack("<BBII", 1, flags, len(raw), len(blob)) + blob
                    nonzero_blocks += 1
                    total_blob += len(blob)
                if cur_size > 0 and cur_size + len(rec) > part_max:
                    cur_f.close()
                    open_part()
                cur_f.write(rec)
                cur_size += len(rec)

            if batch_start % 640 == 0 or batch_start + 16 >= total_blocks:
                gb = total_plain / (1 << 30)
                dt = time.time() - t0
                log(f"packed {gb:.1f} GiB ({100.0 * min(total_blocks, batch_start + 16) / total_blocks:.1f}%), "
                    f"out {sum(os.path.getsize(p) for p in parts) / (1 << 30):.2f} GiB, {gb / max(dt, 0.1):.1f} GiB/s")

    cur_f.close()
    info = {
        "img_size": img_size,
        "block_size": BLOCK,
        "total_blocks": total_blocks,
        "nonzero_blocks": nonzero_blocks,
        "raw_sha256": raw_sha.hexdigest(),
        "parts": [part_entry(p) for p in parts],
    }
    with open(os.path.join(out_dir, "info.json"), "w", encoding="utf-8") as f:
        json.dump(info, f, indent=2)
    log(f"DONE: {len(parts)} parts, nonzero blocks {nonzero_blocks}/{total_blocks}, raw_sha256={info['raw_sha256']}")


if __name__ == "__main__":
    main()
