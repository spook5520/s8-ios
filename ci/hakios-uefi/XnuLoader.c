/**
  XNU loader for redwood, stage 0: diagnostics only.

  Runs when BDS finds nothing to boot. Collects what the real loader will need
  (exception level, CPU feature registers, framebuffer, memory map, payload),
  writes it as text to a raw partition (on dreamlte: CACHE, the S8 has no
  "logdump") so it can be read back from Android/TWRP over adb, and cold-resets.
  The screen is painted solid colours along the way as a coarse progress marker
  that survives even when no log partition is reachable.

  SPDX-License-Identifier: BSD-2-Clause-Patent
**/

#include <Uefi.h>

#include <Library/BaseLib.h>
#include <Library/BaseMemoryLib.h>
#include <Library/MemoryAllocationLib.h>
#include <Library/PrintLib.h>
#include <Library/UefiBootServicesTableLib.h>
#include <Library/UefiRuntimeServicesTableLib.h>

#include <Protocol/BlockIo.h>
#include <Protocol/GraphicsOutput.h>
#include <Protocol/PartitionInfo.h>

#include "XnuLoader.h"

#define LOG_SIZE  SIZE_256KB

//
// Screen markers.  dreamlte: the bootloader framebuffer at 0xCC000000
// ("Display Reserved" in the UEFI memory map, 1440 x 2960 x 4 bytes).
// BootShim.S and Sec.c paint the earlier stages with the same palette
// (see ci/apply-hakios-uefi.py).
//
#define XNU_FB_BASE          0xCC000000ULL
#define XNU_FB_SIZE          0x01043000ULL

#define XNU_COLOR_WHITE      0x00FFFFFFU
#define XNU_COLOR_GREEN      0x0000FF00U
#define XNU_COLOR_DARKGREEN  0x00008000U
#define XNU_COLOR_LIGHTGREEN 0x0080FF80U
#define XNU_COLOR_GRAY       0x00808080U
#define XNU_COLOR_DARKGRAY   0x00404040U
#define XNU_COLOR_MAGENTA    0x00FF00FFU
#define XNU_COLOR_PURPLE     0x00800080U
#define XNU_COLOR_PINK       0x00FF80FFU
#define XNU_COLOR_YELLOWCYAN 0x00FFFF00U
#define XNU_COLOR_REDBLUE    0x00FF0000U
#define XNU_COLOR_ORANGESKY  0x00FF8000U

/**
  Fill the display with one solid colour.

  @param[in] Color  Pixel value as 0x00RRGGBB (red and blue swap if the panel
                    format is the other way around; the palette is chosen so
                    the markers stay distinguishable either way).
**/
VOID
XnuPaintScreen (
  IN UINT32 Color
  )
{
  volatile UINT32 *Fb;
  UINTN            Count;
  UINTN            i;

  if (Color == 0) {
    return;
  }

  Fb    = (volatile UINT32 *)(UINTN)XNU_FB_BASE;
  Count = XNU_FB_SIZE / sizeof (UINT32);
  for (i = 0; i < Count; i += 2) {
    Fb[i]     = Color;
    Fb[i + 1] = Color;
  }
}

//
// Persistent progress tag in the pstore pmsg zones (see XnuLoader.h).  Both 16 KiB zones of
// the ramoops area at 0x92000000 are written at offset 0x100 + Slot * 16, leaving the 12-byte
// persistent_ram_buffer header of each zone untouched; the cache lines are cleaned so the
// bytes are in DRAM before any reset and TWRP's pstore shows them in pmsg-ramoops-0.
//
#define XNU_DIAG_ZONE0  0x92000100ULL
#define XNU_DIAG_ZONE1  0x92004100ULL

