<p align="center">
  <img src="assets/logo.png" alt="OllyPXE" width="220">
</p>

# OllyPXE

Self-hosted network boot manager for the OllyPXE homelab. It presents an iPXE
menu that chain-loads installers (Proxmox VE/PBS, Ubuntu, Mint, Clonezilla,
Windows Setup) and serves the matching kernel, initrd and installation media over
HTTP, TFTP and SMB. Rebranded from the original HomeLAN PXE setup; runs at
**192.0.2.53**.

This repository is a Docker application. It used to run directly on an LXC
container (`CT 204`) with three systemd units; it now ships as one image and a
three-service Compose stack on a Docker-enabled LXC. The IP address is
unchanged, so OPNsense needs no edits.

## How it works

```
 PXE client (BIOS/UEFI)
        │  1. DHCP  ─────────────►  OPNsense            (only DHCP server)
        │  2. TFTP  ─────────────►  dnsmasq :69/udp     (serves iPXE binaries)
        │  3. HTTP  ─────────────►  olly-pxe :16001     (menu + kernels + ISOs)
        │  4. SMB   ─────────────►  smbd :445           (Windows install media)
        ▼
   installer boots
```

1. **OPNsense** hands out the DHCP lease and boots clients from the network. It
   is the *only* DHCP server; the stack never answers DHCP.
2. The DHCP options point the client at `192.0.2.53` for TFTP. **dnsmasq** serves
   two binaries from `/var/lib/olly-pxe/tftp`:
   - `undionly.kpxe` – legacy BIOS boot
   - `ipxe.efi` – 64-bit UEFI boot

   Both binaries have a small script embedded (`embed.ipxe`) that chains
   `http://192.0.2.53:16001/boot.ipxe`.
3. The **olly-pxe** Python service (standard library only, no pip packages)
   serves the iPXE menu, the extracted kernels/initrds and the ISO files, and
   provides an admin UI at `http://192.0.2.53:16001/`.
4. For Windows Setup, **smbd** exposes the extracted install media as the guest
   share `\\192.0.2.53\isos`. A WinPE script maps the share and runs `setup.exe`.

DHCP, TFTP and HTTP are three different protocols on two different hosts
(OPNsense for DHCP, this stack for TFTP + HTTP + SMB), which is why the stack
contains more than one container.

## The stack

`docker-compose.yml` runs three containers from a single image
(`olly-pxe:latest`):

| Service | Container           | Purpose                         | Published        | Network     |
| ------- | ------------------- | ------------------------------- | ---------------- | ----------- |
| `pxe`   | `olly-pxe`          | HTTP menu, API, admin UI        | `16001/tcp`      | bridge      |
| `tftp`  | `olly-pxe-tftp`     | dnsmasq TFTP server             | `69/udp`         | host        |
| `smb`   | `olly-pxe-smb`      | Samba share of Windows media    | `139`, `445/tcp` | bridge      |

The `tftp` service uses host networking so dnsmasq binds the container's own
`eth0` (and UDP 69) exactly like the old systemd unit did. The other two use the
normal bridge network and publish their ports.

Persistent state lives on the **host**, not in the containers, so recreating or
upgrading the stack never loses data:

| Docker host path (LXC)   | Container path        | Contents                                              |
| ------------------------ | --------------------- | ----------------------------------------------------- |
| `/var/lib/olly-pxe`      | `/var/lib/olly-pxe`   | `profiles.json`, `metadata.json`, `bootfiles/`, `windows/`, `assets/`, `tftp/` |
| `/mnt/isos`              | `/mnt/isos`           | ISO library (uploaded/scanned/managed from the UI)    |

On the Proxmox node those LXC paths are bind mounts of
`/Tank/Files/olly-pxe/data` and `/Tank/Files/template/iso`. The Compose
`source:` paths must be the *LXC* paths, not the `/Tank` paths, because the
Docker daemon lives inside the LXC and cannot see the node's filesystem.

