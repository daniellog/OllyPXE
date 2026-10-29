#!/usr/bin/env bash
# ==============================================================================
# Build the iPXE boot binaries served by dnsmasq over TFTP.
#
# Produces build/undionly.kpxe (legacy BIOS), build/ipxe.efi (x86-64 UEFI),
# and build/snponly.efi (UEFI Simple Network Protocol only),
# each with `embed.ipxe` embedded so clients chain http://HOST:PORT/boot.ipxe.
#
# CONSOLE_FRAMEBUFFER is re-enabled for BIOS (it is #undef'd by default in
# iPXE's config/console.h) so `console --picture .../assets/menu.png` can draw
# the boot-menu background and logo. PNG support is on by default.
#
# Requirements: git, make, gcc, binutils, perl, liblzma-dev.
# Deploy:       scp build/{undionly.kpxe,ipxe.efi,snponly.efi} root@192.0.2.53:/var/lib/olly-pxe/tftp/
#
# Run: ./build-ipxe.sh
# ==============================================================================
set -euo pipefail

IPXE_REPO="${IPXE_REPO:-https://github.com/ipxe/ipxe.git}"
# Pin to the iPXE commit the binaries were last built from.
IPXE_COMMIT="${IPXE_COMMIT:-65450656e502c2456b9b32b9dff09152f2a754b8}"
IPXE_CACHE_DIR="${IPXE_CACHE_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/olly-pxe/ipxe.git}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

if [ -n "$IPXE_CACHE_DIR" ]; then
    if [ ! -d "$IPXE_CACHE_DIR" ]; then
        echo "[+] initializing iPXE cache in $IPXE_CACHE_DIR"
        mkdir -p "$(dirname "$IPXE_CACHE_DIR")"
        git clone --mirror --quiet "$IPXE_REPO" "$IPXE_CACHE_DIR"
    fi
    echo "[+] cloning iPXE from local cache ($IPXE_COMMIT)"
    git clone --quiet --shared "$IPXE_CACHE_DIR" "$tmp/ipxe"
    if ! git -C "$tmp/ipxe" checkout --quiet "$IPXE_COMMIT" 2>/dev/null; then
        echo "[+] fetching $IPXE_COMMIT into cache"
        git -C "$IPXE_CACHE_DIR" fetch --quiet origin
        git -C "$tmp/ipxe" fetch --quiet "$IPXE_CACHE_DIR"
        git -C "$tmp/ipxe" checkout --quiet "$IPXE_COMMIT"
    fi
else
    echo "[+] fetching iPXE ($IPXE_COMMIT)"
    git clone --quiet "$IPXE_REPO" "$tmp/ipxe"
    git -C "$tmp/ipxe" checkout --quiet "$IPXE_COMMIT"
fi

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

echo "[+] building snponly.efi (x86-64 UEFI SNP)"
make -j"$(nproc)" bin-x86_64-efi/snponly.efi EMBED="$SCRIPT_DIR/embed.ipxe"

mkdir -p "$SCRIPT_DIR/build"
cp bin-x86_64-pcbios/undionly.kpxe "$SCRIPT_DIR/build/undionly.kpxe"
cp bin-x86_64-efi/ipxe.efi "$SCRIPT_DIR/build/ipxe.efi"
cp bin-x86_64-efi/snponly.efi "$SCRIPT_DIR/build/snponly.efi"

echo "[+] wrote build/undionly.kpxe, build/ipxe.efi, and build/snponly.efi"
