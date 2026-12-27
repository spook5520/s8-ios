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
        "  XnuPaintScreen (0x00FFFF00);  // HakiOS: solid yellow/cyan = BDS BeforeConsole\n\n" + nb,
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

    # 1. green screen marker right at entry
    entry = "_Start:\n"
    if entry not in s:
        raise SystemExit("BootShim.S: _Start not found")
    s = s.replace(
        entry,
        entry +
        "  /* HakiOS dreamlte diagnostics: unmask the DECON trigger first (uniLoader dreamlte: 0x12860070 = 0x1281),\n"
        "     or framebuffer writes at 0xCC000000 stay invisible behind S-Boot's splash */\n"
        "  movz  x7, #0x1286, lsl #16\n"
        "  movk  x7, #0x0070\n"
        "  movz  w8, #0x1281\n"
        "  str   w8, [x7]\n"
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
        "  b.ne  _PaintJumpLoop\n"
    )
    return s.replace(needle, needle + block, 1)


def _paint_asm(color, n):
    """Whole-screen solid paint (1440x2960 at 0xCC000000) in raw AArch64 asm; clobbers x7, x8, x9 only."""
    lo = color & 0xFFFF
    hi = (color >> 16) & 0xFFFF
    lines = [
        "  /* HakiOS dreamlte SEC-entry checkpoint %d: solid 0x%06X */" % (n, color),
        "  movz  x7, #0xCC00, lsl #16",
        "  movz  w8, #0x%X" % lo,
    ]
    if hi:
        lines.append("  movk  w8, #0x%X, lsl #16" % hi)
    lines += [
        "  movz  x9, #0x10, lsl #16",
        "  movk  x9, #0x4300",
        "_HkPaint%d:" % n,
        "  stp   x8, x8, [x7], #16",
        "  subs  x9, x9, #1",
        "  b.ne  _HkPaint%d" % n,
    ]
    return "\n".join(lines) + "\n\n"