VOID
XnuDiagTag (
  IN UINTN       Slot,
  IN CONST CHAR8 *Tag
  )
{
  UINT64           Value = 0;
  UINTN            i;
  UINTN            Zone;
  UINTN            Address;

  for (i = 0; i < 8; i++) {
    Value |= ((UINT64)(UINT8)Tag[i]) << (8 * i);
  }

  for (Zone = 0; Zone < 2; Zone++) {
    volatile UINT64 *P = (volatile UINT64 *)(UINTN)((Zone == 0 ? XNU_DIAG_ZONE0 : XNU_DIAG_ZONE1) + Slot * 16);

    P[0] = Value;
    P[1] = 0;
    for (Address = ((UINTN)P) & ~(UINTN)0x3F; Address < ((UINTN)P) + 16; Address += 64) {
      __asm__ volatile ("dc cvac, %0" : : "r" (Address) : "memory");
    }
  }
  __asm__ volatile ("dsb sy" : : : "memory");
}

STATIC CHAR8  *mLog;
STATIC UINTN   mLogLen;

STATIC
VOID
EFIAPI
Log (
  IN CONST CHAR8 *Format,
  ...
  )
{
  VA_LIST Marker;

  if (mLog == NULL || mLogLen >= LOG_SIZE - 512) {
    return;
  }

  VA_START (Marker, Format);
  mLogLen += AsciiVSPrint (mLog + mLogLen, LOG_SIZE - mLogLen, Format, Marker);
  VA_END (Marker);
}

#define READ_SYSREG(Name) ({ UINT64 _Value; __asm__ volatile ("mrs %0, " #Name : "=r" (_Value)); _Value; })

STATIC
EFI_BLOCK_IO_PROTOCOL *
FindPartition (
  IN CONST CHAR16 *Name
  )
{
  EFI_STATUS  Status;
  EFI_HANDLE *Handles;
  UINTN       Count;

  Status = gBS->LocateHandleBuffer (ByProtocol, &gEfiPartitionInfoProtocolGuid, NULL, &Count, &Handles);
  if (EFI_ERROR (Status)) {
    return NULL;
  }

  for (UINTN i = 0; i < Count; i++) {
    EFI_PARTITION_INFO_PROTOCOL *Info;
    EFI_BLOCK_IO_PROTOCOL       *BlockIo;

    Status = gBS->HandleProtocol (Handles[i], &gEfiPartitionInfoProtocolGuid, (VOID **)&Info);
    if (EFI_ERROR (Status) || Info->Type != PARTITION_TYPE_GPT) {
      continue;
    }

    if (StrnCmp (Info->Info.Gpt.PartitionName, Name, 36) != 0) {
      continue;
    }

    Status = gBS->HandleProtocol (Handles[i], &gEfiBlockIoProtocolGuid, (VOID **)&BlockIo);
    if (!EFI_ERROR (Status)) {
      return BlockIo;
    }
  }

  return NULL;
}

STATIC
EFI_BLOCK_IO_PROTOCOL *
FindLogPartition (VOID)
{
  STATIC CONST CHAR16 *Candidates[] = { L"CACHE", L"cache", L"CP_DEBUG", L"cp_debug" };
  EFI_BLOCK_IO_PROTOCOL *BlockIo;
  UINTN                  i;

  for (i = 0; i < ARRAY_SIZE (Candidates); i++) {
    BlockIo = FindPartition (Candidates[i]);
    if (BlockIo != NULL) {
      return BlockIo;
    }
  }

  return NULL;
}

STATIC
VOID
LogPartitions (VOID)
{
  EFI_STATUS                   Status;
  EFI_HANDLE                  *Handles;
  UINTN                        Count;
  EFI_PARTITION_INFO_PROTOCOL *Info;
  CHAR8                        Name[37];
  UINTN                        i;
  UINTN                        k;

  Log ("[partitions]\n");

  Status = gBS->LocateHandleBuffer (ByProtocol, &gEfiPartitionInfoProtocolGuid, NULL, &Count, &Handles);
  if (EFI_ERROR (Status)) {
    Log ("locate=%r\n", Status);
    return;
  }

  for (i = 0; i < Count && i < 100; i++) {
    if (EFI_ERROR (gBS->HandleProtocol (Handles[i], &gEfiPartitionInfoProtocolGuid, (VOID **)&Info))) {
      continue;
    }
    if (Info->Type != PARTITION_TYPE_GPT) {
      continue;
    }
    for (k = 0; k < 36; k++) {
      Name[k] = (CHAR8)Info->Info.Gpt.PartitionName[k];
    }
    Name[36] = 0;
    Log ("%d: %a\n", (INT32)i, Name);
  }
}

