<p align="center">
  <img src="assets/banner.png" alt="OllyPXE Banner" width="100%">
</p>

# OllyPXE

OllyPXE is a high-performance, self-hosted network boot manager and web management interface. It provides an interactive, graphical iPXE boot environment that chain-loads modern operating system installers and diagnostic utilities over HTTP, TFTP, and SMB.

The application engine is implemented entirely in Python standard library—eliminating third-party package dependencies—and is packaged as a lightweight, multi-service Docker stack.

---

## Architecture & Boot Flow

```
                      +─────────────────────────────────────────+
                      |         DHCP Server (e.g. OPNsense)      |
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
| **1. DHCP Discovery** | UDP:67/68 | Authoritative DHCP (OPNsense) | Client receives IP address, next-server pointer (`Option 66`), and boot filename (`Option 67`). |
| **2. iPXE Bootstrap** | TFTP:69 | `olly-pxe-tftp` (`dnsmasq`) | Transfers `ipxe.efi` (UEFI) or `undionly.kpxe` (BIOS) containing embedded script `embed.ipxe`. |
| **3. Menu & Assets** | HTTP:16001 | `olly-pxe` (Python core) | Loads graphical console background, menu definitions, kernels, and initial ramdisks. |
| **4. Media Transport** | HTTP / SMB | `olly-pxe` / `olly-pxe-smb` | Linux distros fetch rootfs/squashfs via HTTP; Windows WinPE maps SMB guest share to launch `setup.exe`. |

---

## Key Features

- **Graphical iPXE Console**: Full 1080p GOP framebuffer menu for UEFI clients, 1024x768 low-resolution option, and text-mode fallback for legacy BIOS.
- **Deep ISO Introspection**: Scans ISO metadata using `7z` to extract release information (`.disk/info`, `os-release`, `.treeinfo`, El Torito catalogs, Windows WIM XML).
- **Tailored Boot Adapters**: Custom boot flows for Proxmox VE, Proxmox Backup Server, Debian, Ubuntu Casper, Clonezilla Live, and Windows Setup.
- **Universal HTTP `sanboot` Fallback**: Direct HTTP block-device emulation for any bootable ISO without requiring manual extraction.
- **Windows Driver Injection**: Automatic extraction of VirtIO storage/NIC drivers and custom `.zip` driver package integration into `boot.wim`.
- **Pure Python Standard Library**: No `pip` dependencies; fast container startup, zero dependency drift, and minimal footprint.
- **Asynchronous Task Queue**: Background daemon threads with non-blocking execution for scanning, downloading, importing, and deleting large ISOs.
- **Production-Grade Security**: `scrypt` password hashing, CSRF tokens, strict filename sanitization, path traversal containment, and SSRF prevention.

---

## Directory Structure & State Persistence

State is retained on the Docker host across container updates and rebuilds.

```
/opt/OllyPXE/
├── assets/                  # High-res logos, menu backgrounds, favicons
│   ├── banner.png           # Banner header asset
│   ├── logo.png             # OllyPXE application logo
│   ├── menu.png             # 1080p iPXE framebuffer background
│   └── menu-low.png         # 1024x768 iPXE background
├── build/                   # Compiled iPXE bootloader binaries
│   ├── ipxe.efi             # x86_64 UEFI bootloader
│   └── undionly.kpxe        # Legacy BIOS bootloader
├── build-ipxe.sh            # Script to build iPXE binaries with embedded chain script
├── docker-compose.yml       # pxe, tftp, and smb multi-container composition
├── dnsmasq-pxe.conf         # TFTP-only dnsmasq configuration
├── smb-pxe.conf             # Windows WinPE guest Samba configuration
├── olly_pxe.py              # Core application, HTTP server, and boot orchestrator
└── test_*.py                # Comprehensive test suites
```

### Host Mounts

| Host Mount Path | Container Mount Path | Contents |
| :--- | :--- | :--- |
| `${OLLY_PXE_DATA_DIR}` (`/var/lib/olly-pxe`) | `/var/lib/olly-pxe` | Profiles, local database, extracted kernels, initrds, injected `boot.wim`, TFTP binaries |
| `${OLLY_PXE_ISO_DIR_HOST}` (`/mnt/isos`) | `/mnt/isos` | Raw ISO files managed via the Web UI |
| `${OLLY_DOCKER_LOG_DIR}` | `/docker-logs:ro` | Read-only container logs for Web UI service log streaming |

---

## ISO Boot Adapters

OllyPXE analyzes the internal structure of scanned ISOs and assigns the optimal boot adapter:

| Adapter | Target Systems | Boot Mechanism |
| :--- | :--- | :--- |
| **`pve-native`** | Proxmox VE 7.x / 8.x | Injects ISO directly into RAM disk (`/proxmox.iso`) alongside kernel and initrd. |
| **`pbs-native`** | Proxmox Backup Server | Native RAM disk injection with PBS root installation arguments. |
| **`linux-casper`** | Ubuntu, Linux Mint | Chains kernel and initrd over HTTP; passes `iso-url=http://...` kernel parameter. |
| **`clonezilla-live`**| Clonezilla Live | Extracts kernel/initrd; passes HTTP URL for `filesystem.squashfs` fetch. |
| **`windows`** | Windows 10, 11, Server | Boots `wimboot` kernel, mounts guest SMB share, executes `setup.exe` with injected drivers. |
| **`generic-iso`** | Any El Torito bootable ISO | Emulates CD-ROM drive directly across HTTP via iPXE `sanboot`. |