Brand assets (`assets/logo.png`, `assets/banner.png`, `assets/menu.png`) are
baked into the image by `Dockerfile` and served under `/assets/logo.png`,
`/assets/banner.png` and `/assets/menu.png`. `menu.png` is the iPXE console
background: logo top-centre on the web UI palette (`--bg #0b1220`,
`--accent #4cc2e0`), with the text area below it.
User-uploaded runtime assets (e.g. `wimboot`) still live in the host data
directory under `/var/lib/olly-pxe/assets/`.

## Configuration

Copy `.env.example` to `.env` on the Docker host. All settings are environment
variables:

| Variable                  | Default                       | Meaning                                         |
| ------------------------- | ----------------------------- | ----------------------------------------------- |
| `OLLY_PXE_PASSWORD`       | *(required)*                  | Admin UI password                               |
| `OLLY_PXE_USER`           | `admin`                       | Admin UI username                               |
| `OLLY_PXE_HOST`           | `192.0.2.53`                   | Address advertised in generated iPXE scripts    |
| `OLLY_PXE_PORT`           | `16001`                       | Public HTTP port                                |
| `OLLY_PXE_DATA_DIR`       | `/var/lib/olly-pxe`           | Docker-host data directory (LXC bind mount)     |
| `OLLY_PXE_ISO_DIR_HOST`   | `/mnt/isos`                   | Docker-host ISO directory (LXC bind mount)      |
| `OLLY_DOCKER_LOG_DIR`     | `/var/lib/docker/containers`  | Docker's container-state dir, mounted read-only |

The app also reads `OLLY_PXE_ROOT` and `OLLY_PXE_ISO_DIR` (set by Compose to
the in-container paths `/var/lib/olly-pxe` and `/mnt/isos`).

### Secrets

The reserved OpenBao KV-v2 namespace for this repository is
`secret/example/olly-pxe`. It holds `OLLY_PXE_PASSWORD`. Never commit, log or
paste the value; render it into `.env` on the host only, or let the provisioner
write it from OpenBao. `.env` is gitignored.

## Deploy

On the Docker LXC host:

```bash
git clone -b dev git@git.example.lan:<owner>/olly-pxe.git /opt/olly-pxe
cd /opt/olly-pxe

# Render secrets from OpenBao (read-only token), never from Git.
umask 077
printf 'OLLY_PXE_PASSWORD=%s\n' "$(bao kv get -field=OLLY_PXE_PASSWORD secret/example/olly-pxe)" > .env

docker compose up -d --build
docker compose ps
curl -fsS http://127.0.0.1:16001/healthz
```

Updating later:

```bash
cd /opt/olly-pxe && git pull && docker compose up -d --build
```

The image is built on the host from `Dockerfile`. It is based on
`python:3.13-slim-bookworm` and adds:

- `p7zip-full` – the app inspects and extracts ISO contents with `7z`
- `util-linux` – `prlimit` sandboxes every `7z` invocation
- `dnsmasq` – TFTP container
- `samba` – SMB container

### iPXE boot binaries

The TFTP root (`/var/lib/olly-pxe/tftp/`) holds `undionly.kpxe` (BIOS) and
`ipxe.efi` (x86-64 UEFI). They are not part of the Docker image, so they are
built separately and copied onto the host:

```bash
./build-ipxe.sh   # needs git, make, gcc, binutils, perl, liblzma-dev
scp build/undionly.kpxe build/ipxe.efi root@192.0.2.53:/var/lib/olly-pxe/tftp/
```

`build-ipxe.sh` embeds `embed.ipxe` and re-enables `CONSOLE_FRAMEBUFFER` for
the BIOS build (iPXE disables it for BIOS by default).

The background/logo in `boot.ipxe` is drawn with `console --picture`, which
needs a framebuffer console:

- **UEFI** (`ipxe.efi`) uses the GOP framebuffer and shows the full menu with
  the logo top-centre.
- **Legacy BIOS** (`undionly.kpxe`) uses VESA VBE, which does not reliably
  leave text mode in QEMU/Proxmox VMs, so BIOS clients fall back to a
  text-only menu (no logo). Test the graphical menu with a UEFI (OVMF) VM.

