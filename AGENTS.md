<p align="center">
  <img src="assets/banner.png" alt="OllyPXE Banner" width="100%">
</p>

# OllyPXE Agent Instructions & Operational Directives

Autonomous engineering guidelines for HomeLAN AI subagents and operators maintaining `/opt/OllyPXE`.

---

## Fleet Role & Infrastructure Placement

| Host / Target | Address / Endpoint | Purpose / Function |
| :--- | :--- | :--- |
| **`example-pxe`** | `192.0.2.53` | Production Docker host executing OllyPXE stack (`pxe`, `tftp`, `smb`). Port `16001`. |
| **`router.example.lan`** | `192.0.2.1` | OPNsense gateway; authoritative DHCP providing Option 66 (`192.0.2.53`) and Option 67 (`ipxe.efi` / `undionly.kpxe`). |
| **`python.example.lan`** | `192.0.2.23` | Proxmox VE hypervisor hosting automated boot testing VMs: VM 129 (`pxe-test`) and VM 131 (`legion-s7-16arha7`, UEFI OVMF). |
| **`infra.example.lan`** | `192.0.2.26` | Control node; runs deployment scripts and OCR test verification tools. |
| **`vault.example.lan`** | `https://vault.example.com` | OpenBao secrets vault. Namespace: `secret/example/olly-pxe`. |

---

## Core Engineering Directives

### 1. Repository Path & Branching
- **Canonical Repository**: Work strictly in `/opt/OllyPXE`. Never modify files in `/opt/gitea/*`.
- **Branch Discipline**: Active development baseline is `dev`. Never push directly to `main`.
- **Pre-commit Cleanliness**: Stage only target files. Inspect `git status` and `git diff` before committing.

### 2. Dependency Philosophy
- **Zero External PIP Packages**: `olly_pxe.py` and `ollypxe/*` must use the Python standard library only.
- **System Utilities**: Relies on host/container system tools (`7z`, `wimlib-imagex`, `dnsmasq`, `smbd`). Never introduce Python wrapper packages when system binaries suffice.

### 3. Asynchronous Operations & Task Engine
- **Non-blocking Operations**: All filesystem-heavy actions (`deploy`, `scan`, `delete`, `remote fetch`) must execute in daemon background threads.
- **Task Contract**: Update state via `task(filename, state, message, progress)` in the global `TASKS` dictionary.
- **HTTP Responses**: Return HTTP `202 Accepted` with initial task status payload immediately upon dispatching background jobs.
- **Frontend Interaction**:
  - Direct progress updates to the sidebar activity log.
  - Do not create intrusive top-screen banner notifications.
  - The UI uses `pollStatus()` tracking `wasWorking` to trigger silent page refresh when operations conclude.

### 4. Windows SMB Permissions Guardrail
- Extracted Windows media files are written with mode `0644`.
- Samba maps Windows `GENERIC_EXECUTE` to the Linux execute bit (`x`). Without permission overrides, WinPE fails to execute `setup.exe` with `Access is denied.`
- **Mandatory Configuration**: `smb-pxe.conf` must preserve `acl allow execute always = yes` under `[isos]`.
- When modifying Samba configurations, reload or restart the service:
  ```bash
  docker restart olly-pxe-smb
  # Or signal without container restart:
  docker kill -s HUP olly-pxe-smb
  ```

### 5. Reverse Proxy Trust & Security Guardrails
- **Client IP Resolution**: Rate limiting and logging use `client_ip(handler)`. `X-Forwarded-For` is only honored if `handler.client_address[0]` matches `OLLY_PXE_TRUSTED_PROXIES` (default: `192.0.2.3` NPMplus). Unmatched requests fall back to direct socket IP, and only the rightmost hop is parsed.
- **Login Rate Limiting**: Enforces max 5 failed attempts per 300-second sliding window per (IP, username) (`LOGIN_RATE_LIMIT_MAX = 5`, `LOGIN_RATE_LIMIT_WINDOW = 300`) and `LOGIN_IP_RATE_LIMIT_MAX = 15` per IP across usernames. Applies to `/login` and HTTP Basic (`auth_locked()` / `record_auth_failure()` in `db.py`). Rate-limited clients receive HTTP `429 Too Many Requests`.
- **Sessions**: `session()` re-validates the user via `current_user()` on every request; call `invalidate_sessions(username)` whenever an account's password, enabled state or role changes.
- **No Inline JS**: The CSP forbids inline scripts/handlers. Use `data-click`/`data-submit`/`data-input`/`data-change` (+ `data-args` JSON) and register the function in `ACTIONS` in `app.js`.
- **Tests**: Tests import `tests/pxe_compat.py` (flat test-only namespace; assignments propagate to every `ollypxe` module). Production code must never reference it.
- **Payload Caps**: All mutable endpoints must use `body_length(handler, cap=...)` to guard against unbounded payloads (default 64 KB for JSON/forms, 16 MB for driver uploads).
- **Boot Milestones**: PXE boot chain events (`boot.ipxe`, kernel/initrd fetch, sanboot) are tracked via `record_boot()` in SQLite `boot_events` and exposed to authenticated users at `/api/boots`.

