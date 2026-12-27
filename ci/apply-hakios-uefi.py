#!/usr/bin/env python3
# SPDX-License-Identifier: MIT-0
"""Apply HakiOS/Scion's XNU-loader hook to a Mu-Silicium tree (dreamlte).

Usage: python3 ci/apply-hakios-uefi.py <path-to-Mu-Silicium>

What it changes (same idea as oosexgang/hakios-uefi @1c652289, re-done on Mu-Silicium
0842714 whose BootManager.c / BootManagerLib.inf / Sec.c differ from the older base):
  Silicon/Silicium/SiliciumPkg/Library/BootManagerLib/XnuLoader.c/.h   added
  .../BootManagerLib/BootManager.c        include XnuLoader.h; XnuLoaderMain () first in
                                          PlatformBootManagerUnableToBoot (); solid colour
                                          screen markers at BeforeConsole/AfterConsole/UnableToBoot
  .../BootManagerLib/BootManagerLib.inf   XnuLoader.c source, BaseLib/BaseMemoryLib,
                                          BlockIo + PartitionInfo protocols
  BootShim/BootShim.S                     solid colour markers; copy an "XNUP" payload
                                          after the FD to PAYLOAD_BASE
  .../Sec/Sec.c                           HakiOS banner line; solid colour markers (SEC
                                          entry, PlatformInitialize, InitializeMemory,
                                          DecompressFirstFv, DXE load failure)
  .../SiliciumPkg.dsc.inc                 PcdFirmwareVendor = HakiOS

dreamlte screen-marker palette (whole 1440x2960 framebuffer at 0xCC000000 painted solid):
  green      BootShim entered
  white      BootShim: FD + payload copied, jumping to the UEFI FD
  dark green SEC entry (SecMain)
  gray       PlatformInitialize done
  dark gray  InitializeMemory done
  magenta    DecompressFirstFv done, loading DXE core
  purple     (reserved, XnuLoader.c: purple)
  yellow/cyan (BDS)      yellow/cyan = PlatformBootManagerBeforeConsole
  red/blue   (BDS)       AfterConsole (boot logo) done
  orange/sky UnableToBoot, entering XnuLoaderMain
  pink       XnuLoaderMain entered
  light green XnuLoaderMain: StartPayloadLoader returned (loader.efi not started)
  red/blue   (XnuLoader.c) bad payload header; yellow/cyan = loader.efi entry missing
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

    # PlatformBootManagerBeforeConsole: first thing after the opening brace
    nb = "  // Signal End Of DXE\n"
    if nb not in s:
        raise SystemExit("BootManager.c: BeforeConsole head not found")
    s = s.replace(
        nb,
        "  XnuPaintScreen (0x00FFFF00);  // HakiOS: solid yellow/cyan = BDS BeforeConsole\n"
        "  XnuDiagTag (8, \"BDS_PRE \");\n\n" + nb,
        1,
    )

    # PlatformBootManagerAfterConsole: last thing before the closing brace
    na = "  // Execute Secondary After Console\n  DeviceBootManagerAfterConsole ();\n}"
    if na not in s:
        raise SystemExit("BootManager.c: AfterConsole tail not found")
    s = s.replace(
        na,
        "  // Execute Secondary After Console\n"
        "  DeviceBootManagerAfterConsole ();\n\n"
        "  XnuPaintScreen (0x00FF0000);  // HakiOS: solid red/blue = AfterConsole (boot logo) done\n"
        "  XnuDiagTag (9, \"BDS_POST\");\n"
        "}",
        1,
    )

    # PlatformBootManagerUnableToBoot: hand over to the XNU loader before the stock path
    needle = "  // Execute Secondary Unable To Boot\n"
    if needle not in s:
        raise SystemExit("BootManager.c: UnableToBoot body not found")
    if s.count(needle) != 1:
        raise SystemExit("BootManager.c: UnableToBoot body is ambiguous (%d)" % s.count(needle))
    s = s.replace(
        needle,
        "  // Nothing else to boot: hand over to the XNU loader (does not return)\n"
        "  XnuPaintScreen (0x00FF8000);  // HakiOS: solid orange/sky = UnableToBoot, entering the XNU loader\n"
        "  XnuDiagTag (10, \"BDS_FAIL\");\n"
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

    # 0. persistent progress tags: 8 ASCII chars written to slot 0 ("SHIM_IN ") and slot 1
    # ("SHIM_OUT") of both pstore pmsg zones at 0x92000100 / 0x92004100 (see XnuLoader.c XnuDiagTag),
    # readable from TWRP as /sys/fs/pstore/pmsg-ramoops-0.
    tag_in = (
        "  /* HakiOS diag tag 0: \"SHIM_IN \" -> pstore pmsg zones 0x92000100 / 0x92004100 */\n"
        "  movz  x11, #0x9200, lsl #16\n"
        "  movk  x11, #0x0100\n"
        "  movz  x10, #0x4853\n"
        "  movk  x10, #0x4D49, lsl #16\n"
        "  movk  x10, #0x495F, lsl #32\n"
        "  movk  x10, #0x204E, lsl #48\n"
        "  str   x10, [x11]\n"
        "  str   x10, [x11, #0x4000]\n"
    )
    tag_out = (
        "  /* HakiOS diag tag 1: \"SHIM_OUT\" -> pstore pmsg zones */\n"
        "  movz  x11, #0x9200, lsl #16\n"
        "  movk  x11, #0x0100\n"
        "  movz  x10, #0x4853\n"
        "  movk  x10, #0x4D49, lsl #16\n"
        "  movk  x10, #0x4F5F, lsl #32\n"
        "  movk  x10, #0x5455, lsl #48\n"
        "  str   x10, [x11]\n"
        "  str   x10, [x11, #0x4000]\n"
    )

    # 1. green screen marker right at entry (and diag tag)
    entry = "_Start:\n"
    if entry not in s:
        raise SystemExit("BootShim.S: _Start not found")
    s = s.replace(
        entry,
        entry +
        tag_in +
        "  /* HakiOS dreamlte diagnostics: whole screen solid green = the boot shim is running */\n"
        "  movz  x7, #0xCC00, lsl #16\n"
        "  movz  w8, #0xFF00\n"
        "  movz  x9, #0x10, lsl #16\n"
        "  movk  x9, #0x4300\n"
        "_PaintStartLoop:\n"
        "  stp   x8, x8, [x7], #16\n"
        "  subs  x9, x9, #1\n"
        "  b.ne  _PaintStartLoop\n",
        1,
    )

    # 2. payload copy + white marker before jumping into the FD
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
        "  /* HakiOS dreamlte diagnostics: whole screen solid white = FD + payload copied, jumping to the UEFI FD */\n"
        "  movz  x7, #0xCC00, lsl #16\n"
        "  movz  w8, #0xFFFF\n"
        "  movk  w8, #0x00FF, lsl #16\n"
        "  movz  x9, #0x10, lsl #16\n"
        "  movk  x9, #0x4300\n"
        "_PaintJumpLoop:\n"
        "  stp   x8, x8, [x7], #16\n"
        "  subs  x9, x9, #1\n"
        "  b.ne  _PaintJumpLoop\n" +
        tag_out
    )
    return s.replace(needle, needle + block, 1)


def sec_c(s):
    s = s.replace("Project Silicium for %a %a\\n", "HakiOS UEFI (Mu-Silicium) for %a %a\\n")
    if "PaintScreen" in s:
        return s

    # helper + SEC entry marker (dark green) + PlatformInitialize done (gray)
    a = ("STATIC\nVOID\nSecMain (VOID)\n{\n  EFI_STATUS Status;\n\n"
         "  // Do Platform Specific Initialization\n  PlatformInitialize ();\n")
    if a not in s:
        raise SystemExit("Sec.c: SecMain head not found")
    b = (
        "STATIC\nVOID\nPaintScreen (\n  IN UINT32 Color\n  )\n{\n"
        "  volatile UINT32 *Fb = (volatile UINT32 *)(UINTN)0xCC000000ULL;\n"
        "  UINTN           i;\n\n"
        "  for (i = 0; i < 0x01043000ULL / 4; i++) {\n"
        "    Fb[i] = Color;\n"
        "  }\n"
        "}\n\n"
        "STATIC\nVOID\nSecTag (\n  IN UINTN  Slot,\n  IN UINT64 Value\n  )\n{\n"
        "  volatile UINT64 *P0 = (volatile UINT64 *)(UINTN)(0x92000100ULL + Slot * 16);\n"
        "  volatile UINT64 *P1 = (volatile UINT64 *)(UINTN)(0x92004100ULL + Slot * 16);\n"
        "  UINTN           A;\n\n"
        "  P0[0] = Value;\n  P0[1] = 0;\n  P1[0] = Value;\n  P1[1] = 0;\n"
        "  for (A = ((UINTN)P0) & ~0x3FULL; A < ((UINTN)P0) + 16; A += 64) {\n"
        "    __asm__ volatile (\"dc cvac, %0\" : : \"r\" (A) : \"memory\");\n  }\n"
        "  for (A = ((UINTN)P1) & ~0x3FULL; A < ((UINTN)P1) + 16; A += 64) {\n"
        "    __asm__ volatile (\"dc cvac, %0\" : : \"r\" (A) : \"memory\");\n  }\n"
        "  __asm__ volatile (\"dsb sy\" : : : \"memory\");\n"
        "}\n\n"
        "STATIC\nVOID\nSecMain (VOID)\n{\n  EFI_STATUS Status;\n\n"
        "  PaintScreen (0x00008000);  // HakiOS: solid dark green = UEFI SEC entered\n"
        "  SecTag (2, 0x20204E495F434553ULL);  // HakiOS diag tag 2: \"SEC_IN  \"\n\n"
        "  // Do Platform Specific Initialization\n  PlatformInitialize ();\n\n"
        "  PaintScreen (0x00808080);  // HakiOS: solid gray = PlatformInitialize done\n"
        "  SecTag (3, 0x202049505F434553ULL);  // HakiOS diag tag 3: \"SEC_PI  \"\n"
    )
    s = s.replace(a, b, 1)

    # InitializeMemory done (dark gray)
    a2 = ("  // Initialize Memory\n  Status = InitializeMemory ();\n"
          "  if (EFI_ERROR (Status)) {\n    return;\n  }\n")
    if a2 not in s:
        raise SystemExit("Sec.c: InitializeMemory block not found")
    s = s.replace(
        a2,
        a2 + "\n  PaintScreen (0x00404040);  // HakiOS: solid dark gray = InitializeMemory done\n"
        "  SecTag (4, 0x204D454D5F434553ULL);  // HakiOS diag tag 4: \"SEC_MEM \"\n",
        1,
    )

    # DecompressFirstFv done (magenta)
    a3 = ('  // Decompress all FVs\n  Status = DecompressFirstFv ();\n  if (EFI_ERROR (Status)) {\n'
          '    DEBUG ((EFI_D_ERROR, "Failed to Decompress FV! Status = %r\\n", Status));\n    return;\n  }\n')
    if a3 not in s:
        raise SystemExit("Sec.c: DecompressFirstFv block not found")
    s = s.replace(
        a3,
        a3 + "\n  PaintScreen (0x00FF00FF);  // HakiOS: solid magenta = FVs decompressed, loading DXE core\n"
        "  SecTag (5, 0x202056465F434553ULL);  // HakiOS diag tag 5: \"SEC_FV  \"\n",
        1,
    )

    # LoadDxeCoreFromFv failed (red/blue)
    a4 = '    DEBUG ((EFI_D_ERROR, "Failed to Load DXE Core! Status = %r\\n", Status));\n'
    if a4 not in s:
        raise SystemExit("Sec.c: LoadDxeCoreFromFv error line not found")
    s = s.replace(
        a4,
        a4 + "    PaintScreen (0x00FF0000);  // HakiOS: solid red/blue = LoadDxeCoreFromFv failed\n"
        "    SecTag (6, 0x4C4941465F434553ULL);  // HakiOS diag tag 6: \"SEC_FAIL\"\n",
        1,
    )
    return s


def memorymap_c(s):
    """dreamlte: map the regions HakiOS needs but stock Mu-Silicium does not map.

    The UEFI page tables are built from exactly this list (MemoryInitPei.c MemoryPeim ->
    ArmConfigureMmu), so anything outside it faults as soon as DXE or the XNU loader touches
    it.  Two reserved (mapped, never allocated) regions are added:
      HakiOS Payload  0xF0000000 + 64 MiB - where the boot shim copies the XNUP payload and
                      both XnuLoader.c and xnuloader/loader.c read it (Reserved: DXE's
                      allocator leaves it alone and loader.c's choose_window/extra_ram skip it)
      HakiOS pmsg     0x92000000 + 32 KiB - the pstore ramoops zones used as the progress-tag
                      channel (XnuDiagTag -> /sys/fs/pstore/pmsg-ramoops-0 in TWRP)
    """
    if "HakiOS Payload" in s:
        return s
    needle = '  {"Decon",              0x12860000, 0x00010000, AddDev, MMAP_IO, UNCACHEABLE, MmIO,   NS_DEVICE}\n'
    if needle not in s:
        raise SystemExit("dreamlte MemoryMapLib.c: Decon line not found")
    add = (
        needle.rstrip("\n") + ",\n"
        '  {"HakiOS Payload",     0xF0000000, 0x04000000, AddMem, SYS_MEM, SYS_MEM_CAP, Reserv, WRITE_BACK},\n'
        '  {"HakiOS pmsg",        0x92000000, 0x00008000, AddMem, SYS_MEM, SYS_MEM_CAP, Reserv, WRITE_BACK}\n'
    )
    return s.replace(needle, add, 1)


def memoryinit_c(s):
    """Tag 7 ("MMU_ON  ") right after ArmConfigureMmu succeeds (the page tables are live)."""
    if "MMU_ON" in s:
        return s
    needle = (
        "  // Configure MMU\n"
        "  Status = ArmConfigureMmu (MemoryTable, &TranslationTableBase, &TranslationTableSize);\n"
        "  if (EFI_ERROR (Status)) {\n"
        "    DEBUG ((EFI_D_ERROR, \"Failed to Configure MMU! Status = %r\\n\", Status));\n"
        "    return Status;\n"
        "  }\n"
    )
    if needle not in s:
        raise SystemExit("MemoryInitPei.c: ArmConfigureMmu block not found")
    tag = (
        "\n  // HakiOS diag tag 7: \"MMU_ON  \" -> pstore pmsg zones\n"
        "  {\n"
        "    volatile UINT64 *P0 = (volatile UINT64 *)(UINTN)0x92000170ULL;\n"
        "    volatile UINT64 *P1 = (volatile UINT64 *)(UINTN)0x92004170ULL;\n"
        "    UINTN           A;\n\n"
        "    P0[0] = 0x20204E4F5F554D4DULL;\n    P0[1] = 0;\n"
        "    P1[0] = 0x20204E4F5F554D4DULL;\n    P1[1] = 0;\n"
        "    for (A = ((UINTN)P0) & ~0x3FULL; A < ((UINTN)P0) + 16; A += 64) {\n"
        "      __asm__ volatile (\"dc cvac, %0\" : : \"r\" (A) : \"memory\");\n    }\n"
        "    for (A = ((UINTN)P1) & ~0x3FULL; A < ((UINTN)P1) + 16; A += 64) {\n"
        "      __asm__ volatile (\"dc cvac, %0\" : : \"r\" (A) : \"memory\");\n    }\n"
        "    __asm__ volatile (\"dsb sy\" : : : \"memory\");\n"
        "  }\n"
    )
    return s.replace(needle, needle + tag, 1)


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
    # dreamlte: UEFI page tables must cover the payload (0xF0000000) and the pstore tag zones (0x92000000)
    edit(os.path.join(root, "Platforms/Samsung/dreamltePkg/Library/MemoryMapLib/MemoryMapLib.c"), memorymap_c)
    edit(os.path.join(root, "Silicon/Silicium/SiliciumPkg/Library/MemoryInitPeiLib/MemoryInitPei.c"), memoryinit_c)
    # sanity: the pieces are in place
    checks = [
        (os.path.join(bm, "BootManager.c"), ("XnuLoader.h", "XnuLoaderMain ();", "XnuPaintScreen (0x00FFFF00)",
                                             "XnuPaintScreen (0x00FF0000)", "XnuPaintScreen (0x00FF8000)",
                                             "XnuDiagTag (8,", "XnuDiagTag (9,", "XnuDiagTag (10,")),
        (os.path.join(bm, "XnuLoader.c"), ("XnuDiagTag (11,", "XnuDiagTag (12,", "XnuDiagTag (13,",
                                           "XnuDiagTag (14,", "XnuDiagTag (15,")),
        (os.path.join(root, "Silicon/Silicium/SiliciumPkg/Sec/Sec.c"),
         ("SecTag (2,", "SecTag (3,", "SecTag (4,", "SecTag (5,", "SecTag (6,",
          "PaintScreen (0x00008000)", "PaintScreen (0x00808080)", "PaintScreen (0x00404040)",
          "PaintScreen (0x00FF00FF)")),
        (os.path.join(root, "BootShim/BootShim.S"), ("_PaintStartLoop", "_PaintJumpLoop", "_PayloadLoop",
                                                     "movk  x10, #0x204E", "movk  x10, #0x5455")),
        (os.path.join(root, "Platforms/Samsung/dreamltePkg/Library/MemoryMapLib/MemoryMapLib.c"),
         ('"HakiOS Payload",     0xF0000000, 0x04000000', '"HakiOS pmsg",        0x92000000, 0x00008000')),
        (os.path.join(root, "Silicon/Silicium/SiliciumPkg/Library/MemoryInitPeiLib/MemoryInitPei.c"),
         ("0x20204E4F5F554D4DULL",)),
    ]
    for path, needles in checks:
        text = open(path, "rb").read().decode("utf-8", "replace")
        for needle in needles:
            if needle not in text:
                raise SystemExit("apply-hakios-uefi: verification failed, %r missing in %s" % (needle, path))
    print("apply-hakios-uefi: OK")


if __name__ == "__main__":
    main()
