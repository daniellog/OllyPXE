<p align="center">
  <img src="assets/logo.png" alt="OllyPXE" width="220">
</p>

# OllyPXE

A self-hosted network boot manager. It presents an iPXE boot menu that
chain-loads operating-system installers — Proxmox VE / Backup Server, Ubuntu,
Linux Mint, Debian, Alpine, Clonezilla, Windows Setup, and any other bootable
ISO — and serves the matching kernel, initrd and install media over HTTP, TFTP
and SMB.

## Features

- iPXE boot menu styled to match the web UI, with a large logo top-centre.
- Automatic OS/version detection from the ISO itself (`.disk/info`,
  `.treeinfo`, `os-release`, `.discinfo`, `arch/version`, `.alpine-release`,
  the ISO9660 volume label, and Windows WIM XML).
- Tailored boot adapters for common layouts, plus a `generic-iso` fallback that
  boots any ISO directly over HTTP via `sanboot`.
- Admin UI to scan, import, enable/disable, rename and delete ISOs, and to
  upload an ISO or fetch one from a URL.
- Windows driver injection: add virtio NIC/storage drivers (or any other driver
  package) into `boot.wim` so WinPE can reach the install share over a
  paravirtual NIC.
- One image, three containers (`pxe`, `tftp`, `smb`). The app uses only the
  Python standard library — no pip packages.
- Background tasks with live progress, plus a service log in the UI.

## How it works

```
 PXE client (BIOS/UEFI)
        │  1. DHCP ─────────────► your DHCP server   (next-server + bootfile)
        │  2. TFTP ─────────────► dnsmasq :69/udp    (serves iPXE binaries)
        │  3. HTTP ─────────────► olly-pxe :16001    (menu + kernels + ISOs)
        │  4. SMB  ─────────────► smbd :445          (Windows install media)
        ▼
   installer boots
```

1. Your DHCP server hands out a lease and points PXE clients at the TFTP server.
   This stack does **not** run a DHCP server.
2. dnsmasq serves two iPXE boot binaries from the TFTP root:
   - `undionly.kpxe` — legacy BIOS
   - `ipxe.efi` — 64-bit UEFI
   Each has a small script embedded (`embed.ipxe`) that chains
   `http://<host>:16001/boot.ipxe`.
3. The `olly-pxe` service serves the iPXE menu, the extracted kernels/initrds,
   the ISO files, and the admin UI.
4. For Windows Setup, smbd exposes the extracted install media as a guest SMB
   share; a WinPE script maps it and runs `setup.exe`. The share sets
   `acl allow execute always = yes` because extracted media is mode `0644` and
   Samba otherwise maps Windows `GENERIC_EXECUTE` to the Unix `x` bit and denies
   it, making `setup.exe` fail with `Access is denied.`

## Quick start

### 1. Build the iPXE boot binaries

The TFTP root needs `undionly.kpxe` (BIOS) and `ipxe.efi` (x86-64 UEFI), built
with the chain-load script embedded and the framebuffer console enabled:

```bash
./build-ipxe.sh   # needs git, make, gcc, binutils, perl, liblzma-dev
```