STATIC
VOID
LogCpu ()
{
  Log ("[cpu]\n");
  Log ("CurrentEL=%lx\n", READ_SYSREG (CurrentEL) >> 2);
  Log ("MIDR_EL1=%016lx\n", READ_SYSREG (MIDR_EL1));
  Log ("ID_AA64MMFR0_EL1=%016lx\n", READ_SYSREG (ID_AA64MMFR0_EL1));
  Log ("ID_AA64MMFR1_EL1=%016lx\n", READ_SYSREG (ID_AA64MMFR1_EL1));
  Log ("ID_AA64MMFR2_EL1=%016lx\n", READ_SYSREG (ID_AA64MMFR2_EL1));
  Log ("ID_AA64PFR0_EL1=%016lx\n", READ_SYSREG (ID_AA64PFR0_EL1));
  Log ("ID_AA64PFR1_EL1=%016lx\n", READ_SYSREG (ID_AA64PFR1_EL1));
  Log ("ID_AA64ISAR0_EL1=%016lx\n", READ_SYSREG (ID_AA64ISAR0_EL1));
  Log ("ID_AA64ISAR1_EL1=%016lx\n", READ_SYSREG (ID_AA64ISAR1_EL1));
  Log ("ID_AA64DFR0_EL1=%016lx\n", READ_SYSREG (ID_AA64DFR0_EL1));
  Log ("SCTLR_EL1=%016lx\n", READ_SYSREG (SCTLR_EL1));
  Log ("TCR_EL1=%016lx\n", READ_SYSREG (TCR_EL1));
  Log ("MAIR_EL1=%016lx\n", READ_SYSREG (MAIR_EL1));
  Log ("TTBR0_EL1=%016lx\n", READ_SYSREG (TTBR0_EL1));
  Log ("VBAR_EL1=%016lx\n", READ_SYSREG (VBAR_EL1));
  Log ("CNTFRQ_EL0=%ld\n", READ_SYSREG (CNTFRQ_EL0));
  Log ("MPIDR_EL1=%016lx\n", READ_SYSREG (MPIDR_EL1));
  Log ("DAIF=%lx\n", READ_SYSREG (DAIF));
}

STATIC
VOID
LogDisplay ()
{
  EFI_STATUS                    Status;
  EFI_GRAPHICS_OUTPUT_PROTOCOL *Gop;

  Log ("[display]\n");

  Status = gBS->LocateProtocol (&gEfiGraphicsOutputProtocolGuid, NULL, (VOID **)&Gop);
  if (EFI_ERROR (Status)) {
    Log ("gop=missing status=%r\n", Status);
    return;
  }

  Log ("fb_base=%lx fb_size=%lx\n", Gop->Mode->FrameBufferBase, (UINT64)Gop->Mode->FrameBufferSize);
  Log ("width=%d height=%d stride=%d format=%d\n",
       Gop->Mode->Info->HorizontalResolution, Gop->Mode->Info->VerticalResolution,
       Gop->Mode->Info->PixelsPerScanLine, Gop->Mode->Info->PixelFormat);
}

