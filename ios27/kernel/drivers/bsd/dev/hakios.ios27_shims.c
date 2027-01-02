/*
 * Link shims for building xnu-12377 (STARLTE / dreamlte) with stock clang on Linux.
 *
 * Apple's clang and compiler-rt supply the UBSan minimal handlers, the PGO buffer
 * helpers and the IORPC Dispatch stubs to the kernel image. Stock clang emits the
 * references in a DEVELOPMENT build but does not link a kernel runtime, so provide
 * the no-op equivalents here.
 *
 * The dreamlte driver overlay also replaces scion-kernel's cs47l93 and Mali sources
 * with 8895 versions: cs47l93 self-starts through STARTUP(), and the Mali audio
 * wake hook is unused. Their callers (IOKitBSDInit.cpp, hakios.exynos_abox.c,
 * hakios.exynos_pcie.c, hakios.brcmfmac.c) still reference the old entry points.
 */
#include <libkern/libkern.h>
#include <mach/kern_return.h>
#include <stdarg.h>
#include <stdint.h>
#include <sys/systm.h>

int __cxa_atexit(void (*func)(void *), void *arg, void *dso);
int
__cxa_atexit(void (*func)(void *), void *arg, void *dso)
{
	(void)func;
	(void)arg;
	(void)dso;
	return 0;
}

void __ubsan_handle_add_overflow_minimal(void *, void *);
void __ubsan_handle_divrem_overflow_minimal(void *, void *);
void __ubsan_handle_mul_overflow_minimal(void *, void *);
void __ubsan_handle_negate_overflow_minimal(void *, void *);
void __ubsan_handle_sub_overflow_minimal(void *, void *);

void __ubsan_handle_add_overflow_minimal(void *a, void *b) { (void)a; (void)b; }
void __ubsan_handle_divrem_overflow_minimal(void *a, void *b) { (void)a; (void)b; }
void __ubsan_handle_mul_overflow_minimal(void *a, void *b) { (void)a; (void)b; }
void __ubsan_handle_negate_overflow_minimal(void *a, void *b) { (void)a; (void)b; }
void __ubsan_handle_sub_overflow_minimal(void *a, void *b) { (void)a; (void)b; }

uint64_t __llvm_profile_get_size_for_buffer_internal(
	const char *, const char *, const char *, const char *,
	const char *, const char *, const char *, const char *,
	const char *, const char *, const char *, const char *);
int __llvm_profile_write_buffer_internal(
	char *, const char *, const char *, const char *, const char *,
	const char *, const char *, const char *, const char *);

uint64_t
__llvm_profile_get_size_for_buffer_internal(
	const char *a, const char *b, const char *c, const char *d,
	const char *e, const char *f, const char *g, const char *h,
	const char *i, const char *j, const char *k, const char *l)
{
	(void)a; (void)b; (void)c; (void)d; (void)e; (void)f;
	(void)g; (void)h; (void)i; (void)j; (void)k; (void)l;
	return 0;
}

int
__llvm_profile_write_buffer_internal(
	char *a, const char *b, const char *c, const char *d, const char *e,
	const char *f, const char *g, const char *h, const char *i)
{
	(void)a; (void)b; (void)c; (void)d; (void)e;
	(void)f; (void)g; (void)h; (void)i;
	return 0;
}

/* IOExtensiblePaniclog's IORPC dispatch entry points are synthesized by Apple's
 * toolchain; nothing in this kernel sends it an IORPC. */
kern_return_t _ZN20IOExtensiblePaniclog8DispatchE5IORPC(void *, void *);
kern_return_t _ZN20IOExtensiblePaniclog9MetaClass8DispatchE5IORPC(void *, void *);

kern_return_t
_ZN20IOExtensiblePaniclog8DispatchE5IORPC(void *self, void *rpc)
{
	(void)self;
	(void)rpc;
	return KERN_FAILURE;
}

kern_return_t
_ZN20IOExtensiblePaniclog9MetaClass8DispatchE5IORPC(void *self, void *rpc)
{
	(void)self;
	(void)rpc;
	return KERN_FAILURE;
}

void hakios_cs47l93_init(void);
void hakios_keep(const char *format, ...);
void hakios_mali_audio_wake(void);

void
hakios_cs47l93_init(void)
{
	/* dreamlte's cs47l93.c starts itself with STARTUP(EARLY_BOOT, ...). */
}

void
hakios_keep(const char *format, ...)
{
	char line[200];
	va_list ap;

	va_start(ap, format);
	vsnprintf(line, sizeof(line), format, ap);
	va_end(ap);
	printf("%s\n", line);
}

void
hakios_mali_audio_wake(void)
{
}