### 6. EFI Handover & Remote Netconsole Telemetry
- **EFI GOP Handover & Kernel Boot**: All boot adapters issue `console --reset ||` immediately prior to `boot` to reset the EFI GOP framebuffer state from iPXE graphical mode. Archiso profiles boot directly with `copytoram=auto console=tty0 earlycon=efifb` for seamless DRM/KMS framebuffer takeover.
- **Netconsole Listener (UDP:6666)**: Default Archiso kernel arguments configure `netconsole=+@/,6666@{host}/` to capture early kernel printk messages over UDP directly from booting clients before userspace starts.
- **Kernel Log Storage & Querying**: Datagrams are stored in SQLite `kernel_logs` (indexed by client IP and timestamp, capped at 5000 rows) and queryable via authenticated `GET /api/boots/logs` (supports `client_ip` and `limit`) and fallback `POST /api/boots/log`.

---

## Automated PXE Boot Verification

HomeLAN provides dedicated Proxmox test VMs on `python.example.lan` (`192.0.2.23`):
- **VM 129 (`pxe-test`)**: Standard test VM (OVMF/UEFI, 8 GB RAM, net boot first).
- **VM 132 (`pxe-test-bios`)**: Legacy BIOS (SeaBIOS, i440fx, `vga: std`, 8 GB RAM, 20 GB disk, net boot first). The only legacy-BIOS hardware coverage; UEFI-only targets (CachyOS archiso loopback) are skipped on it.
- **VM 131 (`legion-s7-16arha7`)**: UEFI/OVMF, TPM 2.0 reference test VM.

### Automated Test Harness

The automated test runner `/opt/OllyPXE/scripts/test_vm129_distros.py` isolates a single target profile in `/var/lib/olly-pxe/profiles.json` on `192.0.2.53`, starts the VM, polls screendumps from `qm monitor`, and validates successful boot via OCR:

```bash
# Test all verified distributions on every VM in DEFAULT_VMIDS (firmware read from `qm config`; 129 and 131 are UEFI, 132 is legacy BIOS); exits non-zero on any FAIL
python3 /opt/OllyPXE/scripts/test_vm129_distros.py

# Only one firmware type, or one VM
python3 /opt/OllyPXE/scripts/test_vm129_distros.py --firmware bios
python3 /opt/OllyPXE/scripts/test_vm129_distros.py --vmid 131

# Test a single distribution profile
python3 /opt/OllyPXE/scripts/test_vm129_distros.py --vmid 131 --slug cachyos-desktop-linux-260809

# Dry-run validation (SSH, VM firmware, deployed profiles, TFTP undionly.kpxe/ipxe.efi, /healthz; touches no VM)
python3 /opt/OllyPXE/scripts/test_vm129_distros.py --vmid 131 --dry-run
```

A target passes only when OCR shows the installer **and** `/api/boots` shows `ipxe-menu`, `select` and a transfer for the run (export `OLLY_PXE_PASSWORD` for the milestone check; without it the result is OCR-only and marked `n/a`). Add new installer families to `TARGETS` and to `PROFILES` in `tests/test_boot_chain.py`.

### Test Instructions

Test layout, the VM test environment variables and troubleshooting are in `tests/README.md`; the rules agents must follow when adding or changing tests (which tests each kind of change needs, isolation, when VM tests may be run) are in `tests/AGENTS.md`. Read it before touching tests. VM tests are opt-in (`OLLY_PXE_VM_TESTS=1`) and reboot VMs while rewriting production `profiles.json`: only run them when asked, after `--dry-run`.

```bash
OLLY_PXE_VM_TESTS=1 python3 -m unittest tests.test_vm_boot -v   # real VMs, both firmware types
```

### Hermetic Chain Tests

`tests/test_boot_chain.py` + `tests/ipxe_sim.py` replay the iPXE chain for `pcbios` and `efi` against a real server. Any change to `adapters.py`, `menu.py` or boot routes must keep them green; a new boot adapter needs a fixture profile there. They cannot replace the VM run, they catch missing files, wrong URLs/arguments and firmware-specific mistakes without hardware.

### Manual Testing Procedure

```bash
# 1. Start the PXE test VM
ssh root@192.0.2.23 "qm start 131"

# 2. Monitor and send key sequences
# Hotkeys (A=All, O=OS, U=Utilities, L=Local, F=Firmware) switch categories.
# In iPXE, Enter immediately boots the category default item.
# To navigate to non-default items, send category key, Down arrows, then Return:
ssh root@192.0.2.23 "qm sendkey 131 o && qm sendkey 131 down && qm sendkey 131 ret"

# 3. Capture screen and run OCR on infra node
ssh root@192.0.2.23 'echo "screendump /tmp/pxe-boot.ppm" | qm monitor 131 && ppmtojpeg /tmp/pxe-boot.ppm > /tmp/pxe-boot.jpg'
scp root@192.0.2.23:/tmp/pxe-boot.jpg /tmp/pxe-boot.jpg
tesseract /tmp/pxe-boot.jpg /tmp/pxe-ocr-result && cat /tmp/pxe-ocr-result.txt
```

