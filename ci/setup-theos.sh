#!/bin/bash
# SPDX-License-Identifier: MIT-0
# Lay out what the Linux build host needs in $THEOS (default /home/runner/theos), the way theos's own
# Linux installer does:
#   toolchain/linux/iphone/bin/{clang,clang++,ld,nm,otool,strip,lipo,libtool,install_name_tool,...}
#     from github.com/L1ghtmann/llvm-project iOSToolchain-x86_64.tar.xz (the non-Swift toolchain)
#   sdks/iPhoneOS16.5.sdk
#     iPhoneOS16.5.sdk of github.com/theos/sdks (sparse checkout: only that SDK)
# and make the unversioned LLVM tools the cross build calls (llvm-ar, llvm-strip, lld-link, ...) reachable
# on PATH whatever version apt installed them under.
set -euo pipefail
: "${THEOS:=$HOME/theos}"
export THEOS
mkdir -p "$THEOS"

B="$THEOS/toolchain/linux/iphone/bin"
if [ ! -x "$B/clang" ]; then
	echo "setup-theos: fetching Linux iOS toolchain (L1ghtmann/llvm-project iOSToolchain-x86_64.tar.xz)"
	mkdir -p "$THEOS/toolchain"
	T="$THEOS/toolchain/iostc.tar.xz"
	curl -fL --retry 3 --retry-delay 5 -o "$T" \
		"https://github.com/L1ghtmann/llvm-project/releases/latest/download/iOSToolchain-x86_64.tar.xz"
	tar -xJf "$T" -C "$THEOS/toolchain/"
	rm -f "$T"
fi
# The Apple link editor in that toolchain is ld64.lld (or ld64); xnu-deps/setup.sh links host/bin/ld64 to
# $B/ld and xnu-clang passes --ld-path .../ld64, so $B/ld has to exist under that name.
if [ ! -e "$B/ld" ]; then
	for c in ld64 ld64.lld ld.lld; do
		if [ -e "$B/$c" ]; then
			ln -sf "$c" "$B/ld"
			echo "setup-theos: $B/ld -> $c"
			break
		fi
	done
fi
echo "setup-theos: toolchain bin ($B):"
ls -la "$B" | head -60 || true
for t in clang clang++ ld nm otool strip lipo libtool install_name_tool; do
	[ -e "$B/$t" ] || { echo "setup-theos: toolchain is missing $t"; exit 1; }
done

# unversioned LLVM tools: apt's llvm/clang packages keep them in /usr/lib/llvm-N/bin, and only some get
# /usr/bin alternatives. The build calls llvm-ar/llvm-ranlib/llvm-strip/llvm-nm/llvm-objcopy/llvm-size/
# llvm-as/lld-link/ld.lld by those names.
LLVM_BIN=""
for d in $(ls -d /usr/lib/llvm-*/bin 2>/dev/null | sort -V); do LLVM_BIN=$d; done
[ -n "$LLVM_BIN" ] || { echo "setup-theos: no /usr/lib/llvm-*/bin (install clang llvm lld)"; exit 1; }
echo "setup-theos: LLVM tools from $LLVM_BIN"
for t in llvm-ar llvm-ranlib llvm-strip llvm-nm llvm-objcopy llvm-size llvm-as llvm-objdump llvm-readelf lld-link ld.lld; do
	if ! command -v "$t" >/dev/null 2>&1 && [ -e "$LLVM_BIN/$t" ]; then
		sudo ln -sf "$LLVM_BIN/$t" "/usr/local/bin/$t" 2>/dev/null || ln -sf "$LLVM_BIN/$t" "$HOME/.local/bin/$t" 2>/dev/null || true
	fi
done
for t in llvm-ar llvm-ranlib llvm-strip llvm-nm llvm-objcopy llvm-size; do
	command -v "$t" >/dev/null 2>&1 || { echo "setup-theos: $t not on PATH after linking from $LLVM_BIN"; exit 1; }
done
command -v llvm-ar; command -v llvm-strip; command -v llvm-nm

if [ ! -d "$THEOS/sdks/iPhoneOS16.5.sdk/usr/include" ]; then
	echo "setup-theos: fetching iPhoneOS16.5.sdk from github.com/theos/sdks (sparse)"
	rm -rf "$THEOS/sdks-src"
	git clone --depth 1 --filter=blob:none --sparse https://github.com/theos/sdks.git "$THEOS/sdks-src"
	git -C "$THEOS/sdks-src" sparse-checkout set iPhoneOS16.5.sdk
	mkdir -p "$THEOS/sdks"
	ln -sfn "$THEOS/sdks-src/iPhoneOS16.5.sdk" "$THEOS/sdks/iPhoneOS16.5.sdk"
fi
[ -d "$THEOS/sdks/iPhoneOS16.5.sdk/usr/include" ] || { echo "setup-theos: iPhoneOS16.5.sdk missing"; ls -la "$THEOS/sdks"; exit 1; }
if [ ! -e "$THEOS/sdks/iPhoneOS16.5.sdk/System/Library/Frameworks/Foundation.framework/Foundation.tbd" ]; then
	echo "setup-theos: WARNING: Foundation.tbd not found in the SDK (listing frameworks):"
	ls "$THEOS/sdks/iPhoneOS16.5.sdk/System/Library/Frameworks" 2>/dev/null | head -10 || true
fi
du -sh "$THEOS/toolchain" "$THEOS/sdks" 2>/dev/null || true
echo "setup-theos: OK (THEOS=$THEOS)"
