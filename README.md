<p align="center">
  <img src="assets/banner.png" alt="OllyPXE Banner" width="100%">
</p>

# OllyPXE

OllyPXE is a self-hosted network boot manager and web management portal. Drop ISO images into a directory and boot them over the network on both UEFI and legacy BIOS machines, using standard open-source netboot components (iPXE, dnsmasq, Samba) and each distribution's own netboot hooks, with no proprietary drivers or kernel patches.

Drop raw ISOs into your storage directory (`/mnt/isos`), and OllyPXE automatically inspects OS metadata, assigns the optimal boot adapter (Casper CIFS, Dracut CIFS, Archiso HTTP, Debian loop-mount hook, or Windows wimboot), generates graphical 1080p iPXE menus, and boots clients across HTTP, TFTP, and SMB.

The application engine is implemented entirely in the Python standard library—zero third-party `pip` dependencies—shipped as a single container (or a systemd service) that includes the web UI, the boot files, TFTP and the Windows file share, so there is nothing to assemble.

**Contents**

<!-- toc -->
- [Install](#install)
  - [Quick start with Docker](#quick-start-with-docker)
- [Architecture & Boot Flow](#architecture--boot-flow)
  - [Stage Breakdown](#stage-breakdown)
- [Key Features](#key-features)
- [ISO Boot Adapters & Distro Support](#iso-boot-adapters--distro-support)
- [Directory Structure & State Persistence](#directory-structure--state-persistence)
  - [Host Mounts](#host-mounts)
- [Test ISO](#test-iso)
- [Windows Driver Injection Architecture](#windows-driver-injection-architecture)
- [Configuration Reference](#configuration-reference)
  - [Boot Menu & Display Settings](#boot-menu--display-settings)
- [Telling computers where to boot](#telling-computers-where-to-boot)
  - [Option A: let OllyPXE do it (proxy DHCP)](#option-a-let-ollypxe-do-it-proxy-dhcp)
  - [Option B: set your router's boot options](#option-b-set-your-routers-boot-options)
- [Building the boot files yourself](#building-the-boot-files-yourself)
- [Security Model](#security-model)
- [Testing & Verification](#testing--verification)
  - [Security & Quality Scanning](#security--quality-scanning)
- [Versioning and releases](#versioning-and-releases)
- [Contributing](#contributing)
- [License](#license)
- [In memory of Olly](#in-memory-of-olly)
<!-- tocstop -->

---

## Install

Choose what you have. Every route ends the same way: open the web page, enter the one-time **setup code** shown in the log, create your account, then follow **Network setup**, which checks everything and tells you what is left to do.

| You have | Install | Guide |
| :--- | :--- | :--- |
| **Proxmox VE** | One command in the Proxmox shell creates a container | [Proxmox](docs/install/proxmox.md) |
| **Unraid** | Docker template with its own IP address | [Unraid](docs/install/unraid.md) |
| **Portainer** | App template or paste a stack | [Portainer](docs/install/portainer.md) |
| **Docker on Linux** | Three commands (below) | [Docker](docs/install/docker.md) |
| **Debian, Ubuntu, Raspberry Pi OS** | One command installs a systemd service | [Linux](docs/install/linux.md) |
| **A Windows PC** | A small Linux virtual machine with a bridged network | [Windows](docs/install/windows.md) |

### Quick start with Docker

```bash
mkdir olly-pxe && cd olly-pxe
curl -fsSLO https://github.com/daniellog/OllyPXE/releases/latest/download/docker-compose.yml
docker compose up -d
docker compose logs olly-pxe | grep "Setup code"
```

Open `http://<this machine>:16001/`, enter the code and create your account. Then tell your network where to boot: see [Telling computers where to boot](#telling-computers-where-to-boot). If something does not work, see [Troubleshooting](docs/troubleshooting.md).

> Network booting needs the server to sit directly on your network, so install it on a Linux machine, a Proxmox/Unraid host or a Linux VM. Docker Desktop on Windows or macOS cannot do this.

Tagged releases publish `ghcr.io/daniellog/ollypxe:latest` (and version tags). Pushes to `main` also publish an `edge` image and `sha-<short>` tags for testing the latest commit; pull requests build the image without pushing it.

---

## Architecture & Boot Flow

```
                      +─────────────────────────────────────────+
                      |   Your DHCP server (or OllyPXE proxy DHCP)  |
                      |   Provides IP + next-server + bootfile   |
                      +────────────────────┬────────────────────+
                                           │
                           1. DHCP Lease   │ (Option 66/67)
                                           ▼
+────────────────────────────────────────────────────────────────────────────────────────+
| Client Machine (BIOS / UEFI)                                                           |
+────────────────────────────────────────────────────────────────────────────────────────+
         │                                    │                                  │
         │ 2. TFTP (:69/udp)                  │ 3. HTTP (:16001/tcp)             │ 4. SMB (:445/tcp)
         ▼                                    ▼                                  ▼
+─────────────────+                  +──────────────────+               +────────────────+
| TFTP            |                  | HTTP             |               | SMB            |
| (dnsmasq)       |                  | (Python Manager) |               | (Samba smbd)   |
| Serves:         |                  | Serves:          |               | Serves:        |
| - undionly.kpxe |                  | - boot.ipxe      |               | - Windows media|
| - ipxe.efi      |                  | - Menus & Assets |               |   for WinPE    |
| (with embedded  |                  | - Kernels/Initrd |               |   setup.exe    |
|  chain script)  |                  | - ISOs (sanboot) |               |                |
|                 |                  | - Admin Web UI   |               |                |
+─────────────────+                  +──────────────────+               +────────────────+
```

All three servers run inside the one OllyPXE container (or systemd service) by default.

### Stage Breakdown

| Stage | Protocol | Endpoint | Description |
| :--- | :--- | :--- | :--- |
| **1. DHCP Discovery** | UDP:67/68 (+4011) | Your DHCP server, or OllyPXE's proxy DHCP | Client receives an IP address from your router and the boot server and file either from the router (`Option 66`/`67`) or from OllyPXE's proxy DHCP answer. |
| **2. iPXE Bootstrap** | TFTP:69 | TFTP (`dnsmasq`) | Transfers `ipxe.efi` (UEFI) or `undionly.kpxe` (BIOS). The binaries embed `ipxe/embed.ipxe`, which runs `dhcp` and chains `http://<server>:16001/boot.ipxe` (the proxy-DHCP server if there is one, otherwise `next-server`). |
| **3. Menu & Assets** | HTTP:16001 | HTTP (Python core) | Loads graphical console background, menu definitions, kernels, and initial ramdisks. |
| **4. Media Transport** | HTTP / SMB | HTTP / SMB | Linux distros fetch rootfs/squashfs via HTTP or CIFS; Windows WinPE maps SMB guest share to launch `setup.exe`. |

---

## Key Features

- **Graphical iPXE Console**: Full 1080p GOP framebuffer menu for UEFI clients, 1024x768 low-resolution option, and text-mode fallback for legacy BIOS.
- **Deep ISO Introspection**: Scans ISO metadata using `7z` to extract release information (`.disk/info`, `os-release`, `.treeinfo`, El Torito catalogs, Windows WIM XML).
- **Native Boot Adapters**: Custom, rock-solid boot flows for Ubuntu Casper, Linux Mint, Debian Netinst, Fedora/Bazzite Dracut, Archiso/CachyOS, Proxmox VE/PBS, Clonezilla Live, and Windows Setup.
- **Universal HTTP `sanboot` Fallback**: Direct HTTP block-device emulation for any bootable ISO without requiring manual extraction.
- **Windows Driver Injection**: Automatic extraction of VirtIO storage/NIC drivers and custom `.zip` driver package integration into `boot.wim`.
- **Pure Python Standard Library**: No external `pip` dependencies; fast container startup, zero dependency drift, and minimal footprint.
- **Asynchronous Task Queue**: Background daemon threads with non-blocking execution for scanning, downloading, deploying, and deleting large ISOs.
- **Production-Grade Security**: `scrypt` password hashing, per-IP login throttling (HTTP 429), live-revalidated sessions, a strict Content Security Policy, CSRF tokens, reverse-proxy header verification, strict filename sanitization, path traversal containment, SSRF prevention, and a hardened container (see [Security Model](#security-model)).
- **Client Boot Milestone Tracking**: Persistent SQLite auditing of client boot requests (`/boot.ipxe`, kernel fetches, and sanboot transfers) viewable via UI and `/api/boots`.
- **Remote Netconsole Telemetry**: Dedicated Archiso boot presets for AMD APU (`amdgpu.sg_display=0`) and NVIDIA hybrid graphics, paired with a built-in UDP 6666 `netconsole` receiver and `/api/boots/logs` API for real-time kernel printk capture before userspace boots.
- **Test An ISO In A Virtual Machine**: pick an ISO and press Run. OllyPXE starts a disposable QEMU virtual machine on the server, network boots the ISO exactly as a real computer would, and gives you its screen, keyboard and mouse in the web page, with a checklist of what the machine fetched (see [docs/test-iso.md](docs/test-iso.md)).
- **Automated Boot Tests**: a simulated iPXE client covers every boot adapter on legacy BIOS and UEFI, and QEMU tests boot real virtual machines through the full chain on both firmware types (see [tests/README.md](tests/README.md)). CI runs both on every push.

---

## ISO Boot Adapters & Distro Support

OllyPXE analyzes the internal layout of scanned ISOs and assigns the optimal native boot adapter:

| Adapter | Target Systems | Boot Mechanism | Status |
| :--- | :--- | :--- | :--- |
| **`archiso-nbd`** | CachyOS, Arch Linux (what a freshly scanned Arch-based ISO gets) | Zero-extraction boot: iPXE chains `grub.efi`, which loop-mounts the ISO over HTTP. **UEFI only**: on legacy BIOS the client is told so and returned to the menu. Needs `grub.efi` in `<data dir>/assets/`. | **Verified** |
| **`archiso`** | Arch-based ISOs deployed with extracted files | HTTP netboot passing `BOOTIF` for DHCP autoconfiguration, mounting `airootfs.sfs` over HTTP. Works on BIOS and UEFI. Includes hybrid GPU presets (AMD APU `amdgpu.sg_display=0`, NVIDIA hybrid) and netconsole logging. | **Verified** |
| **`linux-casper`** | Ubuntu Desktop and Server 24.04 (Subiquity), Linux Mint 22.x | Boots kernel/initrd over HTTP with a dynamic Casper CIFS loop-mount hook (`casper-cifs-hook.cpio`), avoiding tmpfs RAM exhaustion. | **Verified** |
| **`dracut-cifs`** | Fedora Workstation 44, Bazzite | Dracut rootfs mounting over CIFS SMB share with LiveOS squashfs (`boot/x86_64/loader/linux` and `liveos/squashfs.img`). | **Verified** |
| **`debian-installer`** | Debian Netinst (12 / 13) | Chains debian-installer kernel/initrd with loop-mount CPIO hook (`usr/lib/debian-installer-startup.d/S05mount-iso` and `loop.ko`) preserving merged `/usr`, passing `cdrom-detect`. | **Verified** |
| **`windows`** | Windows 10, 11, Server | Boots `wimboot` (supply it in `<data dir>/assets/`), optionally injects VirtIO drivers into `boot.wim`, mounts the SMB share, and launches `setup.exe` unattended. | **Verified** |
| **`pve-native`** | Proxmox VE 7.x / 8.x / 9.x | Injects ISO directly into RAM disk (`/proxmox.iso`) alongside kernel and initrd. Requires >= 8192 MB VM RAM under UEFI. | **Verified** |
| **`pbs-native`** | Proxmox Backup Server | Native RAM disk injection with PBS root installation arguments. | **Verified** |
| **`clonezilla-live`**| Clonezilla Live | Extracts kernel/initrd; passes HTTP URL for `filesystem.squashfs` fetch with `toram`. | **Verified** |
| **`generic-iso`** | Any El Torito bootable ISO | Emulates CD-ROM drive directly across HTTP via iPXE `sanboot`. | Supported |

**Verified** means the maintainers booted it to its installer or live environment on a real virtual machine; **Supported** means it follows a generic path that is covered by the automated tests but not booted per distribution.

---

## Directory Structure & State Persistence

State is kept outside the container (Docker volumes by default) across upgrades and rebuilds.

```
olly-pxe/
├── olly_pxe.py              # Entry point (HTTP server, netconsole listener, catalog refresh)
├── ollypxe/                 # Application package (standard library only)
│   ├── adapters.py          # iPXE/GRUB script templates, WinPE startup script, loopback initrd hooks
│   ├── config.py            # Advertised host/port shared by all modules
│   ├── db.py                # SQLite schema, user auth, first-run setup, sessions, boot logging
│   ├── diagnostics.py       # Self-checks behind the Network setup page
│   ├── detector.py          # ISO format introspection, WIM inspection, metadata
│   ├── menu.py              # /boot.ipxe menu generator
│   ├── boottest.py          # Test ISO: one-shot client matching, the boot check, console access
│   ├── vmprovider.py        # Where the machine comes from: a QEMU virtual machine created here (or a manual one for scripts)
│   ├── services.py          # Starts and supervises the built-in TFTP/proxy-DHCP (dnsmasq) and SMB (smbd)
│   ├── server.py            # HTTP request router (route tables), BaseHTTPRequestHandler, log streaming
│   ├── tasks.py             # Background task runner, deploy workers, catalog management
│   ├── util.py              # Safe filesystem helpers, subprocess runners
│   └── web/                 # Frontend: templates, static JS/CSS (served from /ui/app.js), dashboard renderer
├── assets/                  # Logo, banner, favicon/touch icon, iPXE menu backgrounds, grub.efi (+ SHA256SUMS), the tribute photo
├── config/                  # Daemon configuration baked into the image
│   ├── dnsmasq-pxe.conf     # TFTP-only dnsmasq configuration
│   └── smb-pxe.conf         # Windows WinPE guest Samba configuration
├── docs/                    # Install guides per platform, boot tests, troubleshooting
├── packaging/               # Installers and templates: linux/install.sh, proxmox/create-lxc.sh, unraid/, portainer/
├── ipxe/                    # First-stage bootloader build (compiled into the image by the Dockerfile)
│   ├── build-ipxe.sh        # Builds undionly.kpxe / ipxe.efi / snponly.efi into build/
│   ├── embed.ipxe           # Script embedded in the binaries: dhcp, then chain /boot.ipxe
│   └── patches/             # iPXE source patches applied by the build
├── build/                   # (generated, gitignored) compiled iPXE binaries
├── scripts/                 # Developer and operator tools (not part of the image)
│   ├── generate_menu_png.py # Regenerates assets/menu*.png (needs Pillow)
│   ├── generate_favicon.py  # Regenerates the favicon/touch icon from assets/logo.png (needs Pillow)
│   └── update_toc.py        # Regenerates (or checks) the tables of contents in the Markdown docs
├── tests/                   # Test suite; see tests/README.md
│   └── e2e/                 # QEMU boots of real BIOS and UEFI virtual machines
├── .github/workflows/       # CI
├── Dockerfile               # One image: builds iPXE, bundles wimboot, runs everything
├── docker-compose.yml       # The default install: one host-network container, no configuration needed
├── docker-compose.split.yml # Advanced: web page, TFTP and SMB as three containers
├── docker-compose.vmtest.yml # Add-on: QEMU, UEFI firmware and OCR so the Test ISO page can create virtual machines
├── docker-compose.split.vmtest.yml # The same add-on for the split layout
├── .env.example             # Settings template for the split layout (the default compose needs no .env)
├── pyproject.toml           # Ruff configuration
├── README.md
├── AGENTS.md                # Instructions for automation agents (tests/AGENTS.md covers tests)
├── LICENSE                  # Apache License 2.0
├── NOTICE                   # Attribution notices, including the dedication to Olly
└── THIRD_PARTY_NOTICES.md   # Third-party components and their licenses
```


### Host Mounts

| Host Mount Path | Container Mount Path | Contents |
| :--- | :--- | :--- |
| Volume `olly-data` (split layout: `${OLLY_PXE_DATA_DIR}`) | `/var/lib/olly-pxe` | Profiles, local database, extracted kernels, initrds, injected `boot.wim`, TFTP binaries, wimboot |
| Volume `olly-isos` (split layout: `${OLLY_PXE_ISO_DIR_HOST}`) | `/mnt/isos` | Raw ISO files managed via the Web UI |
| `${OLLY_DOCKER_LOG_DIR}` (split layout, opt-in, default `/var/empty`) | `/docker-logs:ro` | Docker container logs for Web UI service log streaming; exposes every container's logs to the pxe service, so enable deliberately |

The container copies its bundled boot files (`undionly.kpxe`, `ipxe.efi`, `snponly.efi`, `wimboot`, `grub.efi`) into the data directory the first time it starts and never overwrites a file that is already there, so a binary you built yourself is kept.

---

## Test ISO

The **Test ISO** page runs an ISO in a disposable virtual machine on the server: choose the ISO, press **Run**, and use the machine's screen, keyboard and mouse in your browser. Only that machine skips the boot menu, it boots the same files your real computers do, and a checklist shows how far it got. The Docker add-on `docker-compose.vmtest.yml` includes QEMU, UEFI firmware and OCR. Full guide: [docs/test-iso.md](docs/test-iso.md).

---

## Windows Driver Injection Architecture

Windows PE requires network and disk drivers to reach the SMB installation share and discover NVMe/VirtIO storage controllers:

1. **Driver Packaging**: Place `.zip` archives containing `.inf`, `.sys`, and `.cat` files in the driver repository, or trigger VirtIO auto-extraction from `virtio-win.iso`.
2. **Import Hook**: Enabling driver injection unpacks `boot.wim` using `wimlib-imagex`, commits driver packages into all WinPE image indexes, and embeds an updated `startup.bat`.
3. **SMB Permissions**: Samba is configured with `acl allow execute always = yes` under `[isos]`. This allows WinPE `CreateProcess` to execute `setup.exe` directly from read-only `0644` media files without access denials.

**Prerequisite**: download [`wimboot`](https://github.com/ipxe/wimboot/releases/latest) and place it in `<data dir>/assets/wimboot`. (The UEFI Arch/CachyOS entry likewise needs `grub.efi` from this repository's `assets/` copied to `<data dir>/assets/grub.efi`.)

---

## Configuration Reference

Every setting is optional. With Docker, put them in a `.env` file next to `docker-compose.yml`; for a native install, in `/etc/olly-pxe/olly-pxe.env`.

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `OLLY_PXE_HOST` | *(detected)* | Name or IP your PXE clients use to reach the server (e.g. `192.0.2.10`). Detected automatically on a host or with host networking; **Network setup** flags a guess that looks like a container address. |
| `OLLY_PXE_PROXY_DHCP` | `off` | `on` makes OllyPXE answer PXE clients next to your router's DHCP server (see [Telling computers where to boot](#telling-computers-where-to-boot)). |
| `OLLY_PXE_TFTP` | `auto` | `on`, `off` or `auto`: run the built-in TFTP server. `auto` skips it if UDP 69 is already in use. |
| `OLLY_PXE_SMB` | `auto` | `on`, `off` or `auto`: run the built-in Windows file share. `auto` skips it if TCP 445 is already in use. |
| `OLLY_PXE_INTERFACE` | *(all)* | Serve TFTP/proxy DHCP only on this network interface. |
| `OLLY_PXE_IMAGE` | `ghcr.io/daniellog/ollypxe:latest` | Image used by `docker-compose.yml`. |
| `OLLY_PXE_PORT` | `16001` | External HTTP service port. |
| `OLLY_PXE_NETCONSOLE_PORT` | `6666` | UDP port for incoming client kernel `netconsole` datagrams. |
| `OLLY_PXE_USER` | `admin` | Bootstrap administrator username (only used with `OLLY_PXE_PASSWORD`). |
| `OLLY_PXE_PASSWORD` | *(empty)* | Optional bootstrap administrator password for unattended installs. Leave it unset to use the first-run setup screen instead. |
| `OLLY_PXE_DATA_DIR` | `/var/lib/olly-pxe` | Split layout only: host path for extracted media, configs, databases, and TFTP root. |
| `OLLY_PXE_ISO_DIR_HOST` | `/mnt/isos` | Split layout only: host storage directory for ISO images. |
| `OLLY_PXE_TRUSTED_PROXIES` | *(empty)* | Comma-separated reverse proxy IPs trusted to provide `X-Forwarded-For` and `X-Forwarded-Proto`. Nothing is trusted unless set. |
| `OLLY_PXE_OIDC_ISSUER` | *(unset)* | OIDC issuer URL (for example `https://id.example.com/application/o/ollypxe/`). When empty, single sign-on is disabled. |
| `OLLY_PXE_OIDC_CLIENT_ID` | *(unset)* | OIDC client ID. Required together with the issuer URL to enable single sign-on. |
| `OLLY_PXE_OIDC_CLIENT_SECRET` | *(unset)* | OIDC client secret (sent with HTTP Basic on the token request). Leave empty for public PKCE clients. |
| `OLLY_PXE_OIDC_SCOPES` | `openid profile email` | Space-separated OIDC scopes requested at sign-in. |
| `OLLY_PXE_OIDC_ADMIN_GROUP` | *(unset)* | Group name or claim value that grants the `admin` role. Sign-ins in this group become administrators; others get read-only accounts. |
| `OLLY_DOCKER_LOG_DIR` | `/var/empty` | Set to `/var/lib/docker/containers` to enable UI log streaming (opt-in; see Host Mounts). |
| `OLLY_PXE_SMB_BIND` | `0.0.0.0` | Split layout only: host address the SMB shares (139/445) are published on; Samba also only answers private networks (`hosts allow`). |
| `OLLY_PXE_FETCH_ALLOW_PRIVATE` | *(unset)* | Set to `1` to let ISO/driver URL fetches reach private (RFC1918) addresses such as a local mirror. |
| `OLLY_PXE_LOG_LEVEL` | `INFO` | Manager log level. |

### Boot Menu & Display Settings

Persistent iPXE boot console configuration managed via Web UI (`#settings`) or `/api/settings` (`settings.json` in data directory):

| Setting | Default | Purpose |
| :--- | :--- | :--- |
| `mode_timeout_sec` | `10` | Display mode menu selection countdown in seconds (10s). |
| `default_mode` | `mode-1080p` | Default display mode (`mode-1080p`, `mode-low`, `mode-text`). |
| `menu_timeout_sec` | `30` | Main boot menu selection countdown in seconds (30s). Default boot target is local HDD / SSD. |

---

## Telling computers where to boot

A computer only network boots when something on your network tells it where to go. The **Network setup** page in the web UI shows the exact values for your installation. Choose one approach.

### Option A: let OllyPXE do it (proxy DHCP)

Set `OLLY_PXE_PROXY_DHCP=on` (in the container settings, `.env`, or the Unraid/Portainer form). OllyPXE then answers computers that ask to network boot, on both BIOS and UEFI, while your router keeps handing out addresses as before. **Your router needs no changes.**

Use this only when nothing else on the network sends PXE boot options; otherwise computers get two answers. It never hands out addresses, so it cannot disturb normal DHCP.

### Option B: set your router's boot options

OllyPXE does not run an authoritative DHCP server. Configure your existing network router or DHCP server with TFTP pointer (`next-server` / Option 66) and boot file options (`bootfile-name` / Option 67) based on client architecture (Option 93).

Replace `<tftp-server-ip>` with the IP address of the machine hosting OllyPXE.

The bundled build targets **legacy BIOS and x86-64 UEFI**. 32-bit UEFI and ARM clients are not supported by these binaries.

#### Option Architecture Mapping (RFC 4578)

| Architecture Code | Client Environment | Boot File |
| :--- | :--- | :--- |
| `00:00` | Intel x86PC (Legacy BIOS) | `undionly.kpxe` |
| `00:07` | EFI x86-64 (BC) | `ipxe.efi` |
| `00:09` | EFI x86-64 (x86-64 EFI) | `ipxe.efi` |

---

#### OPNsense / pfSense

1. Navigate to **Services** → **DHCPv4** → select your LAN/VLAN interface.
2. Scroll to **Network Booting** and click **Advanced** / enable network booting.
3. Configure the following fields:
   - **Next Server**: `<tftp-server-ip>`
   - **Default BIOS filename**: `undionly.kpxe`
   - **UEFI 64 bit filename**: `ipxe.efi`
4. Save and Apply Changes.

---

#### dnsmasq / OpenWrt

Add to `/etc/dnsmasq.conf` or `/etc/config/dhcp`:

```ini
# Match client architecture (Option 93)
dhcp-match=set:bios,option:client-arch,0
dhcp-match=set:efi64,option:client-arch,7
dhcp-match=set:efi64,option:client-arch,9

# Serve matching iPXE bootloader from TFTP server
dhcp-boot=tag:bios,undionly.kpxe,,<tftp-server-ip>
dhcp-boot=tag:efi64,ipxe.efi,,<tftp-server-ip>
```

---

#### ISC DHCP (`dhcpd.conf`)

Add architecture switching logic to your subnet definition:

```conf
option arch code 93 = unsigned integer 16;

subnet 192.168.1.0 netmask 255.255.255.0 {
  range 192.168.1.100 192.168.1.200;
  next-server <tftp-server-ip>;

  if option arch = 00:07 or option arch = 00:09 {
    filename "ipxe.efi";
  } else {
    filename "undionly.kpxe";
  }
}
```

---

#### Kea DHCP (`kea-dhcp4.conf`)

```json
{
  "Dhcp4": {
    "client-classes": [
      {
        "name": "uefi-x64",
        "test": "substring(option[93].hex, 2, 2) == 0x0007 or substring(option[93].hex, 2, 2) == 0x0009",
        "next-server": "<tftp-server-ip>",
        "boot-file-name": "ipxe.efi"
      },
      {
        "name": "legacy-bios",
        "test": "substring(option[93].hex, 2, 2) == 0x0000",
        "next-server": "<tftp-server-ip>",
        "boot-file-name": "undionly.kpxe"
      }
    ]
  }
}
```

---

#### MikroTik RouterOS

```routeros
# Define DHCP Option 66 (TFTP Server) and Option 67 (Boot File)
/ip dhcp-server option
add code=66 name=tftp-server value="'<tftp-server-ip>'"
add code=67 name=bootfile-bios value="'undionly.kpxe'"
add code=67 name=bootfile-uefi value="'ipxe.efi'"

# Set default bootfile on DHCP network
/ip dhcp-server network
set [find address="192.168.1.0/24"] next-server=<tftp-server-ip> boot-file-name=ipxe.efi
```

---

## Building the boot files yourself

The container image already contains `undionly.kpxe` and `ipxe.efi`, built from a pinned iPXE commit. To build your own, for example to chain to a fixed address, compile them with the chain-load script embedded:

```bash
./ipxe/build-ipxe.sh                      # needs git, make, gcc, binutils, perl, liblzma-dev; writes build/
cp build/undionly.kpxe build/ipxe.efi build/snponly.efi /var/lib/olly-pxe/tftp/
```

By default the binaries chain to `http://<server>:16001/boot.ipxe`, where `<server>` is the proxy-DHCP server if there is one, otherwise the DHCP next-server. To bake in a different address or port, set `OLLY_PXE_BOOT_URL`, for example `OLLY_PXE_BOOT_URL=http://pxe.example.net:8080/boot.ipxe ./ipxe/build-ipxe.sh`. `OLLY_PXE_BUILD_DIR` changes the output directory. Files you place in the data directory's `tftp/` folder are never overwritten by the container.

---

## Security Model

- **Authentication**: HTTP Basic authentication backed by local SQLite storage (`users.sqlite3`, mode `0600`) utilizing `scrypt` hashing with unique per-user salts.
- **Login Rate Limiting**: Max 5 failed attempts per 300-second window per client IP/username and 15 per client IP across all usernames, applied to both the login form and HTTP Basic requests (`429 Too Many Requests`), with IP spoofing prevention via strict reverse-proxy allowlists (`OLLY_PXE_TRUSTED_PROXIES`). `X-Forwarded-Proto` is likewise only trusted from those proxies.
- **Sessions**: Cookie sessions re-check the account on every request, so disabling, deleting, demoting or resetting a user's password takes effect immediately; changing your own password signs out your other sessions.
- **Unauthenticated Write Paths**: Netconsole datagrams, `POST /api/boots/log` and boot-event history are rate limited per client IP and size capped so they cannot flood SQLite or evict real history.
- **Content Security Policy**: No inline scripts or event-handler attributes; the UI script is served from `/ui/app.js` and the policy uses `script-src 'self'`.
- **First-run setup**: A fresh install has no default password. The web page is closed until someone enters a one-time setup code (written to the container log and to a `0600` file, deleted after use) and creates the first administrator; wrong codes are rate limited. Setting up the first persistent administrator also disables any `.env` bootstrap credentials.
- **CSRF Defense**: Mutation requests originating from browsers require valid CSRF tokens.
- **Payload Bounds**: Strict request body length enforcement on all mutation endpoints to prevent memory exhaustion attacks.
- **Filesystem Isolation**: File names are checked against strict regex allowlists. Archive unpacking rejects path traversal components (`..`) and absolute symlinks.
- **Single Sign-On (OIDC)**: Optional OpenID Connect login uses the authorization code flow with PKCE, CSRF `state`, and `nonce`, verified against the provider's JWKS (RS256). Accounts are provisioned on first sign-in with an unusable local password; sessions are re-validated on every request. Configure via `OLLY_PXE_OIDC_*`; the callback is `http(s)://<your-host>/oidc/callback`.
- **SSRF Hardening**: URL fetch endpoints deny private, loopback, link-local, multicast, and cloud metadata addresses, validate redirects, and re-check the resolved address at connection time (no DNS-rebinding window). Set `OLLY_PXE_FETCH_ALLOW_PRIVATE=1` to permit private LAN mirrors.
- **Container Hardening**: The container drops all capabilities except the few the daemons need (binding TFTP/SMB ports, dropping privileges), runs with a read-only root filesystem and `no-new-privileges`, the base image is pinned by digest, and `wimboot` is downloaded against a pinned checksum. Release images carry SBOM and provenance attestations. `assets/SHA256SUMS` records the committed `grub.efi` checksum (verified in CI).
- **Public Boot Endpoints**: PXE firmware endpoints (`/boot.ipxe`, `/isos/*`, `/bootfiles/*`) are public by design, as PXE firmware does not support authentication headers. Boot attempts are recorded in SQLite `boot_events` for auditability.

---

## Testing & Verification

```bash
python3 -m unittest discover -s tests -v
```

The suite has three layers, all runnable on a laptop or on GitHub Actions:

| Layer | What it proves |
| :--- | :--- |
| Unit and API tests | Detection, deployment, auth, sessions, uploads, SSRF guards, the web UI |
| Simulated PXE chain | A small iPXE interpreter (`tests/ipxe_sim.py`) boots every adapter as a **legacy BIOS** and a **UEFI** client against a real server: nothing 404s, and each installer gets the kernel arguments, hooks and share names it needs |
| QEMU boots (opt-in, run in CI) | Real iPXE, real SeaBIOS and OVMF firmware and a real kernel (Alpine) boot through the whole chain; the kernel's own command line is checked against what OllyPXE generated |

See [tests/README.md](tests/README.md) for how to run the QEMU boots locally, how to read a failure and how to add tests, and [tests/AGENTS.md](tests/AGENTS.md) for the rules contributors and agents follow.

The tests do not install full distributions (installer images are multi-gigabyte). Adapters marked **Verified** in [ISO Boot Adapters & Distro Support](#iso-boot-adapters--distro-support) were additionally booted to their installer or live environment by the maintainers on real virtual machines.

### Security & Quality Scanning

OllyPXE maintains a strict zero-dependency standard library design for its runtime, while utilizing static analysis and security scanning tools during development and CI/CD:

| Tool | Focus | Command |
| :--- | :--- | :--- |
| **Bandit** | Static Application Security Testing (SAST) | `bandit -r olly_pxe.py ollypxe scripts/generate_menu_png.py -ll` |
| **Ruff** | Python linting and code quality | `ruff check .` |
| **Gitleaks** | Secret and credential leak detection (including history) | `gitleaks detect --source .` |
| **Hadolint / Trivy** | Container definition & vulnerability scanning | `hadolint Dockerfile`, `trivy image olly-pxe:latest` |

---

## Versioning and releases

OllyPXE follows semantic versioning and the repository's [`VERSION`](VERSION) file is the single source of truth.

- Bump `VERSION` in the same change as every user-visible change.
- Cut a release by pushing a tag `v<VERSION>` (for example `v0.1.0`). The release workflow refuses a tag that does not
  match `VERSION`, then publishes the multi-architecture GHCR image, release files and GitHub release.
- At runtime the version is `OLLY_PXE_VERSION` if set, otherwise `VERSION` (a leading `v` is stripped). It is shown on
  the **Network setup** page, in `GET /api/diagnostics`, and by `python3 olly_pxe.py --version`.

---

## Contributing

Bug reports, documentation fixes and pull requests are welcome — see [CONTRIBUTING.md](.github/CONTRIBUTING.md) and
[AGENTS.md](AGENTS.md). Please report security problems privately through
[SECURITY.md](.github/SECURITY.md) rather than in a public issue. This project follows the
[Contributor Covenant](.github/CODE_OF_CONDUCT.md). Parts of OllyPXE were developed with the help of large
language models (LLMs), and LLM-assisted pull requests are welcome.

---

## License

OllyPXE's source code is released under the [Apache License 2.0](LICENSE). Third-party components and how
they are used are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). The logo, banner, icons and
the photographs of Olly are not covered by that license (see [NOTICE](NOTICE)); if you fork this project,
please replace them with your own artwork.

---

## In memory of Olly

<p align="center">
  <img src="assets/in-memory-of-olly.jpg" alt="Four photos of Olly: on a beach, a close-up smiling at the camera, running on grass and wearing a bandana on the sand" width="560">
</p>

OllyPXE is named after Olly, our dog, who passed away in March 2026. I built this for him, and we miss him.

Forks are welcome, and the Apache-2.0 license lets you do almost anything with this code. I would just like to
ask one thing: **please keep a nod to Olly.** Leave this dedication in your README, or add a line of your own
crediting him. It also lives in [NOTICE](NOTICE), which the Apache License asks anyone redistributing the
project to preserve.