---

## Windows Driver Injection Architecture

Windows PE requires network and disk drivers to reach the SMB installation share and discover NVMe/VirtIO storage controllers:

1. **Driver Packaging**: Place `.zip` archives containing `.inf`, `.sys`, and `.cat` files in the driver repository, or trigger VirtIO auto-extraction from `virtio-win.iso`.
2. **Import Hook**: Enabling driver injection unpacks `boot.wim` using `wimlib-imagex`, commits driver packages into all WinPE image indexes, and embeds an updated `startup.bat`.
3. **SMB Permissions**: Samba is configured with `acl allow execute always = yes` under `[isos]`. This allows WinPE `CreateProcess` to execute `setup.exe` directly from read-only `0644` media files without access denials.

---

## Configuration Reference

All runtime variables are loaded from `.env` in the project root:

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `OLLY_PXE_HOST` | *(Required)* | Fully qualified domain or IP reachable by PXE clients (e.g. `192.0.2.53`). |
| `OLLY_PXE_PORT` | `16001` | External HTTP service port. |
| `OLLY_PXE_USER` | `admin` | Bootstrap administrator username. |
| `OLLY_PXE_PASSWORD` | *(Required)* | Bootstrap administrator password. |
| `OLLY_PXE_DATA_DIR` | `/var/lib/olly-pxe` | Host path for extracted media, configs, databases, and TFTP root. |
| `OLLY_PXE_ISO_DIR_HOST` | `/mnt/isos` | Host storage directory for ISO images. |
| `OLLY_DOCKER_LOG_DIR` | `/var/lib/docker/containers` | Host Docker log directory for UI log streaming. |

---

## Quick Start

### 1. Build iPXE Binaries

Compile `ipxe.efi` and `undionly.kpxe` with the chain-load script embedded:

```bash
./build-ipxe.sh
```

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

### 4. DHCP Configuration

Point your network DHCP server (e.g., OPNsense) to OllyPXE:

- **Next Server (TFTP Server / Option 66)**: `192.0.2.53`
- **BIOS Boot Filename (Option 67)**: `undionly.kpxe`
- **UEFI Boot Filename (Option 67)**: `ipxe.efi`

---

## Security Model

- **Authentication**: HTTP Basic authentication backed by local SQLite storage (`users.sqlite3`, mode `0600`) utilizing `scrypt` hashing with unique per-user salts.
- **Bootstrap Deactivation**: Setting up the first persistent administrator disables default `.env` bootstrap credentials.
- **CSRF Defense**: Mutation requests originating from browsers require valid CSRF tokens.
- **Filesystem Isolation**: File names are checked against strict regex allowlists. Archive unpacking rejects path traversal components (`..`) and absolute symlinks.
- **SSRF Hardening**: URL fetch endpoints deny private, loopback, multicast, and cloud metadata addresses (with strict redirect validation).
- **Public Boot Endpoints**: PXE firmware endpoints (`/boot.ipxe`, `/isos/*`, `/bootfiles/*`) are public by design, as PXE firmware does not support authentication headers.

---

## Testing & Verification

Run the test suite:

```bash
python3 -m unittest -v test_metadata test_security test_pbs_boot
```