def entry_s(s):
    """Paint a colour at every step of _ModuleEntryPoint (before the C SecEntry runs)."""
    if "_HkPaint" in s:
        return s

    def must(old, new):
        nonlocal s
        if old not in s:
            raise SystemExit("ModuleEntryPoint.S: pattern not found: %r" % old)
        s = s.replace(old, new, 1)

    # 1. blue: the FD entry at 0xC9000000 was fetched and _ModuleEntryPoint runs
    must("ASM_FUNC (_ModuleEntryPoint)\n",
         "ASM_FUNC (_ModuleEntryPoint)\n" + _paint_asm(0x0000FF, 1))
    # 2. cyan: PlatformAssemblyInitialize returned
    must("  bl    ASM_PFX (PlatformAssemblyInitialize)\n\n",
         "  bl    ASM_PFX (PlatformAssemblyInitialize)\n\n" + _paint_asm(0x00FFFF, 2))
    # 3. magenta: the SPAN write to SCTLR_EL1 went through (no EL2 trap)
    must("2:nop\n\n  // Enable Floating Point\n",
         "2:nop\n\n" + _paint_asm(0xFF00FF, 3) + "  // Enable Floating Point\n")
    # 4. yellow: ArmEnableVFP returned (CPACR_EL1 write went through)
    must("  bl    ASM_PFX (ArmEnableVFP)\n\n",
         "  bl    ASM_PFX (ArmEnableVFP)\n\n" + _paint_asm(0xFFFF00, 4))
    # 5. orange: MainEntryPoint reached (SetupExceptionLevel1/2 returned)
    must("ASM_PFX (MainEntryPoint):\n",
         "ASM_PFX (MainEntryPoint):\n" + _paint_asm(0xFF8000, 5))
    # 6. light periwinkle (0x8080FF): stack cleared, about to call SecEntry (distinct from the shim's white)
    must("  // Set Jump Location\n",
         _paint_asm(0x8080FF, 6) + "  // Set Jump Location\n")
    return s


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
        "STATIC\nVOID\nSecMain (VOID)\n{\n  EFI_STATUS Status;\n\n"
        "  PaintScreen (0x00008000);  // HakiOS: solid dark green = UEFI SEC entered\n\n"
        "  // Do Platform Specific Initialization\n  PlatformInitialize ();\n\n"
        "  PaintScreen (0x00808080);  // HakiOS: solid gray = PlatformInitialize done\n"
    )
    s = s.replace(a, b, 1)

    # InitializeMemory done (dark gray)
    a2 = ("  // Initialize Memory\n  Status = InitializeMemory ();\n"
          "  if (EFI_ERROR (Status)) {\n    return;\n  }\n")
    if a2 not in s:
        raise SystemExit("Sec.c: InitializeMemory block not found")
    s = s.replace(
        a2,
        a2 + "\n  PaintScreen (0x00404040);  // HakiOS: solid dark gray = InitializeMemory done\n",
        1,
    )

    # DecompressFirstFv done (magenta)
    a3 = ('  // Decompress all FVs\n  Status = DecompressFirstFv ();\n  if (EFI_ERROR (Status)) {\n'
          '    DEBUG ((EFI_D_ERROR, "Failed to Decompress FV! Status = %r\\n", Status));\n    return;\n  }\n')
    if a3 not in s:
        raise SystemExit("Sec.c: DecompressFirstFv block not found")
    s = s.replace(
        a3,
        a3 + "\n  PaintScreen (0x00FF00FF);  // HakiOS: solid magenta = FVs decompressed, loading DXE core\n",
        1,
    )

    # LoadDxeCoreFromFv failed (red/blue)
    a4 = '    DEBUG ((EFI_D_ERROR, "Failed to Load DXE Core! Status = %r\\n", Status));\n'
    if a4 not in s:
        raise SystemExit("Sec.c: LoadDxeCoreFromFv error line not found")
    s = s.replace(
        a4,
        a4 + "    PaintScreen (0x00FF0000);  // HakiOS: solid red/blue = LoadDxeCoreFromFv failed\n",
        1,
    )

    # SecEntry reached (violet), before the cache maintenance runs
    a5 = "VOID\nSecEntry (VOID)\n{\n  // Disable Data Cache\n  ArmDisableDataCache ();\n"
    if a5 not in s:
        raise SystemExit("Sec.c: SecEntry head not found")
    s = s.replace(
        a5,
        "VOID\nSecEntry (VOID)\n{\n"
        "  PaintScreen (0x008000FF);  // HakiOS: solid violet = SecEntry reached (before cache maintenance)\n\n"
        "  // Disable Data Cache\n  ArmDisableDataCache ();\n",
        1,
    )
    return s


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
    edit(os.path.join(root, "Silicon/Silicium/SiliciumPkg/Sec/AArch64/ModuleEntryPoint.S"), entry_s)
    edit(os.path.join(root, "Silicon/Silicium/SiliciumPkg/SiliciumPkg.dsc.inc"), dsc_inc)
    # sanity: the pieces are in place
    checks = [
        (os.path.join(bm, "BootManager.c"), ("XnuLoader.h", "XnuLoaderMain ();", "XnuPaintScreen (0x00FFFF00)",
                                             "XnuPaintScreen (0x00FF0000)", "XnuPaintScreen (0x00FF8000)")),
        (os.path.join(root, "Silicon/Silicium/SiliciumPkg/Sec/Sec.c"),
         ("PaintScreen (0x00008000)", "PaintScreen (0x00808080)", "PaintScreen (0x00404040)",
          "PaintScreen (0x00FF00FF)", "PaintScreen (0x008000FF)")),
        (os.path.join(root, "Silicon/Silicium/SiliciumPkg/Sec/AArch64/ModuleEntryPoint.S"),
         ("_HkPaint1:", "_HkPaint2:", "_HkPaint3:", "_HkPaint4:", "_HkPaint5:", "_HkPaint6:")),
        (os.path.join(root, "BootShim/BootShim.S"), ("_PaintStartLoop", "_PaintJumpLoop", "_PayloadLoop")),
    ]
    for path, needles in checks:
        text = open(path, "rb").read().decode("utf-8", "replace")
        for needle in needles:
            if needle not in text:
                raise SystemExit("apply-hakios-uefi: verification failed, %r missing in %s" % (needle, path))
    print("apply-hakios-uefi: OK")


if __name__ == "__main__":
    main()
