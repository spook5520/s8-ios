#ifndef _XNU_LOADER_H_
#define _XNU_LOADER_H_

//
// The boot shim copies everything appended after the UEFI FD to this address.
// The region is marked reserved in the device memory map.
//
#define XNU_PAYLOAD_BASE      0xF0000000ULL
#define XNU_PAYLOAD_MAX_SIZE  0x04000000ULL
#define XNU_PAYLOAD_MAGIC     0x50554E58 // "XNUP"

typedef struct {
  UINT32 Magic;
  UINT32 Size;
} XNU_PAYLOAD_HEADER;

// The header is followed by entries; an empty name ends the list.
typedef struct {
  CHAR8  Name[16];
  UINT32 Size;
  UINT32 Reserved;
  // UINT8 Data[Size], padded to 16 bytes
} XNU_PAYLOAD_ENTRY;

// Raw GPT partition that receives the text log (read back from Android).
// dreamlte: CACHE (18.8 MB, unused by HakiOS) - the S8 has no "logdump" partition.
#define XNU_LOG_PARTITION  L"CACHE"

#define XNU_MARKER_MAGIC  0x584E5521 // "XNU!"

VOID
XnuLoaderMain ();

//
// Write an 8-character stage tag into both pstore pmsg zones (RAM at 0x92000100 / 0x92004100,
// slot 0..15, 16 bytes each), which Linux/TWRP exposes as /sys/fs/pstore/pmsg-ramoops-0.
// This is the progress channel when neither the screen (the panel keeps S-Boot's frame) nor
// a raw partition (no BlockIo in this firmware) is available.  Needs the "HakiOS pmsg" region
// mapped by dreamlte's MemoryMapLib (patched by ci/apply-hakios-uefi.py).
//
VOID
XnuDiagTag (
  IN UINTN       Slot,
  IN CONST CHAR8 *Tag
  );

//
// Fill the bootloader framebuffer (dreamlte: 0xCC000000, "Display Reserved", 1440x2960x4)
// with one solid colour.  A coarse progress marker that stays on the screen even when
// no console or log partition is available.  The same colours are painted by
// BootShim.S and Sec.c (patched by ci/apply-hakios-uefi.py).
//
VOID
XnuPaintScreen (
  IN UINT32 Color
  );

#endif /* _XNU_LOADER_H_ */
