#!/usr/bin/env bash
# Create an OllyPXE container on a Proxmox VE host (run this in the Proxmox shell, as root).
#
#   bash -c "$(curl -fsSL https://github.com/daniellog/OllyPXE/releases/latest/download/create-lxc.sh)"
#
# Creates a small unprivileged Debian container on your network, installs OllyPXE in it and prints the
# address to open. With no options it picks sensible defaults, so just run it.
#
#   create-lxc.sh [options]
#
#   --ctid N              container ID (default: next free)
#   --hostname NAME       container name (default: olly-pxe)
#   --storage NAME        storage for the container disk (default: local-lvm if present, else local)
#   --template-storage N  storage that holds templates (default: local)
#   --disk GB             disk size; ISOs live here, so leave room (default: 32)
#   --memory MB           memory (default: 1024)
#   --cores N             CPU cores (default: 2)
#   --bridge NAME         network bridge (default: vmbr0)
#   --ip dhcp|CIDR        address, e.g. 192.168.1.50/24 (default: dhcp)
#   --gateway IP          gateway, needed with a fixed --ip
#   --installer FILE      use this local install.sh instead of downloading the released one
#   --dry-run             show what would be done without changing anything
#   -h, --help            this text
set -euo pipefail

CTID="" HOSTNAME_CT=olly-pxe STORAGE="" TEMPLATE_STORAGE=local DISK=32 MEMORY=1024 CORES=2
BRIDGE=vmbr0 IP=dhcp GATEWAY="" INSTALLER="" DRY=0
REPO="${OLLY_PXE_REPO:-daniellog/OllyPXE}"
INSTALLER_URL="https://github.com/$REPO/releases/latest/download/install.sh"

say() { printf '\033[1;36m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mError:\033[0m %s\n' "$*" >&2; exit 1; }
usage() { sed -n '2,/^set -euo/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//'; }
run() {
    if [ "$DRY" -eq 1 ]; then printf '  [dry-run]'; printf ' %q' "$@"; printf '\n'; else "$@"; fi
}

while [ $# -gt 0 ]; do
    case "$1" in
        --ctid) CTID="${2:?--ctid needs a value}"; shift 2 ;;
        --hostname) HOSTNAME_CT="${2:?--hostname needs a value}"; shift 2 ;;
        --storage) STORAGE="${2:?--storage needs a value}"; shift 2 ;;
        --template-storage) TEMPLATE_STORAGE="${2:?--template-storage needs a value}"; shift 2 ;;
        --disk) DISK="${2:?--disk needs a value}"; shift 2 ;;
        --memory) MEMORY="${2:?--memory needs a value}"; shift 2 ;;
        --cores) CORES="${2:?--cores needs a value}"; shift 2 ;;
        --bridge) BRIDGE="${2:?--bridge needs a value}"; shift 2 ;;
        --ip) IP="${2:?--ip needs a value}"; shift 2 ;;
        --gateway) GATEWAY="${2:?--gateway needs a value}"; shift 2 ;;
        --installer) INSTALLER="${2:?--installer needs a file}"; shift 2 ;;
        --dry-run) DRY=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) die "Unknown option: $1 (try --help)" ;;
    esac
done

case "$DISK$MEMORY$CORES" in *[!0-9]*) die "--disk, --memory and --cores must be numbers" ;; esac
case "$HOSTNAME_CT" in *[!a-zA-Z0-9-]*|"") die "--hostname may only contain letters, numbers and hyphens" ;; esac
if [ "$IP" != dhcp ] && [ -z "$GATEWAY" ]; then die "A fixed --ip needs --gateway too"; fi
if [ -n "$INSTALLER" ] && [ ! -f "$INSTALLER" ]; then die "Installer file not found: $INSTALLER"; fi

if [ "$DRY" -eq 0 ]; then
    [ "$(id -u)" -eq 0 ] || die "Run this as root on the Proxmox host"
    for tool in pct pveam pvesh; do
        command -v "$tool" >/dev/null || die "$tool not found: this must run on a Proxmox VE host"
    done
    [ -n "$CTID" ] || CTID="$(pvesh get /cluster/nextid)"
    if [ -z "$STORAGE" ]; then
        if pvesm status 2>/dev/null | awk 'NR>1 {print $1}' | grep -qx local-lvm; then STORAGE=local-lvm; else STORAGE=local; fi
    fi
    if pct status "$CTID" >/dev/null 2>&1; then die "Container $CTID already exists; choose another with --ctid"; fi
else
    : "${CTID:=<next free ID>}" "${STORAGE:=local-lvm}"
fi

say "Finding a Debian 12 template"
run pveam update
if [ "$DRY" -eq 1 ]; then
    TEMPLATE="debian-12-standard_<latest>_amd64.tar.zst"
else
    TEMPLATE="$(pveam available --section system | awk '/debian-12-standard/ {print $2}' | sort -V | tail -1)"
    [ -n "$TEMPLATE" ] || die "No Debian 12 template is available from this Proxmox host"
fi
if [ "$DRY" -eq 1 ] || ! pveam list "$TEMPLATE_STORAGE" | grep -q "$TEMPLATE"; then
    run pveam download "$TEMPLATE_STORAGE" "$TEMPLATE"
fi

NET="name=eth0,bridge=$BRIDGE,ip=$IP,firewall=0"
if [ -n "$GATEWAY" ]; then NET="$NET,gw=$GATEWAY"; fi

say "Creating container $CTID ($HOSTNAME_CT)"
run pct create "$CTID" "$TEMPLATE_STORAGE:vztmpl/$TEMPLATE" \
    --hostname "$HOSTNAME_CT" --ostype debian --unprivileged 1 \
    --cores "$CORES" --memory "$MEMORY" --swap 256 \
    --rootfs "$STORAGE:$DISK" --net0 "$NET" \
    --onboot 1 --tags olly-pxe
run pct start "$CTID"

if [ "$DRY" -eq 0 ]; then
    say "Waiting for the container's network"
    for _ in $(seq 1 60); do
        if pct exec "$CTID" -- getent hosts deb.debian.org >/dev/null 2>&1; then break; fi
        sleep 1
    done
    pct exec "$CTID" -- getent hosts deb.debian.org >/dev/null 2>&1 || die "The container has no network. Check --bridge, --ip and --gateway, then remove it with: pct destroy $CTID"
fi

say "Installing OllyPXE inside the container"
run pct exec "$CTID" -- bash -c 'apt-get update -qq && apt-get install -y -qq --no-install-recommends curl ca-certificates >/dev/null'
if [ -n "$INSTALLER" ]; then
    run pct push "$CTID" "$INSTALLER" /root/install.sh
    run pct exec "$CTID" -- env "OLLY_PXE_REPO=$REPO" bash /root/install.sh
else
    run pct exec "$CTID" -- bash -c "curl -fsSL '$INSTALLER_URL' | OLLY_PXE_REPO='$REPO' bash"
fi

if [ "$DRY" -eq 0 ]; then
    address="$(pct exec "$CTID" -- hostname -I | awk '{print $1}')"
    say "Done. Open http://$address:16001/ in your browser. The setup code was printed above; to see it again run:"
    echo "  pct exec $CTID -- cat /var/lib/olly-pxe/first-run-code"
fi
