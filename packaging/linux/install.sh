#!/usr/bin/env bash
# OllyPXE installer for Debian, Ubuntu and Proxmox containers (anything apt-based).
#
#   curl -fsSL https://github.com/daniellog/OllyPXE/releases/latest/download/install.sh | sudo bash
#
# Installs OllyPXE as a systemd service, with its boot files and the helpers it needs (dnsmasq, Samba, 7-Zip,
# wimlib). Run it again to upgrade; your settings, boot menu and ISOs are kept.
#
#   install.sh [--docker] [--uninstall [--purge]] [--help]
#
#   --docker     run the container image with Docker instead of installing natively
#   --uninstall  remove the service and program files (data is kept unless --purge is also given)
#
# Settings (environment variables):
#   OLLY_PXE_VERSION       release to install, e.g. v1.2.0 (default: latest)
#   OLLY_PXE_REPO          GitHub repository to download from (default: daniellog/OllyPXE)
#   OLLY_PXE_ISO_DIR       where ISOs are kept (default: /srv/olly-pxe/isos)
#   OLLY_PXE_SRC           install from this checkout instead of downloading (development / offline)
#   OLLY_PXE_BOOT_FILES    with OLLY_PXE_SRC: a folder holding tftp/ and assets/ boot files to bundle
set -euo pipefail

REPO="${OLLY_PXE_REPO:-daniellog/OllyPXE}"
VERSION="${OLLY_PXE_VERSION:-latest}"
APP_DIR=/opt/olly-pxe
DATA_DIR=/var/lib/olly-pxe
ISO_DIR="${OLLY_PXE_ISO_DIR:-/srv/olly-pxe/isos}"
DEFAULTS_DIR=/usr/share/olly-pxe/defaults
ENV_DIR=/etc/olly-pxe
ENV_FILE="$ENV_DIR/olly-pxe.env"
UNIT=/etc/systemd/system/olly-pxe.service
PACKAGES=(python3 p7zip-full wimtools dnsmasq samba util-linux curl ca-certificates)

say() { printf '\033[1;36m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mError:\033[0m %s\n' "$*" >&2; exit 1; }
usage() { sed -n '2,/^set -euo/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//'; }
have_systemd() { [ -d /run/systemd/system ]; }

if [ "$VERSION" = latest ]; then
    BASE="https://github.com/$REPO/releases/latest/download"
else
    BASE="https://github.com/$REPO/releases/download/$VERSION"
fi

mode=install purge=0
for arg in "$@"; do
    case "$arg" in
        --docker) mode=docker ;;
        --uninstall) mode=uninstall ;;
        --purge) purge=1 ;;
        -h|--help) usage; exit 0 ;;
        *) die "Unknown option: $arg (try --help)" ;;
    esac
done

[ "$(id -u)" -eq 0 ] || die "Please run as root, for example: curl -fsSL ... | sudo bash"

tmp="$(mktemp -d)"
cleanup() {
    # Never leave the temporary "do not start services" policy behind, even if the install fails part way.
    if [ -e /usr/sbin/policy-rc.d.olly ]; then rm -f /usr/sbin/policy-rc.d /usr/sbin/policy-rc.d.olly; fi
    rm -rf "$tmp"
}
trap cleanup EXIT

# Download a release file and check it against the release's SHA256SUMS before using it.
fetch() {
    local name="$1" dest="$2"
    if [ ! -f "$tmp/SHA256SUMS" ]; then
        curl -fsSL "$BASE/SHA256SUMS" -o "$tmp/SHA256SUMS" || die "Could not download $BASE/SHA256SUMS"
    fi
    curl -fsSL "$BASE/$name" -o "$dest" || die "Could not download $BASE/$name"
    local expected actual
    expected="$(awk -v n="$name" '$2 == n || $2 == "*" n {print $1}' "$tmp/SHA256SUMS")"
    actual="$(sha256sum "$dest" | awk '{print $1}')"
    [ -n "$expected" ] && [ "$expected" = "$actual" ] || die "Checksum mismatch for $name; refusing to install it"
}