This writes `build/undionly.kpxe` and `build/ipxe.efi`. Copy them into the TFTP
root directory (see the data directory in [Configuration](#configuration)).

### 2. Configure

```bash
cp .env.example .env
```

Set `OLLY_PXE_HOST` to the address your PXE clients will reach, choose an admin
password, and set the host data/ISO paths. See [Configuration](#configuration).

### 3. Start

```bash
docker compose up -d --build
curl -fsS http://127.0.0.1:16001/healthz   # -> ok
```

Then point your DHCP server's `next-server`/bootfile at this host and the two
iPXE binaries above.

## Configuration

All settings are environment variables read from the `.env` file next to
`docker-compose.yml`.

| Variable                | Default                    | Meaning                                          |
| ----------------------- | -------------------------- | ------------------------------------------------ |
| `OLLY_PXE_PASSWORD`     | *(required)*               | Admin UI password (bootstrap credentials)        |
| `OLLY_PXE_USER`         | `admin`                    | Admin UI username                                |
| `OLLY_PXE_HOST`         | *(set this)*               | Address advertised to clients in iPXE scripts    |
| `OLLY_PXE_PORT`         | `16001`                    | Public HTTP port                                 |
| `OLLY_PXE_ROOT`         | `/var/lib/olly-pxe`        | In-container data directory                      |
| `OLLY_PXE_ISO_DIR`      | `/mnt/isos`                | In-container ISO directory                       |
| `OLLY_PXE_DATA_DIR`     | `/var/lib/olly-pxe`        | Docker-host data directory (bind mount)          |
| `OLLY_PXE_ISO_DIR_HOST` | `/mnt/isos`                | Docker-host ISO directory (bind mount)           |
| `OLLY_DOCKER_LOG_DIR`   | `/var/lib/docker/containers` | Docker container-state dir, mounted read-only  |

Persistent state lives on the **host**, not in the containers, so recreating or
upgrading the stack never loses data:

| Host path            | Container path        | Contents                                             |
| -------------------- | --------------------- | ---------------------------------------------------- |
| data directory       | `/var/lib/olly-pxe`   | `profiles.json`, `settings.json`, `metadata.json`, `bootfiles/`, `windows/`, `drivers/`, `assets/`, `tftp/` |
| ISO directory        | `/mnt/isos`           | ISO library (uploaded/scanned/managed from the UI)   |

Brand assets (`assets/logo.png`, `assets/banner.png`, `assets/menu.png`) are
baked into the image and served under `/assets/*`. `menu.png` is the iPXE
console background (logo top-centre on the web UI palette), with the text area
below it.

The **Settings** page (admins) edits the boot-menu options stored in
`settings.json` and served by `/api/settings`: boot timeout (default 30000 ms),
non-UEFI console resolution (default `1920x1080`), colour depth and palette
colours. UEFI clients always use the native GOP framebuffer; the resolution
setting is the fallback for legacy BIOS / non-UEFI consoles.

## Usage

The **ISO library** page is the single place to manage ISOs:

- **Scan** inspects an ISO with `7z` and records its detected OS/version/type.
- **Import** prepares it for booting (extracts kernel/initrd, or Windows media,
  into the data directory, or just registers it for `generic-iso`).
- **Un-import** removes the boot profile and extracted files while keeping the
  ISO and its metadata.
- **Disable** hides a profile from the boot menu.
- **Delete** asynchronously removes the ISO and its extracted boot files in a background worker, streaming progress into the activity sidebar.

The **Upload ISO** page takes a local ISO file or a direct `http(s)` URL to
download server-side. Fetched ISOs appear in the library and are scanned
automatically.

### Windows driver injection

For Windows images, tick **Inject Windows drivers** on the ISO's row before **Import** to add
drivers into `boot.wim` so WinPE can reach the install share over a non-e1000
NIC. Driver packages live in the **Drivers** page:

- Upload a `.zip` of `.inf`/`.sys`/`.cat` files; it becomes one package.
- The virtio NIC/storage drivers are auto-extracted from the `virtio-win` ISO
  already in the library on first use.
- Every package under the data directory's `drivers/` folder is injected into
  the imported `boot.wim` (all images) and loaded by `startup.bat` at boot.

## ISO adapters

The scanner detects known layouts and gives each a tailored boot route:

| Adapter           | Examples              | Boot route                                               |
| ----------------- | --------------------- | -------------------------------------------------------- |
| `pve-native`      | Proxmox VE            | kernel + initrd + ISO injected as `/proxmox.iso`         |
| `pbs-native`      | Proxmox Backup Server | kernel + initrd + ISO injected as `/proxmox.iso`         |
| `linux-casper`    | Ubuntu, Linux Mint    | kernel + initrd, ISO fetched over HTTP (`iso-url`)       |
| `clonezilla-live` | Clonezilla Live       | kernel + initrd, squashfs fetched over HTTP (`fetch=`)   |
| `windows`         | Windows 10/11 Setup   | wimboot + WinPE maps the SMB share and runs `setup.exe` (`acl allow execute always = yes` is required) |

**Any other ISO is importable.** With no known layout, the ISO falls back to
`generic-iso`: iPXE boots it directly over HTTP (`sanboot http://<host>/isos/<file>.iso`)
as a network block device.

The scan also reads the ISO's ISO9660 El Torito boot record. When present, the
`generic-iso` adapter is reported as **Ready to boot**; only images without a
valid boot catalog stay **Needs testing**.

## Building the iPXE binaries

`build-ipxe.sh` embeds `embed.ipxe` and re-enables `CONSOLE_FRAMEBUFFER` for
the BIOS build (iPXE disables it for BIOS by default). The background/logo in
`boot.ipxe` is drawn with `console --picture`, which needs a framebuffer
console:

- **UEFI** (`ipxe.efi`) uses the GOP framebuffer and shows the full menu with
  the logo top-centre.
- **Legacy BIOS** (`undionly.kpxe`) uses VESA VBE, which does not reliably leave
  text mode in QEMU/Proxmox VMs, so BIOS clients fall back to a text-only menu.

Rebuild only when `embed.ipxe` or the menu's graphical requirements change.

## Tests

```bash
python3 -m unittest test_metadata test_pbs_boot test_security
```

## Security

Hardening in place:

- The admin UI and every state-changing endpoint require HTTP Basic auth.
  `OLLY_PXE_USER`/`OLLY_PXE_PASSWORD` are bootstrap credentials; create the
  first local admin in **Users** and bootstrap auth is then disabled. Local
  accounts live in `users.sqlite3` (mode `0600`) with unique-salt `scrypt`
  hashes. The last enabled admin cannot be disabled or deleted.
- Filesystem access is constrained: filenames match a strict allow-list, archive
  extraction rejects absolute/`..` members, and served paths are confined to
  their root.
- URL fetch accepts only `http`/`https`, refuses loopback/link-local/unspecified
  targets (including redirects), and caps the download size.
- Responses carry `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`
  and a `Content-Security-Policy`; the `Server` header hides the Python version.
- Containers run with `no-new-privileges`.

By-design exposure (a homelab PXE server):

- Boot endpoints (`/boot.ipxe`, `/boot/*.ipxe`, `/isos/*`, `/bootfiles/*`,
  `/live/*`, `/windows/*`, `/assets/*`) are unauthenticated because PXE clients
  cannot send credentials — anyone on the LAN can read the ISO library.
- The admin UI is plain HTTP on the LAN, so Basic credentials are not encrypted
  in transit; put it behind a TLS reverse proxy if that matters.
- There is no login rate limiting or lockout.

## Repository layout

```
olly_pxe.py        HTTP server, ISO inspection, iPXE menu generation
Dockerfile         the single image used by all three services
docker-compose.yml pxe + tftp + smb stack
build-ipxe.sh      builds the TFTP iPXE boot binaries
dnsmasq-pxe.conf   TFTP-only dnsmasq config (no DHCP/DNS)
smb-pxe.conf       guest, read-only Samba share of Windows media (execute allowed for setup.exe)
embed.ipxe         source of the script embedded in the iPXE binaries
assets/            brand assets baked into the image (logo, banner, menu bg)
.env.example       documented configuration template
test_metadata.py   ISO detection/adapter unit tests
test_pbs_boot.py   boot-script and HTTP route tests
test_security.py   OWASP Top 10 regression tests (auth, traversal, XSS, SSRF, headers)
test_navigation.js admin UI test (Node.js, run from rendered HTML)
```
