#!/bin/bash
# The kernel tree of a profile on an XNU base other than xnu-8796 (ios-26, ios-27): Scion-Project/xnu at the commit the profile pins,
# with Scion's changes as commits on Apple's tag (docs/xnu-fork.md), and then what is not in the fork: the drivers and the
# configuration, as xnu/apply.sh adds them.
# usage: xnu/apply-series.sh [DIR]              (default: $XNU_SRC, else the OS profile's tree: xnu-src/<xnu_tag> next to this directory)
# env:   XNU_FORK_URL  where to fetch the fork from (default the profile's xnu_fork; a clone that has the commit will do)
# A profile whose `drivers` is none (ios-27) takes no driver from drivers/: its fork's branch carries them, apart from the files its
# `fork_copy` names. The result is a git tree on the branch "hakios", the fork's commit checked out. A directory that already
# exists is left alone.
set -e
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
python3 "$HERE/../tools/os-profile.py" require || exit 1
DIR=${1:-${XNU_SRC:-$HERE/../$(OS_PROFILE_QUIET=1 python3 "$HERE/../tools/os-profile.py" get src)}}

. "$HERE/fork.sh"
[ -e "$DIR" ] && { echo "apply.sh: $DIR already exists; not touching it" >&2; exit 1; }
BASEID=$(OS_PROFILE_QUIET=1 python3 "$HERE/../tools/os-profile.py" get base)
[ -f "$HERE/../drivers/map" ] || { echo "apply.sh: no drivers/map next to xnu/ (the drivers are in drivers/)" >&2; exit 1; }
mkdir -p "$(dirname "$DIR")"
DIR=$(cd "$(dirname "$DIR")" && pwd)/$(basename "$DIR")
trap 'echo "apply-series.sh: failed; removing the incomplete $DIR" >&2; rm -rf "$DIR"' ERR
# Scion-Project/xnu at the profile's commit: Apple's tag with the imports, Scion's changes and what its scripts stage, as commits.
# The STARLTE profiles take fork_copy after their patches: the S8+ port's ios27 patch carries its own copies of the five shared
# drivers it changes (bsd/dev/hakios.ssp.c, bsd/dev/hakios.bcm4361_bt.c, iokit/Kernel/hakios.bt_node.cpp, hakios.m2m_core.h,
# hakios.m2m_scaler.cpp), so copying them first would collide with the patch's new-file hunks.
MACHINE_CONFIG=$(_scion_profile_get machine || true)
[ "$MACHINE_CONFIG" = STARLTE ] && export FORK_SKIP_COPY=1
fork_checkout "$DIR"
# This repository's patches for the 12377 base, applied in name order on the fork's tree (xnu/12377/*.patch): what the fork's
# series does not carry yet. linux-makefile.patch: the Makefile and MakeInc.top ask /usr/sbin/sysctl for hw.physicalcpu,
# hw.logicalcpu and hw.memsize, which Linux's sysctl does not have (xnu-8796's series had the same change; 12377's did not);
# SETUP/config/doconf's /bin/csh; and the two TestDextRematch iig sources (their pre-generated headers are not in a public SDK).
# The *-starlte-* ones are the Exynos 8895 boards' (Galaxy S8/S8+ on the STARLTE machine layer): the S8+ port's ios27 patch
# (Cypsix/s8plus-ios, ios27/kernel/s8plus-ios27.patch, against this fork commit) and this repository's dreamlte additions
# (bsd/dev/dream_s6sy761.c, IOKitBSDInit.cpp, the 8895 SoC header); only a profile whose machine is STARLTE takes them.
for _p in "$HERE"/12377/*.patch; do
	[ -f "$_p" ] || continue
	case "$(basename "$_p")" in
	*-starlte-*) [ "$MACHINE_CONFIG" = STARLTE ] || continue ;;
	esac
	(cd "$DIR" && git apply "$_p") || { echo "apply-series.sh: $_p does not apply to the fork's tree" >&2; false; }
done
# the STARLTE profiles: the rest of fork_copy, where the patches left nothing (fork_copy_files keep), and then the ios-27 kernel's
# driver overlay (ios27/kernel/drivers/<path in the tree>): the files of the 8895 boards' drivers that differ from the ones
# fork_copy took, laid over them; the S8+ port's (Cypsix/s8plus-ios, ios27/kernel/drivers)
if [ "$MACHINE_CONFIG" = STARLTE ]; then
	(cd "$DIR" && fork_copy_files keep) || false
	# The S8+ port left an older bsd/dev/hakios.bcm_hci.h that repeats the UART/PCAL helpers
	# scion-kernel now keeps in hakios.bcm4361_uart.h: take scion-kernel's HCI-only header.
	cp -p "$HERE/../scion-kernel/drivers/bluetooth/bcm/hakios.bcm_hci.h" "$DIR/bsd/dev/hakios.bcm_hci.h"
	if [ -d "$HERE/../ios27/kernel/drivers" ]; then
		(cd "$HERE/../ios27/kernel/drivers" && find . -type f) | while read -r _f; do
			_f=${_f#./}
			mkdir -p "$DIR/$(dirname "$_f")"
			cp -p "$HERE/../ios27/kernel/drivers/$_f" "$DIR/$_f"
			echo "/$_f" >> "$DIR/.git/info/exclude"
		done
	fi
fi
NDRIVERS=0
if [ "$(_scion_profile_get drivers || true)" = none ]; then
echo "apply-series.sh: this profile carries its own drivers (drivers none), none is taken from drivers/"
else
# the drivers are kept by subsystem (drivers/<subsystem>/), not at their place in Apple's tree: drivers/map says where
# each one goes, one line per file: "<subsystem> <path in the tree>"
while read -r sub tree _; do
	case "$sub" in ''|'#'*) continue ;; esac
	[ -f "$HERE/../drivers/$sub/$(basename "$tree")" ] || { echo "apply.sh: drivers/$sub/$(basename "$tree") is in drivers/map but missing" >&2; false; }
	mkdir -p "$(dirname "$tree")"
	cp -p "$HERE/../drivers/$sub/$(basename "$tree")" "$tree"
	NDRIVERS=$((NDRIVERS + 1))
done < "$HERE/../drivers/map"
# the drivers of the SoC and device repositories checked out (socs/*/drivers/, devices/*/drivers/)
python3 "$HERE/../tools/hakios-config.py" external-files | while IFS="$(printf '\t')" read -r src tree; do
	mkdir -p "$(dirname "$tree")"
	cp -p "$src" "$tree"
done
# which of them are built is the configuration's (drivers/*/conf, CONFIG_HAKIOS_*): put into the tree as XNU reads it.
# What that writes is made again for every build, so it is kept out of git status.
printf '%s\n' config/MASTER.hakios bsd/dev/hakios.drivers.h >> .git/info/exclude
# Into XNU's configuration where the base's fork has made a place for them (the HakiOS block of bsd/conf/files, read with
# config/MASTER.hakios): both do. Which drivers a base gets is drivers/*/conf's `bases` (docs/two-bases.md).
if grep -qF "# HakiOS drivers: made by tools/hakios-config.py kernel" bsd/conf/files; then
	python3 "$HERE/../tools/hakios-config.py" kernel --tree "$DIR"
else
	echo "apply-series.sh: $BASEID: the drivers are in the tree but not in its configuration (docs/two-bases.md)"
fi
fi
echo "apply-series.sh: $DIR: Scion-Project/xnu ${FORK_COMMIT:0:12} + $NDRIVERS drivers"