Rebuild only when `embed.ipxe` or the boot menu's graphical requirements change.

## Operating the service

- Admin UI: `http://192.0.2.53:16001/` (HTTP basic auth).
- Health probe: `GET /healthz` returns `ok` with no auth.
- iPXE menu: `GET /boot.ipxe` (no auth – PXE clients cannot send credentials).
- Logs: `docker compose logs -f pxe`.
- Restart: `docker compose restart pxe` (or the whole stack with no service
  argument).

The **ISO library** page is the single place to manage ISOs. **Scan** inspects an
ISO with `7z` and records its type; **Import** prepares it for booting (extracts
the kernel/initrd, and Windows media, into the host data directory, or just
registers it for `generic-iso`). Once imported, **Import** is disabled and
**Un-import** removes the boot profile and extracted files while keeping the ISO
and its scan metadata in the library. **Disable** keeps the profile but hides it
from the boot menu; **Delete** removes the ISO file as well.

For Windows images, tick **Inject Windows drivers** before **Import** to add
drivers (virtio NIC/storage) into `boot.wim` so WinPE can reach the install
share over a non-e1000 NIC. Drivers are taken from `/var/lib/olly-pxe/drivers/`
(one folder per package, containing its `.inf`/`.sys`/`.cat`); the virtio
packages are auto-extracted from the `virtio-win` ISO in the library on first
use. Add any other driver package there and it is injected too.

The **Upload ISO** page takes a local ISO file, or a direct **http(s) URL** to
download one server-side (the filename is taken from the URL path and the same
size cap applies). Fetched ISOs appear in the library and are scanned
automatically. Only `http`/`https` is accepted; the server will fetch any host it
can reach, so keep the admin UI password-protected and off untrusted networks.

Every button gives immediate feedback: the pressed row disables its buttons and
shows live progress (`Import`/`Scan`). Actions are logged, so the status page's
**Service log** (newest first, scrollable) and `docker compose logs -f pxe` show
the same history of recent actions (scan, import, un-import, enable/disable,
rename, delete, upload, URL fetch). Import and scan run as background tasks.

Inside a container there is no systemd, so the status page reports the service
as `active` and shows the container's own log. The log is read from the
read-only `/docker-logs` mount of the host's Docker container-state directory
(the `pxe` service is pinned to the `json-file` log driver for this), so the
Docker socket is never exposed to the app. The UI's "restart service" control
still reports that service control is unavailable; use `docker compose restart
pxe` on the host instead.

## ISO adapters

The UI detects known layouts and gives them a tailored boot route:

| Adapter           | Examples                    | Boot route                                             |
| ----------------- | --------------------------- | ------------------------------------------------------ |
| `pve-native`      | Proxmox VE 9                | kernel + initrd + ISO injected as `/proxmox.iso`       |
| `pbs-native`      | Proxmox Backup Server       | kernel + initrd + ISO injected as `/proxmox.iso`       |
| `linux-casper`    | Ubuntu, Linux Mint          | kernel + initrd, ISO fetched over HTTP (`iso-url`)     |
| `clonezilla-live` | Clonezilla Live             | kernel + initrd, squashfs fetched over HTTP (`fetch=`) |
| `windows`         | Windows 10/11 Setup         | wimboot + WinPE maps the SMB share and runs `setup.exe`|

**Any other ISO is importable.** When no known layout is detected, the ISO falls
back to the `generic-iso` adapter: iPXE boots the ISO directly over HTTP
(`sanboot http://192.0.2.53:16001/isos/<file>.iso`), reading it as a network block
device. This is how Bazzite/Fedora and any other bootable ISO can be imported
without a bespoke adapter.

The scan also reads the ISO's ISO9660 El Torito boot record (the two sectors a
bootable image uses to describe its boot catalog). When that record is present —
which is exactly what iPXE `sanboot` needs to chain the boot image — the
`generic-iso` adapter is reported as **Ready to boot**. Only images without a
valid boot catalog stay **Needs testing**. A known adapter whose contract cannot
be proven also falls back to `generic-iso` instead of being rejected.

