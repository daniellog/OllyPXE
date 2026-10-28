#!/usr/bin/env bash
# ==============================================================================
# Build the iPXE boot binaries served by dnsmasq over TFTP.
#
# Produces build/undionly.kpxe (legacy BIOS) and build/ipxe.efi (x86-64 UEFI),
# each with `embed.ipxe` embedded so clients chain http://HOST:PORT/boot.ipxe.
#
# CONSOLE_FRAMEBUFFER is re-enabled for BIOS (it is #undef'd by default in
# iPXE's config/console.h) so `console --picture .../assets/menu.png` can draw
# the boot-menu background and logo. PNG support is on by default.
#
# Requirements: git, make, gcc, binutils, perl, liblzma-dev.
# Deploy:       scp build/{undionly.kpxe,ipxe.efi} root@192.0.2.53:/var/lib/olly-pxe/tftp/
#
# Run: ./build-ipxe.sh
# ==============================================================================
set -euo pipefail

IPXE_REPO="${IPXE_REPO:-https://github.com/ipxe/ipxe.git}"
# Pin to the iPXE commit the binaries were last built from.
IPXE_COMMIT="${IPXE_COMMIT:-65450656e502c2456b9b32b9dff09152f2a754b8}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

echo "[+] fetching iPXE ($IPXE_COMMIT)"
git clone --quiet "$IPXE_REPO" "$tmp/ipxe"
git -C "$tmp/ipxe" checkout --quiet "$IPXE_COMMIT"

if [ -f "$SCRIPT_DIR/patches/ipxe-fbcon-scale.patch" ]; then
    echo "[+] applying fbcon font scaling patch"
    git -C "$tmp/ipxe" apply "$SCRIPT_DIR/patches/ipxe-fbcon-scale.patch"
fi

cd "$tmp/ipxe/src"
mkdir -p config/local
printf '#define CONSOLE_FRAMEBUFFER\n' > config/local/console.h
cat << 'EOF' > config/local/usb.h
/* Keep UEFI vendor USB drivers active by disabling native iPXE USB host controllers */
#undef USB_HCD_XHCI
#undef USB_HCD_EHCI
#undef USB_HCD_UHCI
EOF

echo "[+] building undionly.kpxe (BIOS)"
make -j"$(nproc)" bin-x86_64-pcbios/undionly.kpxe EMBED="$SCRIPT_DIR/embed.ipxe"

echo "[+] building ipxe.efi (x86-64 UEFI)"
make -j"$(nproc)" bin-x86_64-efi/ipxe.efi EMBED="$SCRIPT_DIR/embed.ipxe"

mkdir -p "$SCRIPT_DIR/build"
cp bin-x86_64-pcbios/undionly.kpxe "$SCRIPT_DIR/build/undionly.kpxe"
cp bin-x86_64-efi/ipxe.efi "$SCRIPT_DIR/build/ipxe.efi"

echo "[+] wrote build/undionly.kpxe and build/ipxe.efi"
