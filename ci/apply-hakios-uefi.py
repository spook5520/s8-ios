#!/usr/bin/env python3
# SPDX-License-Identifier: MIT-0
"""Apply HakiOS/Scion's XNU-loader hook to a Mu-Silicium tree (dreamlte).

Usage: python3 ci/apply-hakios-uefi.py <path-to-Mu-Silicium>

What it changes (same idea as oosexgang/hakios-uefi @1c652289, re-done on Mu-Silicium
0842714 whose BootManager.c / BootManagerLib.inf / Sec.c differ from the older base):
  Silicon/Silicium/SiliciumPkg/Library/BootManagerLib/XnuLoader.c/.h   added
  .../BootManagerLib/BootManager.c        include XnuLoader.h; XnuLoaderMain () first in
                                          PlatformBootManagerUnableToBoot ()
  .../BootManagerLib/BootManagerLib.inf   XnuLoader.c source, BaseLib/BaseMemoryLib,
                                          BlockIo + PartitionInfo protocols
  BootShim/BootShim.S                     copy an "XNUP" payload after the FD to PAYLOAD_BASE
  .../Sec/Sec.c                           HakiOS banner line
  .../SiliciumPkg.dsc.inc                 PcdFirmwareVendor = HakiOS
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def edit(path, fn):
    raw = open(path, "rb").read()
    eol = b"\r\n" if b"\r\n" in raw else b"\n"
    s = raw.decode("utf-8").replace("\r\n", "\n")
    s2 = fn(s)
    if s2 == s:
        raise SystemExit("apply-hakios-uefi: %s: no change made (pattern not found)" % path)
    open(path, "wb").write(s2.replace("\n", eol.decode()).encode("utf-8"))
    print("apply-hakios-uefi: patched %s" % path)


def bootmanager_c(s):
    if "XnuLoader.h" not in s:
        s = s.replace('#include "BootManager.h"', '#include "BootManager.h"\n#include "XnuLoader.h"', 1)
    if "XnuLoaderMain ()" not in s:
        needle = "  // Execute Secondary Unable To Boot\n"
        if needle not in s:
            raise SystemExit("BootManager.c: UnableToBoot body not found")
        if s.count(needle) != 1:
            raise SystemExit("BootManager.c: UnableToBoot body is ambiguous (%d)" % s.count(needle))
        s = s.replace(
            needle,
            "  // Nothing else to boot: hand over to the XNU loader (does not return)\n"
            "  XnuLoaderMain ();\n\n" + needle,
            1,
        )
    return s


def bootmanager_inf(s):
    if "XnuLoader.c" not in s:
        s = s.replace("[Sources]\n  BootManager.c\n", "[Sources]\n  BootManager.c\n  XnuLoader.c\n", 1)
    for lib in ("BaseLib", "BaseMemoryLib"):
        if lib not in s:
            s = s.replace("  PrintLib\n", "  PrintLib\n  %s\n" % lib, 1)
    for guid in ("gEfiBlockIoProtocolGuid", "gEfiPartitionInfoProtocolGuid"):
        if guid not in s:
            s = s.replace(
                "  gEfiSimpleTextInputExProtocolGuid\n",
                "  gEfiSimpleTextInputExProtocolGuid\n  %s\n" % guid,
                1,
            )
    return s


def bootshim_s(s):
    if "PAYLOAD_BASE" in s:
        return s
    needle = "  b.ne  _CopyLoop\n"
    if needle not in s:
        raise SystemExit("BootShim.S: _CopyLoop not found")
    block = (
        "\n#ifdef PAYLOAD_BASE\n"
        "  /* x4 now points just past the FD: an optional \"XNUP\" payload may follow */\n"
        "  ldr   w2, [x4]\n"
        "  movz  w3, #0x4E58\n"
        "  movk  w3, #0x5055, lsl #16\n"
        "  cmp   w2, w3\n"
        "  b.ne  _NoPayload\n"
        "  ldr   w6, [x4, #4]    /* Payload Size */\n"
        "  add   x6, x6, #23     /* Header + Round Up to 16 */\n"
        "  and   x6, x6, #~15\n"
        "  movz  x5, #(PAYLOAD_BASE >> 16), lsl #16\n"
        "\n"
        "_PayloadLoop:\n"
        "  ldp   x2, x3, [x4], #16\n"
        "  stp   x2, x3, [x5], #16\n"
        "  subs  x6, x6, #16\n"
        "  b.ne  _PayloadLoop\n"
        "\n"
        "_NoPayload:\n"
        "#endif\n"
    )
    return s.replace(needle, needle + block, 1)


def sec_c(s):
    return s.replace("Project Silicium for %a %a\\n", "HakiOS UEFI (Mu-Silicium) for %a %a\\n")


def dsc_inc(s):
    return s.replace('PcdFirmwareVendor|L"Project Silicium"', 'PcdFirmwareVendor|L"HakiOS"')


def main():
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    root = os.path.abspath(sys.argv[1])
    bm = os.path.join(root, "Silicon/Silicium/SiliciumPkg/Library/BootManagerLib")
    if not os.path.isdir(bm):
        raise SystemExit("apply-hakios-uefi: %s is not a Mu-Silicium tree" % root)
    for f in ("XnuLoader.c", "XnuLoader.h"):
        src = os.path.join(HERE, "hakios-uefi", f)
        dst = os.path.join(bm, f)
        open(dst, "wb").write(open(src, "rb").read())
        print("apply-hakios-uefi: added %s" % dst)
    edit(os.path.join(bm, "BootManager.c"), bootmanager_c)
    edit(os.path.join(bm, "BootManagerLib.inf"), bootmanager_inf)
    edit(os.path.join(root, "BootShim/BootShim.S"), bootshim_s)
    edit(os.path.join(root, "Silicon/Silicium/SiliciumPkg/Sec/Sec.c"), sec_c)
    edit(os.path.join(root, "Silicon/Silicium/SiliciumPkg/SiliciumPkg.dsc.inc"), dsc_inc)
    # sanity: the pieces are in place
    s = open(os.path.join(bm, "BootManager.c"), "rb").read().decode("utf-8", "replace")
    for needle in ("XnuLoader.h", "XnuLoaderMain ();"):
        if needle not in s:
            raise SystemExit("apply-hakios-uefi: verification failed, %r missing" % needle)
    print("apply-hakios-uefi: OK")


if __name__ == "__main__":
    main()