STATIC
VOID
LogMemoryMap ()
{
  EFI_STATUS             Status;
  EFI_MEMORY_DESCRIPTOR *Map;
  UINTN                  MapSize = 0;
  UINTN                  MapKey;
  UINTN                  DescSize;
  UINT32                 DescVersion;

  Log ("[memmap]\n");

  Status = gBS->GetMemoryMap (&MapSize, NULL, &MapKey, &DescSize, &DescVersion);
  if (Status != EFI_BUFFER_TOO_SMALL) {
    Log ("getmemorymap status=%r\n", Status);
    return;
  }

  MapSize += SIZE_4KB;
  Map      = AllocatePool (MapSize);
  if (Map == NULL) {
    return;
  }

  Status = gBS->GetMemoryMap (&MapSize, Map, &MapKey, &DescSize, &DescVersion);
  if (EFI_ERROR (Status)) {
    Log ("getmemorymap status=%r\n", Status);
    return;
  }

  for (UINTN Offset = 0; Offset < MapSize; Offset += DescSize) {
    EFI_MEMORY_DESCRIPTOR *Desc = (EFI_MEMORY_DESCRIPTOR *)((UINT8 *)Map + Offset);

    Log ("%016lx %016lx type=%d attr=%lx\n", Desc->PhysicalStart,
         Desc->PhysicalStart + EFI_PAGES_TO_SIZE (Desc->NumberOfPages), Desc->Type, Desc->Attribute);
  }

  FreePool (Map);
}

STATIC
VOID
LogPayload ()
{
  XNU_PAYLOAD_HEADER *Header = (XNU_PAYLOAD_HEADER *)XNU_PAYLOAD_BASE;

  Log ("[payload]\n");
  Log ("base=%lx magic=%08x size=%x\n", (UINT64)XNU_PAYLOAD_BASE, Header->Magic, Header->Size);

}

STATIC
VOID
LogPersistence ()
{
  //
  // Does RAM written before a reset survive it? The kernel bring-up needs a
  // place for progress markers. Uses the tail of the reserved payload region.
  // (Device registers are deliberately not probed here: an MMIO read of the
  // IMEM / watchdog blocks took a synchronous exception on this platform.)
  //
  UINT32 *Ram = (UINT32 *)(UINTN)(XNU_PAYLOAD_BASE + XNU_PAYLOAD_MAX_SIZE - SIZE_4KB);

  Log ("[persistence]\n");
  Log ("ram_before=%08x %08x\n", Ram[0], Ram[1]);

  Ram[1] = (Ram[0] == XNU_MARKER_MAGIC) ? Ram[1] + 1 : 1;
  Ram[0] = XNU_MARKER_MAGIC;

  Log ("ram_after=%08x %08x\n", Ram[0], Ram[1]);
}

STATIC
VOID
FlushLog ()
{
  EFI_STATUS             Status;
  EFI_BLOCK_IO_PROTOCOL *BlockIo;
  UINTN                  BlockSize;
  UINTN                  WriteSize;

  BlockIo = FindLogPartition ();
  if (BlockIo == NULL || BlockIo->Media == NULL) {
    return;
  }

  BlockSize = BlockIo->Media->BlockSize;
  if (BlockSize == 0) {
    BlockSize = 512;
  }
  WriteSize = ALIGN_VALUE (mLogLen + 1, BlockSize);

  Status = BlockIo->WriteBlocks (BlockIo, BlockIo->Media->MediaId, 0, WriteSize, mLog);
  if (!EFI_ERROR (Status)) {
    BlockIo->FlushBlocks (BlockIo);
  }
}

