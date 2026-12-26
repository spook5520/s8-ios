#!/bin/bash
# SPDX-License-Identifier: MIT-0
# Fetch the Galaxy S8's (dreamlte) Broadcom BCM4361 B0 Wi-Fi and Bluetooth firmware for the build.
# The blobs are Samsung's and never kept in this repository: this takes them from the public
# exynos8895 LineageOS vendor trees at pinned commits and checks every file's SHA-256.
#
#   Wi-Fi  exynos8895/android_vendor_samsung_universal8895-common
#          bcmdhd_sta.bin_b0  -> fw-wifi/brcmfmac4361b0-pcie.bin
#          bcmdhd_clm.blob    -> fw-wifi/brcmfmac4361b0-pcie.clm_blob
#          nvram.txt_*_b0     -> fw-wifi/nvram.txt_*_b0   (the kernel picks the module's from OTP)
#   BT     exynos8895/android_vendor_samsung_dreamlte
#          bcm4361B0_murata.hcd, bcm4361B0_semco.hcd -> fw-bt/
#
# userland/build.sh installs ../fw-wifi/brcmfmac4361*-pcie.*, ../fw-wifi/nvram.txt_* and
# ../fw-bt/*.hcd into root.apfs /fw.
set -euo pipefail
cd "$(dirname "$0")/.."

U="https://raw.githubusercontent.com/exynos8895/android_vendor_samsung_universal8895-common/783db1e4b827e69ea861f12c87d60a130126b828/proprietary/vendor/etc/wifi"
D="https://raw.githubusercontent.com/exynos8895/android_vendor_samsung_dreamlte/b04a4e470168220e30a58888f6a960e37db91b7c/proprietary/vendor/firmware"
W=$(mktemp -d)
trap 'rm -rf "$W"' EXIT

get() { # url dir name sha256
	curl -fsSL --retry 3 --retry-delay 3 -o "$W/$3" "$1/$3" || { echo "fetch-fw: could not download $3" >&2; exit 1; }
	echo "$4  $W/$3" | sha256sum -c --quiet - || { echo "fetch-fw: $3 is not the expected file" >&2; exit 1; }
	echo "ok: $3 ($(stat -c %s "$W/$3") bytes)"
}

mkdir -p fw-wifi fw-bt

get "$U" wifi bcmdhd_sta.bin_b0 171e66d61ac3e838fdb3fa62fd5dd6c8e590db192247dac1a8c60a364e30ac69
cp "$W/bcmdhd_sta.bin_b0" fw-wifi/brcmfmac4361b0-pcie.bin

get "$U" wifi bcmdhd_clm.blob 3946c543c28161ac82a74d292ac1f30e4c32ddf250555d5eee964178777bb6e6
cp "$W/bcmdhd_clm.blob" fw-wifi/brcmfmac4361b0-pcie.clm_blob

while read -r name sha; do
	[ -n "$name" ] || continue
	get "$U" wifi "$name" "$sha"
	cp "$W/$name" "fw-wifi/$name"
done <<'EOF'
nvram.txt_murata_r013_b0 eddc1b9f8eee1604ebea1f6b6b7312ded1a1360e1acf2a45841c7127213f488b
nvram.txt_murata_r014_b0 eddc1b9f8eee1604ebea1f6b6b7312ded1a1360e1acf2a45841c7127213f488b
nvram.txt_murata_r020_b0 eddc1b9f8eee1604ebea1f6b6b7312ded1a1360e1acf2a45841c7127213f488b
nvram.txt_murata_r033_b0 8fd1a6bfb1f10426af2cd436a1c30c09d41b39e7a3b49073f57d2ad50496d07b
nvram.txt_r01d_b0 6c4b170db352b816997148350935af5c76265a946caf84920bea85d8595c7fc3
nvram.txt_r01f_b0 6c4b170db352b816997148350935af5c76265a946caf84920bea85d8595c7fc3
nvram.txt_r01i_b0 fd4d873525de5dcf9c2550877145917c1ae6b4e776bceff5889339e646f6a92a
nvram.txt_r02g_b0 c16b0507e73891ad36c7f1724b018050f05fcf3cb134b4b7e94a315fcd32c927
nvram.txt_r02j_b0 3e143e6639ae8ac7b08bf607086c37053097466ab6522be4093dc9ff03210aeb
EOF

get "$D" bt bcm4361B0_murata.hcd f65374e20f9b48df7f6ed337a7d0272e6f3a14140c79153729ba32df6189b336
cp "$W/bcm4361B0_murata.hcd" fw-bt/bcm4361B0_murata.hcd

get "$D" bt bcm4361B0_semco.hcd 4aba7c78c9aa22f4c32fcd25e3c191ce9c74a39a81c745ea1af216c36aba311a
cp "$W/bcm4361B0_semco.hcd" fw-bt/bcm4361B0_semco.hcd

echo "fetch-fw: fw-wifi: $(ls fw-wifi | wc -l) files, fw-bt: $(ls fw-bt | wc -l) files"
ls -l fw-wifi fw-bt