host_address() { hostname -I 2>/dev/null | awk '{print $1}'; }

uninstall() {
    say "Removing the OllyPXE service and program files"
    if have_systemd; then
        systemctl disable --now olly-pxe 2>/dev/null || true
    fi
    rm -f "$UNIT"
    if have_systemd; then systemctl daemon-reload; fi
    rm -rf "$APP_DIR" "$DEFAULTS_DIR"
    if [ "$purge" -eq 1 ]; then
        say "Purging settings and data in $DATA_DIR and $ENV_DIR (ISOs in $ISO_DIR are left alone)"
        rm -rf "$DATA_DIR" "$ENV_DIR"
    else
        say "Your data ($DATA_DIR), settings ($ENV_DIR) and ISOs ($ISO_DIR) were kept"
    fi
}

install_docker() {
    command -v docker >/dev/null || die "Docker is not installed. Install it from https://docs.docker.com/engine/install/ and run this again."
    docker compose version >/dev/null 2>&1 || die "The Docker Compose plugin is missing (https://docs.docker.com/compose/install/)."
    mkdir -p "$APP_DIR"
    if [ -n "${OLLY_PXE_SRC:-}" ]; then
        cp "$OLLY_PXE_SRC/docker-compose.yml" "$APP_DIR/docker-compose.yml"
    else
        fetch docker-compose.yml "$APP_DIR/docker-compose.yml"
    fi
    say "Starting OllyPXE with Docker"
    docker compose -f "$APP_DIR/docker-compose.yml" up -d
    say "Open http://$(host_address):16001/ and enter the setup code from:  docker logs olly-pxe 2>&1 | grep 'Setup code'"
}

install_packages() {
    command -v apt-get >/dev/null || die "This installer supports Debian, Ubuntu and Proxmox containers. On other systems use: install.sh --docker"
    local fresh=() pkg
    for pkg in dnsmasq samba; do
        dpkg -s "$pkg" >/dev/null 2>&1 || fresh+=("$pkg")
    done
    say "Installing required packages"
    # Packages must not start their own dnsmasq/smbd: OllyPXE runs and supervises its own copies.
    if [ ! -e /usr/sbin/policy-rc.d ]; then
        printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d
        chmod 755 /usr/sbin/policy-rc.d
        touch /usr/sbin/policy-rc.d.olly
    fi
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    apt-get install -y -qq --no-install-recommends "${PACKAGES[@]}" >/dev/null
    if [ -e /usr/sbin/policy-rc.d.olly ]; then
        rm -f /usr/sbin/policy-rc.d /usr/sbin/policy-rc.d.olly
    fi
    if have_systemd && [ "${#fresh[@]}" -gt 0 ]; then
        # Only silence services this installer brought in; a dnsmasq or Samba you already ran is left alone.
        for pkg in "${fresh[@]}"; do
            case "$pkg" in
                dnsmasq) systemctl disable --now dnsmasq 2>/dev/null || true ;;
                samba) systemctl disable --now smbd nmbd samba-ad-dc 2>/dev/null || true ;;
            esac
        done
    fi
}

