<p align="center">
  <img src="assets/banner.png" alt="OllyPXE Banner" width="100%">
</p>

# OllyPXE

OllyPXE is a high-performance, self-hosted network boot manager and web management portal. It combines the drop-and-boot simplicity of tools like iVentoy with standard, open-source netboot protocols—operating without proprietary virtual-drive drivers, kernel patches, or binary blobs.

Drop raw ISOs into your storage directory (`/mnt/isos`), and OllyPXE automatically inspects OS metadata, assigns the optimal boot adapter (Casper CIFS, Dracut CIFS, Archiso HTTP, Debian loop-mount hook, or Windows wimboot), generates graphical 1080p iPXE menus, and boots clients across HTTP, TFTP, and SMB.

The application engine is implemented entirely in the Python standard library—zero third-party `pip` dependencies—packaged as a lightweight, multi-service Docker stack.

---

## OllyPXE vs. iVentoy

| Feature | OllyPXE | iVentoy |
| :--- | :--- | :--- |
| **User Experience** | Drop ISOs in directory -> Auto-detected in web UI | Drop ISOs in directory -> Auto-detected in web UI |
| **Backend & Licensing** | 100% Open source (Python stdlib, iPXE, Samba, dnsmasq) | Closed-source proprietary backend blob |
| **Boot Mechanism** | Native distro netboot hooks (`casper-cifs`, `dracut-cifs`, `archiso` HTTP, `debian-installer` loop hook) | Proprietary UEFI/BIOS virtual block device driver interception |
| **Kernel Compatibility** | Upstream native; immune to UEFI Secure Boot / kernel lockdown driver blocks | Can break on new kernels or hypervisors when hook drivers fail |
| **RAM Footprint on Client** | Near-zero overhead; streams rootfs or CIFS loopback mounts directly | Depends on driver buffer; sometimes forces full ISO into RAM |
| **Windows Deployment** | `wimboot` + automated VirtIO injection (`netkvm`, `viostor`, `vioscsi`) + SMB auto-mount | Generic ISO virtualization driver |
| **Early Telemetry** | Integrated Netconsole listener (UDP 6666) captures early kernel `printk` | Basic web boot status |
| **Customization** | Native iPXE scripts, full control over kernel cmdline per distro | Configuration limited to iVentoy UI options |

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
- **Production-Grade Security**: `scrypt` password hashing, sliding-window login rate limiting (HTTP 429), reverse-proxy `X-Forwarded-For` verification, CSRF tokens, strict filename sanitization, path traversal containment, and SSRF prevention.
- **Client Boot Milestone Tracking**: Persistent SQLite auditing of client boot requests (`/boot.ipxe`, kernel fetches, and sanboot transfers) viewable via UI and `/api/boots`.
- **Remote Netconsole Telemetry**: Dedicated Archiso boot presets for AMD APU (`amdgpu.sg_display=0`) and NVIDIA hybrid graphics, paired with a built-in UDP 6666 `netconsole` receiver and `/api/boots/logs` API for real-time kernel printk capture before userspace boots.
- **Automated Boot Test Suite**: Built-in test automation script (`scripts/test_vm129_distros.py`) for validating PXE boot on Proxmox hypervisors using QEMU screendumps and Tesseract OCR.

---

## ISO Boot Adapters & Distro Support

OllyPXE analyzes the internal layout of scanned ISOs and assigns the optimal native boot adapter:

