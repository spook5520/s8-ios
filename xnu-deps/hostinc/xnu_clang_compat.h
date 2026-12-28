/*
 * Force-included into every XNU translation unit when building with stock
 * (non-Apple) clang. Apple's clang has builtins that describe the pointer/data
 * layout of a type for kalloc_type; upstream clang lacks them, so every type
 * is conservatively described as "mixed pointers and data".
 */
#ifndef XNU_CLANG_COMPAT_H
#define XNU_CLANG_COMPAT_H
#if !defined(ASSEMBLER) && !defined(__ASSEMBLER__)
#if !__has_builtin(__builtin_xnu_type_signature)
#define XNU_NO_TYPE_BUILTINS                     1
#define __builtin_xnu_type_signature(type)       "12"
#define __builtin_xnu_type_summary(type)         ((1U << 1) | (1U << 2))
#ifdef __cplusplus
#define __builtin_xnu_types_compatible(a, b)     __is_same(a, b)
#else
#define __builtin_xnu_types_compatible(a, b)     __builtin_types_compatible_p(a, b)
#endif
#else
#define XNU_NO_TYPE_BUILTINS                     0       /* Apple's clang: the real ones */
#endif
/*
 * C23's __builtin_clzg/__builtin_ctzg (clang 19 and later; xnu-12377's osfmk/kern/bits.h uses them): the width-less
 * forms for a 64-bit argument on older stock clang (Ubuntu 24.04's clang 18), with the same zero fallback.
 */
#if !__has_builtin(__builtin_clzg)
#define __builtin_clzg(x, zero)                  ((x) ? __builtin_clzll((unsigned long long)(x)) : (zero))
#endif
#if !__has_builtin(__builtin_ctzg)
#define __builtin_ctzg(x, zero)                  ((x) ? __builtin_ctzll((unsigned long long)(x)) : (zero))
#endif
#endif
#endif