OS name and version are read from the image itself where possible, in order:
`.disk/info`, `.treeinfo`, `os-release`, `.discinfo`, `arch/version`
(Arch), `.alpine-release` (Alpine), the ISO9660 volume label (read straight from
the primary volume descriptor), and the Windows WIM XML. The filename is only a
last resort and is labelled as a hint.

## Networking and the static IP

The stack is pinned to **192.0.2.53/16** with gateway `192.0.2.1` so existing
OPNsense DHCP/DNS configuration and the embedded `192.0.2.53:16001` address in
the iPXE binaries both keep working. If the IP ever changes, both
`OLLY_PXE_HOST` and the embedded `embed.ipxe` script (then the rebuilt
`undionly.kpxe`/`ipxe.efi`) must be updated.

An OPNsense configuration backup taken before the DHCP switchover is kept
outside Git under `backups/` (mode `0600`). To revert DHCP handling, restore the
saved `dhcp_boot` filename and server address through the OPNsense Dnsmasq API,
or restore the whole backed-up configuration in the OPNsense UI.

## Repository layout

```
olly_pxe.py        HTTP server, ISO inspection, iPXE menu generation
Dockerfile         the single image used by all three services
docker-compose.yml pxe + tftp + smb stack
dnsmasq-pxe.conf   TFTP-only dnsmasq config (no DHCP/DNS)
smb-pxe.conf       guest, read-only Samba share of Windows media
embed.ipxe         source of the script embedded in the iPXE binaries
assets/            brand assets baked into the image (logo, banner, menu bg)
.env.example       documented configuration template
test_metadata.py   ISO detection/adapter unit tests
test_pbs_boot.py   boot-script and HTTP route tests
test_security.py   OWASP Top 10 regression tests (auth, traversal, XSS, SSRF, headers)
test_navigation.js admin UI test (Node.js, run from rendered HTML)
```

## Tests

```bash
python3 -m unittest test_metadata test_pbs_boot test_security
```

## Security

Hardening in place:

- The admin UI and every state-changing endpoint require HTTP Basic auth.
  `OLLY_PXE_USER` and `OLLY_PXE_PASSWORD` are bootstrap credentials only: use
  **Users** to create the first local admin, then bootstrap auth is disabled.
  Local accounts live in `/var/lib/olly-pxe/users.sqlite3` (mode `0600`), with
  unique-salt `scrypt` password hashes; account data is persistent and ignored
  by Git. The last enabled local admin cannot be disabled or deleted.
- All filesystem access is constrained: filenames match a strict allow-list
  regex, archive extraction rejects absolute/`..` members, and served paths are
  resolved and confined to their root.
- URL fetch accepts only `http`/`https`, refuses loopback/link-local/unspecified
  targets (including redirects), and caps the download size.
- Responses carry `X-Content-Type-Options`, `X-Frame-Options`,
  `Referrer-Policy` and a `Content-Security-Policy`, and the `Server` header
  hides the Python version.
- Containers run with `no-new-privileges`; secrets live only in OpenBao and the
  host `.env` (mode `0600`).

Accepted, by-design exposure (a homelab PXE server):

- The boot endpoints (`/boot.ipxe`, `/boot/*.ipxe`, `/isos/*`, `/bootfiles/*`,
  `/live/*`, `/windows/*`, `/assets/*`) are unauthenticated because PXE clients
  cannot send credentials; anyone on the LAN can read the ISO library.
- The admin UI is plain HTTP on the LAN, so Basic credentials are not encrypted
  in transit. Put it behind a TLS reverse proxy if that matters.
- There is no login rate limiting or lockout.

## History

OllyPXE was rebranded from the original HomeLAN PXE codebase. Previously it ran in
LXC `CT 204` on the `python.example.lan` Proxmox node with three systemd units
(`example-pxe`, `dnsmasq`, `smbd`). It was migrated to a Docker-enabled LXC
created with the Proxmox VE community `docker.sh` helper, reusing the same
host bind mounts and the same static IP. The old container was destroyed after
the stack came up.