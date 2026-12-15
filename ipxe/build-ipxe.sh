#!/usr/bin/env bash
# ==============================================================================
# Build the iPXE boot binaries served by dnsmasq over TFTP.
#
# Produces build/undionly.kpxe (legacy BIOS), build/ipxe.efi (x86-64 UEFI),
# and build/snponly.efi (UEFI Simple Network Protocol only),
# each with an embedded script so clients chain the OllyPXE menu. By default that is
# ipxe/embed.ipxe: http://<server>:16001/boot.ipxe, where <server> is the proxy-DHCP
# next-server when there is one, otherwise the DHCP next-server (option 66). Set OLLY_PXE_BOOT_URL to bake in a different URL,
# e.g. OLLY_PXE_BOOT_URL=http://pxe.example.net:16001/boot.ipxe
#
# CONSOLE_FRAMEBUFFER is re-enabled for BIOS (it is #undef'd by default in
# iPXE's config/console.h) so `console --picture .../assets/menu.png` can draw
# the boot-menu background and logo. PNG support is on by default.
#
# Requirements: git, make, gcc, binutils, perl, liblzma-dev.
# Install:      copy build/{undionly.kpxe,ipxe.efi,snponly.efi} into <data dir>/tftp/ on the Docker host
#
# Run: ./ipxe/build-ipxe.sh   (output goes to build/, or $OLLY_PXE_BUILD_DIR)
# ==============================================================================
set -euo pipefail

IPXE_REPO="${IPXE_REPO:-https://github.com/ipxe/ipxe.git}"
# Pin to the iPXE commit the binaries were last built from.
IPXE_COMMIT="${IPXE_COMMIT:-65450656e502c2456b9b32b9dff09152f2a754b8}"
IPXE_CACHE_DIR="${IPXE_CACHE_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/olly-pxe/ipxe.git}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
EMBED_FILE="$SCRIPT_DIR/embed.ipxe"
BUILD_DIR="${OLLY_PXE_BUILD_DIR:-$REPO_ROOT/build}"
case "$BUILD_DIR" in /*) ;; *) BUILD_DIR="$PWD/$BUILD_DIR" ;; esac

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

if [ -n "${OLLY_PXE_BOOT_URL:-}" ]; then
    EMBED_FILE="$tmp/embed.ipxe"
    # shellcheck disable=SC2016  # ${next-server} is an iPXE variable, not shell
    printf '#!ipxe\ndhcp || shell\nchain %s || chain tftp://${next-server}/olly.ipxe || shell\n' "$OLLY_PXE_BOOT_URL" > "$EMBED_FILE"
    echo "[+] embedding boot URL $OLLY_PXE_BOOT_URL"
fi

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
make -j"$(nproc)" bin-x86_64-pcbios/undionly.kpxe EMBED="$EMBED_FILE"

echo "[+] building ipxe.efi (x86-64 UEFI)"
make -j"$(nproc)" bin-x86_64-efi/ipxe.efi EMBED="$EMBED_FILE"

echo "[+] building snponly.efi (x86-64 UEFI SNP)"
make -j"$(nproc)" bin-x86_64-efi/snponly.efi EMBED="$EMBED_FILE"

mkdir -p "$BUILD_DIR"
cp bin-x86_64-pcbios/undionly.kpxe "$BUILD_DIR/undionly.kpxe"
cp bin-x86_64-efi/ipxe.efi "$BUILD_DIR/ipxe.efi"
cp bin-x86_64-efi/snponly.efi "$BUILD_DIR/snponly.efi"

echo "[+] wrote undionly.kpxe, ipxe.efi and snponly.efi to $BUILD_DIR"
