<p align="center">
  <img src="assets/banner.png" alt="OllyPXE Banner" width="100%">
</p>

# OllyPXE

OllyPXE is a self-hosted network boot manager and web management portal. Drop ISO images into a directory and boot them over the network on both UEFI and legacy BIOS machines, using standard open-source netboot components (iPXE, dnsmasq, Samba) and each distribution's own netboot hooks, with no proprietary drivers or kernel patches.

Drop raw ISOs into your storage directory (`/mnt/isos`), and OllyPXE automatically inspects OS metadata, assigns the optimal boot adapter (Casper CIFS, Dracut CIFS, Archiso HTTP, Debian loop-mount hook, or Windows wimboot), generates graphical 1080p iPXE menus, and boots clients across HTTP, TFTP, and SMB.

The application engine is implemented entirely in the Python standard library—zero third-party `pip` dependencies—packaged as a lightweight, multi-service Docker stack.

**Contents**

<!-- toc -->
- [Architecture & Boot Flow](#architecture--boot-flow)
  - [Stage Breakdown](#stage-breakdown)
- [Key Features](#key-features)
- [ISO Boot Adapters & Distro Support](#iso-boot-adapters--distro-support)
- [Directory Structure & State Persistence](#directory-structure--state-persistence)
  - [Host Mounts](#host-mounts)
- [Windows Driver Injection Architecture](#windows-driver-injection-architecture)
- [Configuration Reference](#configuration-reference)
  - [Boot Menu & Display Settings](#boot-menu--display-settings)
- [Quick Start](#quick-start)
  - [1. Build and install the iPXE binaries](#1-build-and-install-the-ipxe-binaries)
  - [2. Configure Environment](#2-configure-environment)
  - [3. Launch Services](#3-launch-services)
  - [4. DHCP Server Configuration](#4-dhcp-server-configuration)
- [Security Model](#security-model)
- [Testing & Verification](#testing--verification)
  - [Security & Quality Scanning](#security--quality-scanning)
- [License](#license)
- [In memory of Olly](#in-memory-of-olly)
<!-- tocstop -->

---

## Architecture & Boot Flow

```
                      +─────────────────────────────────────────+
                      |         Your existing DHCP server         |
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
| olly-pxe-tftp   |                  | olly-pxe         |               | olly-pxe-smb   |
| (dnsmasq)       |                  | (Python Manager) |               | (Samba smbd)   |
| Serves:         |                  | Serves:          |               | Serves:        |
| - undionly.kpxe |                  | - boot.ipxe      |               | - Windows media|
| - ipxe.efi      |                  | - Menus & Assets |               |   for WinPE    |
| (with embedded  |                  | - Kernels/Initrd |               |   setup.exe    |
|  chain script)  |                  | - ISOs (sanboot) |               |                |
|                 |                  | - Admin Web UI   |               |                |
+─────────────────+                  +──────────────────+               +────────────────+
```

### Stage Breakdown

| Stage | Protocol | Endpoint | Description |
| :--- | :--- | :--- | :--- |
| **1. DHCP Discovery** | UDP:67/68 | Your DHCP server | Client receives IP address, next-server pointer (`Option 66`), and boot filename (`Option 67`). |
| **2. iPXE Bootstrap** | TFTP:69 | `olly-pxe-tftp` (`dnsmasq`) | Transfers `ipxe.efi` (UEFI) or `undionly.kpxe` (BIOS). The binaries embed `ipxe/embed.ipxe`, which runs `dhcp` and chains `http://<next-server>:16001/boot.ipxe`. |
| **3. Menu & Assets** | HTTP:16001 | `olly-pxe` (Python core) | Loads graphical console background, menu definitions, kernels, and initial ramdisks. |
| **4. Media Transport** | HTTP / SMB | `olly-pxe` / `olly-pxe-smb` | Linux distros fetch rootfs/squashfs via HTTP or CIFS; Windows WinPE maps SMB guest share to launch `setup.exe`. |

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

State is retained on the Docker host across container updates and rebuilds.

```
olly-pxe/
├── olly_pxe.py              # Entry point (HTTP server, netconsole listener, catalog refresh)
├── ollypxe/                 # Application package (standard library only)
│   ├── adapters.py          # iPXE/GRUB script templates, WinPE startup script, loopback initrd hooks
│   ├── config.py            # Advertised host/port shared by all modules
│   ├── db.py                # SQLite schema, user auth, sessions, boot logging
│   ├── detector.py          # ISO format introspection, WIM inspection, metadata
│   ├── menu.py              # /boot.ipxe menu generator
│   ├── server.py            # HTTP request router (route tables), BaseHTTPRequestHandler, log streaming
│   ├── tasks.py             # Background task runner, deploy workers, catalog management
│   ├── util.py              # Safe filesystem helpers, subprocess runners
│   └── web/                 # Frontend: templates, static JS/CSS (served from /ui/app.js), dashboard renderer
├── assets/                  # Logo, banner, favicon/touch icon, iPXE menu backgrounds, grub.efi (+ SHA256SUMS), the tribute photo
├── config/                  # Daemon configuration baked into the image
│   ├── dnsmasq-pxe.conf     # TFTP-only dnsmasq configuration
│   └── smb-pxe.conf         # Windows WinPE guest Samba configuration
├── ipxe/                    # First-stage bootloader build (not part of the image)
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
├── Dockerfile               # One image for the pxe, tftp and smb services
├── docker-compose.yml       # pxe, tftp, and smb multi-container composition
├── .env.example             # Host configuration template (copy to .env)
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
| `${OLLY_PXE_DATA_DIR}` (`/var/lib/olly-pxe`) | `/var/lib/olly-pxe` | Profiles, local database, extracted kernels, initrds, injected `boot.wim`, TFTP binaries |
| `${OLLY_PXE_ISO_DIR_HOST}` (`/mnt/isos`) | `/mnt/isos` | Raw ISO files managed via the Web UI |
| `${OLLY_DOCKER_LOG_DIR}` (opt-in, default `/var/empty`) | `/docker-logs:ro` | Docker container logs for Web UI service log streaming; exposes every container's logs to the pxe service, so enable deliberately |

---

## Windows Driver Injection Architecture

Windows PE requires network and disk drivers to reach the SMB installation share and discover NVMe/VirtIO storage controllers:

1. **Driver Packaging**: Place `.zip` archives containing `.inf`, `.sys`, and `.cat` files in the driver repository, or trigger VirtIO auto-extraction from `virtio-win.iso`.
2. **Import Hook**: Enabling driver injection unpacks `boot.wim` using `wimlib-imagex`, commits driver packages into all WinPE image indexes, and embeds an updated `startup.bat`.
3. **SMB Permissions**: Samba is configured with `acl allow execute always = yes` under `[isos]`. This allows WinPE `CreateProcess` to execute `setup.exe` directly from read-only `0644` media files without access denials.

**Prerequisite**: download [`wimboot`](https://github.com/ipxe/wimboot/releases/latest) and place it in `<data dir>/assets/wimboot`. (The UEFI Arch/CachyOS entry likewise needs `grub.efi` from this repository's `assets/` copied to `<data dir>/assets/grub.efi`.)

---

## Configuration Reference

All runtime variables are loaded from `.env` in the project root:

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `OLLY_PXE_HOST` | *(set it)* | Name or IP your PXE clients use to reach the server (e.g. `192.0.2.10`). If unset the server guesses its own address and logs a warning; inside a container that guess is wrong. |
| `OLLY_PXE_PORT` | `16001` | External HTTP service port. |
| `OLLY_PXE_NETCONSOLE_PORT` | `6666` | UDP port for incoming client kernel `netconsole` datagrams. |
| `OLLY_PXE_USER` | `admin` | Bootstrap administrator username. |
| `OLLY_PXE_PASSWORD` | *(set it)* | Bootstrap administrator password; a warning is logged if it is empty or still the example value. |
| `OLLY_PXE_DATA_DIR` | `/var/lib/olly-pxe` | Host path for extracted media, configs, databases, and TFTP root. |
| `OLLY_PXE_ISO_DIR_HOST` | `/mnt/isos` | Host storage directory for ISO images. |
| `OLLY_PXE_TRUSTED_PROXIES` | *(empty)* | Comma-separated reverse proxy IPs trusted to provide `X-Forwarded-For` and `X-Forwarded-Proto`. Nothing is trusted unless set. |
| `OLLY_DOCKER_LOG_DIR` | `/var/empty` | Set to `/var/lib/docker/containers` to enable UI log streaming (opt-in; see Host Mounts). |
| `OLLY_PXE_SMB_BIND` | `0.0.0.0` | Host address the SMB shares (139/445) are published on; Samba also only answers private networks (`hosts allow`). |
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

## Quick Start

### 1. Build and install the iPXE binaries

Compile `undionly.kpxe` (legacy BIOS) and `ipxe.efi` (x86-64 UEFI) with the chain-load script embedded, then
copy them into the TFTP root, which is `tftp/` inside your data directory:

```bash
./ipxe/build-ipxe.sh                      # needs git, make, gcc, binutils, perl, liblzma-dev; writes build/
mkdir -p /var/lib/olly-pxe/tftp
cp build/undionly.kpxe build/ipxe.efi build/snponly.efi /var/lib/olly-pxe/tftp/
```

By default the binaries chain to `http://<next-server>:16001/boot.ipxe`, i.e. the DHCP next-server on the default port. To bake in a different address or port, set `OLLY_PXE_BOOT_URL`, for example `OLLY_PXE_BOOT_URL=http://pxe.example.net:8080/boot.ipxe ./ipxe/build-ipxe.sh`. `OLLY_PXE_BUILD_DIR` changes the output directory.

### 2. Configure Environment

```bash
cp .env.example .env
# Edit OLLY_PXE_HOST, OLLY_PXE_PASSWORD, and directory paths
nano .env
```

### 3. Launch Services

```bash
docker compose up -d --build
curl -fsS http://127.0.0.1:16001/healthz
```

### 4. DHCP Server Configuration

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

## Security Model

- **Authentication**: HTTP Basic authentication backed by local SQLite storage (`users.sqlite3`, mode `0600`) utilizing `scrypt` hashing with unique per-user salts.
- **Login Rate Limiting**: Max 5 failed attempts per 300-second window per client IP/username and 15 per client IP across all usernames, applied to both the login form and HTTP Basic requests (`429 Too Many Requests`), with IP spoofing prevention via strict reverse-proxy allowlists (`OLLY_PXE_TRUSTED_PROXIES`). `X-Forwarded-Proto` is likewise only trusted from those proxies.
- **Sessions**: Cookie sessions re-check the account on every request, so disabling, deleting, demoting or resetting a user's password takes effect immediately; changing your own password signs out your other sessions.
- **Unauthenticated Write Paths**: Netconsole datagrams, `POST /api/boots/log` and boot-event history are rate limited per client IP and size capped so they cannot flood SQLite or evict real history.
- **Content Security Policy**: No inline scripts or event-handler attributes; the UI script is served from `/ui/app.js` and the policy uses `script-src 'self'`.
- **Bootstrap Deactivation**: Setting up the first persistent administrator disables default `.env` bootstrap credentials.
- **CSRF Defense**: Mutation requests originating from browsers require valid CSRF tokens.
- **Payload Bounds**: Strict request body length enforcement on all mutation endpoints to prevent memory exhaustion attacks.
- **Filesystem Isolation**: File names are checked against strict regex allowlists. Archive unpacking rejects path traversal components (`..`) and absolute symlinks.
- **SSRF Hardening**: URL fetch endpoints deny private, loopback, link-local, multicast, and cloud metadata addresses, validate redirects, and re-check the resolved address at connection time (no DNS-rebinding window). Set `OLLY_PXE_FETCH_ALLOW_PRIVATE=1` to permit private LAN mirrors.
- **Container Hardening**: The pxe service drops all capabilities except `DAC_OVERRIDE`/`FOWNER`, runs with a read-only root filesystem, and the base image is pinned by digest. `assets/SHA256SUMS` records the committed `grub.efi` checksum (verified in CI).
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