---

## Deployment & Production Updates

Deploy verified changes from the repository to the live network boot container on `example-pxe`:

```bash
/opt/example-infra/scripts/update-ollypxe.sh
```

---

## Secrets Management

- **OpenBao Vault Path**: `secret/example/olly-pxe`
- **Retrieval**: Use least-privilege tokens or AppRole authorization via `infra.example.lan`:
  ```bash
  eval "$(bin/vault-env.sh)"
  ```
- **Rules**: Never print, commit, or log secret values. Never hardcode credentials into `.env`, scripts, or test fixtures.

---

## Mandatory Verification Suite

Run regression tests before committing or submitting pull requests:

```bash
python3 -m unittest discover -s tests -v
```

---

## Security & Scanning Tooling (CI/CD)

The project enforces zero-external-pip dependencies at runtime, but uses standard security analysis and linting in CI pipelines and pre-release audits:

- **SAST (Bandit)**: Scans for shell injection, unsafe deserialization, and insecure stdlib usage:
  ```bash
  bandit -r olly_pxe.py ollypxe generate_menu_png.py -ll
  ```
- **Linter & Style (Ruff)**: Fast Python linting and syntax validation:
  ```bash
  ruff check .
  ```
- **Secret Detection (Gitleaks)**: Scans commit history and working tree for accidental credentials or private tokens:
  ```bash
  gitleaks detect --no-git
  ```
- **Container & Dockerfile Security (Hadolint / Trivy)**: Verifies container build definitions and scans base images:
  ```bash
  hadolint Dockerfile
  trivy image olly-pxe:latest
  ```

---

## Target Catalog Verification Status (Proxmox python.example.lan)

| Operating System / Image | Adapter | Status | Verification Notes |
| :--- | :--- | :--- | :--- |
| **CachyOS Desktop Linux (260809)** | `archiso` | **Verified** | Verified HTTP boot with `BOOTIF=01-${netX/mac:hexhyp}` for interface DHCP autoconfiguration, mounting `airootfs.sfs` over HTTP and launching KDE Plasma session (37s on VM 131). |
| **Ubuntu Desktop 24.04.4 LTS** | `linux-casper` (casper-cifs) | **Verified** | Verified boot via iPXE Casper CIFS loopback hook, launching GNOME desktop shell (54s on VM 131). |
| **Ubuntu Server 24.04.5 LTS** | `linux-casper` (casper-cifs) | **Verified** | Verified live installer netboot with dynamic CIFS ISO loop-mount hook (`casper-cifs-hook.cpio`), avoiding tmpfs RAM exhaustion and launching Subiquity interactive installer (67s on VM 131). |
| **Linux Mint 22.3 Cinnamon** | `casper-cifs` | **Verified** | Verified Casper CIFS loopback boot to live Cinnamon desktop (66s on VM 131). |
| **Fedora Workstation 44** | `dracut-cifs` | **Verified** | Extended layout parser to support `boot/x86_64/loader/{linux,initrd}` and `liveos/squashfs.img`. Verified boot to live desktop (45s on VM 131). |
| **Bazzite Deck / AMD** | `dracut-cifs` | **Verified** | Verified Dracut CIFS live boot adapter to Steam Deck live environment (56s on VM 131). |
| **Debian 13.7.0 Netinst** | `debian-installer` | **Verified** | Verified boot via loop hook CPIO injection (`usr/lib/debian-installer-startup.d/S05mount-iso` and `loop.ko`). Preserves merged `/usr`, auto-mounts ISO to `/cdrom`, passes `cdrom-detect`, configures DHCP, and reaches installer language setup (92s on VM 131). |
| **Windows 11 (25H2 x64)** | `windows` (wimboot) | **Verified** | Wimboot with VirtIO driver injection (`netkvm`, `vioscsi`, `viostor`). `startup.bat` uses `find` for IPv4 carrier detection and mounts `\\192.0.2.53\isos` to `Z:` automatically, launching Windows Setup GUI unattended. |
| **Proxmox VE 9.2-1** | `pve-native` | **Verified** | Native initrd ISO boot to PVE GUI installer. Requires >= 8192MB VM RAM under UEFI to avoid EFI out-of-resources allocation failure. |
| **Clonezilla Live 3.3.1-35** | `clonezilla-live` | **Verified** | Verified HTTP fetch of vmlinuz and initrd with `toram` parameter, reaching NCHC curses backup/restore menu. |