//
// The payload is a list of named blobs. If it carries "loader.efi", that is
// the real XNU loader: start it straight from memory, so the loader can be
// iterated on without rebuilding this firmware.
//
STATIC
VOID
StartPayloadLoader ()
{
  XNU_PAYLOAD_HEADER *Header = (XNU_PAYLOAD_HEADER *)XNU_PAYLOAD_BASE;
  XNU_PAYLOAD_ENTRY  *Entry;
  UINT8              *Cursor;
  UINT8              *End;
  EFI_HANDLE          Handle;
  EFI_STATUS          Status;

  Log ("[loader] base=%lx magic=%08x size=%x\n", (UINT64)XNU_PAYLOAD_BASE, Header->Magic, Header->Size);
  if (Header->Magic != XNU_PAYLOAD_MAGIC || Header->Size > XNU_PAYLOAD_MAX_SIZE) {
    XnuDiagTag (12, "PAY_BAD ");
    Log ("[loader] bad payload header\n");
    FlushLog ();
    XnuPaintScreen (XNU_COLOR_REDBLUE);
    return;
  }
  XnuDiagTag (12, "PAY_OK  ");

  Cursor = (UINT8 *)(Header + 1);
  End    = Cursor + Header->Size;

  while (Cursor + sizeof (XNU_PAYLOAD_ENTRY) <= End) {
    Entry = (XNU_PAYLOAD_ENTRY *)Cursor;

    if (Entry->Name[0] == 0) {
      break;
    }

    Log ("[loader] entry %a size=%x\n", Entry->Name, Entry->Size);

    if (AsciiStrnCmp (Entry->Name, "loader.efi", sizeof (Entry->Name)) == 0) {
      XnuDiagTag (13, "LD_IMG  ");
      Handle = NULL;
      Status = gBS->LoadImage (FALSE, gImageHandle, NULL, Entry + 1, Entry->Size, &Handle);
      XnuDiagTag (13, EFI_ERROR (Status) ? "LD_FAIL " : "LD_OK   ");
      Log ("[loader] LoadImage -> %r handle=%lx\n", Status, (UINT64)(UINTN)Handle);
      FlushLog ();
      if (!EFI_ERROR (Status)) {
        XnuDiagTag (14, "ST_ENTER");
        Status = gBS->StartImage (Handle, NULL, NULL);
        XnuDiagTag (14, EFI_ERROR (Status) ? "ST_FAIL " : "ST_RET  ");
        Log ("[loader] StartImage -> %r\n", Status);
        FlushLog ();
      }
      return;
    }

    Cursor += sizeof (XNU_PAYLOAD_ENTRY) + ALIGN_VALUE (Entry->Size, 16);
  }

  XnuDiagTag (15, "NO_ENTRY");
  Log ("[loader] loader.efi entry not found\n");
  FlushLog ();
  XnuPaintScreen (XNU_COLOR_YELLOWCYAN);
}

VOID
XnuLoaderMain ()
{
  EFI_TIME Time;

  // Solid pink: the BDS hook reached XnuLoaderMain.
  XnuPaintScreen (XNU_COLOR_PINK);
  XnuDiagTag (11, "LOADER  ");

  mLog = AllocateZeroPool (LOG_SIZE);
  if (mLog == NULL) {
    gRT->ResetSystem (EfiResetCold, EFI_SUCCESS, 0, NULL);
    CpuDeadLoop ();
  }

  mLogLen = 0;
  Log ("== XNULOADER LOG v2 ==\n");
  if (!EFI_ERROR (gRT->GetTime (&Time, NULL))) {
    Log ("time=%04d-%02d-%02d %02d:%02d:%02d\n", Time.Year, Time.Month, Time.Day, Time.Hour, Time.Minute, Time.Second);
  }
  FlushLog ();

  LogCpu ();
  FlushLog ();

  LogPartitions ();
  FlushLog ();

  LogDisplay ();
  FlushLog ();

  LogMemoryMap ();
  FlushLog ();

  LogPayload ();
  FlushLog ();

  LogPersistence ();
  FlushLog ();

  // Start the real loader from the payload (does not return when it works).
  StartPayloadLoader ();

  // It came back: loader.efi was not started.  Solid light green.
  XnuDiagTag (15, "DONE    ");
  Log ("== StartPayloadLoader returned ==\n");
  FlushLog ();
  XnuPaintScreen (XNU_COLOR_LIGHTGREEN);

  // The phone is unattended: always come back.
  gRT->ResetSystem (EfiResetCold, EFI_SUCCESS, 0, NULL);
  CpuDeadLoop ();
}