install_files() {
    say "Installing OllyPXE to $APP_DIR"
    rm -rf "$APP_DIR" "$DEFAULTS_DIR"
    mkdir -p "$APP_DIR" "$DEFAULTS_DIR" "$DATA_DIR" "$ISO_DIR" "$ENV_DIR"
    if [ -n "${OLLY_PXE_SRC:-}" ]; then
        cp -R "$OLLY_PXE_SRC/olly_pxe.py" "$OLLY_PXE_SRC/ollypxe" "$OLLY_PXE_SRC/config" "$OLLY_PXE_SRC/assets" "$APP_DIR/"
        cp "$OLLY_PXE_SRC/VERSION" "$APP_DIR/"
        cp "$OLLY_PXE_SRC/LICENSE" "$OLLY_PXE_SRC/NOTICE" "$OLLY_PXE_SRC/THIRD_PARTY_NOTICES.md" "$APP_DIR/"
        rm -rf "$APP_DIR/assets/olly"
        if [ -n "${OLLY_PXE_BOOT_FILES:-}" ]; then cp -R "$OLLY_PXE_BOOT_FILES"/. "$DEFAULTS_DIR/"; fi
    else
        fetch olly-pxe.tar.gz "$tmp/olly-pxe.tar.gz"
        tar -xzf "$tmp/olly-pxe.tar.gz" -C "$APP_DIR"
        fetch olly-pxe-boot-files.tar.gz "$tmp/boot-files.tar.gz"
        tar -xzf "$tmp/boot-files.tar.gz" -C "$DEFAULTS_DIR"
    fi
    find "$APP_DIR" -name __pycache__ -prune -exec rm -rf {} +
    if [ ! -f "$DEFAULTS_DIR/tftp/ipxe.efi" ]; then
        say "Note: no bundled boot files found; copy undionly.kpxe and ipxe.efi into $DATA_DIR/tftp yourself"
    fi
    if [ ! -f "$ENV_FILE" ]; then
        cat > "$ENV_FILE" <<'EOF'
# OllyPXE settings. After editing, apply them with:  systemctl restart olly-pxe
#
# Address clients use to reach this machine (default: detected automatically).
#OLLY_PXE_HOST=192.168.1.50
#
# Let OllyPXE answer PXE clients alongside your router's DHCP server, so the router needs no changes.
#OLLY_PXE_PROXY_DHCP=on
#
# Turn the built-in TFTP or Windows file share off (on / off / auto).
#OLLY_PXE_TFTP=auto
#OLLY_PXE_SMB=auto
EOF
    fi
}

install_service() {
    cat > "$UNIT" <<EOF
[Unit]
Description=OllyPXE network boot server
After=network-online.target
Wants=network-online.target

[Service]
Environment=OLLY_PXE_ROOT=$DATA_DIR
Environment=OLLY_PXE_ISO_DIR=$ISO_DIR
Environment=OLLY_PXE_DEFAULTS_DIR=$DEFAULTS_DIR
Environment=OLLY_PXE_RUN_DIR=/run/olly-pxe
Environment=PYTHONUNBUFFERED=1
EnvironmentFile=-$ENV_FILE
ExecStart=/usr/bin/python3 $APP_DIR/olly_pxe.py
RuntimeDirectory=olly-pxe
KillMode=control-group
Restart=on-failure
RestartSec=5
NoNewPrivileges=yes
PrivateTmp=yes
ProtectHome=yes
ProtectKernelModules=yes
ProtectControlGroups=yes

[Install]
WantedBy=multi-user.target
EOF
    if ! have_systemd; then
        say "systemd is not running here, so the service was not started. Run it by hand with:"
        echo "  OLLY_PXE_ROOT=$DATA_DIR OLLY_PXE_ISO_DIR=$ISO_DIR OLLY_PXE_DEFAULTS_DIR=$DEFAULTS_DIR python3 $APP_DIR/olly_pxe.py"
        return
    fi
    systemctl daemon-reload
    systemctl enable olly-pxe >/dev/null 2>&1
    systemctl restart olly-pxe
    say "Waiting for OllyPXE to start"
    for _ in $(seq 1 30); do
        if curl -fsS "http://127.0.0.1:16001/healthz" >/dev/null 2>&1; then
            say "OllyPXE is running."
            echo
            echo "  Open:        http://$(host_address):16001/"
            if [ -f "$DATA_DIR/first-run-code" ]; then echo "  Setup code:  $(cat "$DATA_DIR/first-run-code")"; fi
            echo
            echo "  Put ISOs in $ISO_DIR, or upload them in the web page."
            return
        fi
        sleep 1
    done
    die "OllyPXE did not start. See: journalctl -u olly-pxe -n 50"
}

case "$mode" in
    uninstall) uninstall ;;
    docker) install_docker ;;
    install) install_packages; install_files; install_service ;;
esac