| Adapter | Target Systems | Boot Mechanism | Status |
| :--- | :--- | :--- | :--- |
| **`archiso`** | CachyOS, Arch Linux | HTTP netboot passing `BOOTIF` parameter for DHCP autoconfiguration, mounting `airootfs.sfs` over HTTP. Includes hybrid GPU boot targets (AMD APU `amdgpu.sg_display=0`, NVIDIA hybrid) and netconsole logging. | **Verified** |
| **`casper-cifs` / `linux-casper`** | Ubuntu Desktop 24.04, Linux Mint 22.x | Boots kernel/initrd over HTTP with dynamic Casper CIFS loop-mount hook (`casper-cifs-hook.cpio`), avoiding tmpfs RAM exhaustion. | **Verified** |
| **`subiquity`** | Ubuntu Server 24.04 | Netboot with dynamic CIFS loop-mount hook launching Subiquity interactive installer. | **Verified** |
| **`dracut-cifs`** | Fedora Workstation 44, Bazzite | Dracut rootfs mounting over CIFS SMB share with LiveOS squashfs (`boot/x86_64/loader/linux` and `liveos/squashfs.img`). | **Verified** |
| **`debian-installer`** | Debian Netinst (12 / 13) | Chains debian-installer kernel/initrd with loop-mount CPIO hook (`usr/lib/debian-installer-startup.d/S05mount-iso` and `loop.ko`) preserving merged `/usr`, passing `cdrom-detect`. | **Verified** |
| **`windows`** | Windows 10, 11, Server | Boots `wimboot` kernel, auto-injects VirtIO drivers into `boot.wim`, mounts SMB share, and launches `setup.exe` unattended. | **Verified** |
| **`pve-native`** | Proxmox VE 7.x / 8.x / 9.x | Injects ISO directly into RAM disk (`/proxmox.iso`) alongside kernel and initrd. Requires >= 8192 MB VM RAM under UEFI. | **Verified** |
| **`pbs-native`** | Proxmox Backup Server | Native RAM disk injection with PBS root installation arguments. | **Verified** |
| **`clonezilla-live`**| Clonezilla Live | Extracts kernel/initrd; passes HTTP URL for `filesystem.squashfs` fetch with `toram`. | **Verified** |
| **`generic-iso`** | Any El Torito bootable ISO | Emulates CD-ROM drive directly across HTTP via iPXE `sanboot`. | Supported |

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
├── olly_pxe.py              # CLI entrypoint and package re-export shim
├── ollypxe/                 # Modular application package
│   ├── adapters.py          # iPXE script templates and loopback initrd hooks
│   ├── db.py                # SQLite schema, user auth, sessions, boot logging
│   ├── detector.py          # ISO format introspection, WIM inspection, metadata
│   ├── server.py            # HTTP request router, BaseHTTPRequestHandler, log streaming
│   ├── tasks.py             # Background task runner, deploy workers, catalog management
│   ├── util.py              # Safe filesystem helpers, subprocess runners
│   └── web.py               # HTML/CSS/JS frontend template renderers
├── scripts/                 # Operational and testing scripts
│   └── test_vm129_distros.py # Automated Proxmox VM network boot OCR test runner
└── tests/                   # Comprehensive regression test suite
```

### Host Mounts

| Host Mount Path | Container Mount Path | Contents |
| :--- | :--- | :--- |
| `${OLLY_PXE_DATA_DIR}` (`/var/lib/olly-pxe`) | `/var/lib/olly-pxe` | Profiles, local database, extracted kernels, initrds, injected `boot.wim`, TFTP binaries |
| `${OLLY_PXE_ISO_DIR_HOST}` (`/mnt/isos`) | `/mnt/isos` | Raw ISO files managed via the Web UI |
| `${OLLY_DOCKER_LOG_DIR}` | `/docker-logs:ro` | Read-only container logs for Web UI service log streaming |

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
| `OLLY_PXE_NETCONSOLE_PORT` | `6666` | UDP port for incoming client kernel `netconsole` datagrams. |
| `OLLY_PXE_USER` | `admin` | Bootstrap administrator username. |
| `OLLY_PXE_PASSWORD` | *(Required)* | Bootstrap administrator password. |
| `OLLY_PXE_DATA_DIR` | `/var/lib/olly-pxe` | Host path for extracted media, configs, databases, and TFTP root. |
| `OLLY_PXE_ISO_DIR_HOST` | `/mnt/isos` | Host storage directory for ISO images. |
| `OLLY_PXE_TRUSTED_PROXIES` | `192.0.2.3` | Comma-separated list of reverse proxy IPs trusted to provide `X-Forwarded-For`. |
| `OLLY_DOCKER_LOG_DIR` | `/var/lib/docker/containers` | Host Docker log directory for UI log streaming. |

### Boot Menu & Display Settings

Persistent iPXE boot console configuration managed via Web UI (`#settings`) or `/api/settings` (`settings.json` in data directory):

| Setting | Default | Purpose |
| :--- | :--- | :--- |
| `mode_timeout_sec` | `10` | Display mode menu selection countdown in seconds (10s). |
| `default_mode` | `mode-1080p` | Default display mode (`mode-1080p`, `mode-low`, `mode-text`). |
| `menu_timeout_sec` | `30` | Main boot menu selection countdown in seconds (30s). Default boot target is local HDD / SSD. |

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

### 4. DHCP Server Configuration

OllyPXE does not run an authoritative DHCP server. Configure your existing network router or DHCP server with TFTP pointer (`next-server` / Option 66) and boot file options (`bootfile-name` / Option 67) based on client architecture (Option 93).

Replace `<tftp-server-ip>` with the IP address of the machine hosting OllyPXE.

#### Option Architecture Mapping (RFC 4578)

| Architecture Code | Client Environment | Boot File |
| :--- | :--- | :--- |
| `00:00` | Intel x86PC (Legacy BIOS) | `undionly.kpxe` |
| `00:06` | EFI 32-bit (IA32) | `ipxe.efi` |
| `00:07` | EFI x86-64 (BC) | `ipxe.efi` |
| `00:09` | EFI x86-64 (x86-64 EFI) | `ipxe.efi` |
| `00:0b` | EFI ARM 64-bit | `ipxe.efi` |

---

#### OPNsense / pfSense

1. Navigate to **Services** → **DHCPv4** → select your LAN/VLAN interface.
2. Scroll to **Network Booting** and click **Advanced** / enable network booting.
3. Configure the following fields:
   - **Next Server**: `<tftp-server-ip>`
   - **Default BIOS filename**: `undionly.kpxe`
   - **UEFI 32 bit filename**: `ipxe.efi`
   - **UEFI 64 bit filename**: `ipxe.efi`
   - **ARM 64 bit filename**: `ipxe.efi`
4. Save and Apply Changes.

---

#### dnsmasq / OpenWrt

Add to `/etc/dnsmasq.conf` or `/etc/config/dhcp`:

```ini
# Match client architecture (Option 93)
dhcp-match=set:bios,option:client-arch,0
dhcp-match=set:efi32,option:client-arch,6
dhcp-match=set:efi64,option:client-arch,7
dhcp-match=set:efi64,option:client-arch,9
dhcp-match=set:arm64,option:client-arch,11

# Serve matching iPXE bootloader from TFTP server
dhcp-boot=tag:bios,undionly.kpxe,,<tftp-server-ip>
dhcp-boot=tag:efi32,ipxe.efi,,<tftp-server-ip>
dhcp-boot=tag:efi64,ipxe.efi,,<tftp-server-ip>
dhcp-boot=tag:arm64,ipxe.efi,,<tftp-server-ip>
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
  } elsif option arch = 00:06 {
    filename "ipxe.efi";
  } elsif option arch = 00:0b {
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
- **Login Rate Limiting**: Max 5 failed login attempts per 300-second window per client IP/user (`429 Too Many Requests`), with IP spoofing prevention via strict reverse-proxy allowlists (`OLLY_PXE_TRUSTED_PROXIES`).
- **Bootstrap Deactivation**: Setting up the first persistent administrator disables default `.env` bootstrap credentials.
- **CSRF Defense**: Mutation requests originating from browsers require valid CSRF tokens.
- **Payload Bounds**: Strict request body length enforcement on all mutation endpoints to prevent memory exhaustion attacks.
- **Filesystem Isolation**: File names are checked against strict regex allowlists. Archive unpacking rejects path traversal components (`..`) and absolute symlinks.
- **SSRF Hardening**: URL fetch endpoints deny private, loopback, multicast, and cloud metadata addresses (with strict redirect validation).
- **Public Boot Endpoints**: PXE firmware endpoints (`/boot.ipxe`, `/isos/*`, `/bootfiles/*`) are public by design, as PXE firmware does not support authentication headers. Boot attempts are recorded in SQLite `boot_events` for auditability.

---

## Testing & Verification

Run the test suite:

```bash
python3 -m unittest discover -s tests -v
```

### Automated Hypervisor Boot Testing

OllyPXE includes an automated VM boot testing script that starts a Proxmox VM, monitors the boot sequence via QEMU monitor screendumps, and verifies milestones with Tesseract OCR:

```bash
# Test all verified distributions on VM 131
python3 scripts/test_vm129_distros.py --vmid 131

# Test a single profile
python3 scripts/test_vm129_distros.py --vmid 131 --slug cachyos-desktop-linux-260809
```

### Security & Quality Scanning

OllyPXE maintains a strict zero-dependency standard library design for its runtime, while utilizing static analysis and security scanning tools during development and CI/CD:

| Tool | Focus | Command |
| :--- | :--- | :--- |
| **Bandit** | Static Application Security Testing (SAST) | `bandit -r olly_pxe.py ollypxe generate_menu_png.py -ll` |
| **Ruff** | Python linting and code quality | `ruff check .` |
| **Gitleaks** | Secret and credential leak detection | `gitleaks detect --no-git` |
| **Hadolint / Trivy** | Container definition & vulnerability scanning | `hadolint Dockerfile` |
