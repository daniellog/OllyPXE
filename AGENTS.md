<p align="center">
  <img src="assets/banner.png" alt="OllyPXE Banner" width="100%">
</p>

# OllyPXE agent instructions

Guidelines for automation agents and contributors working on this repository. Tests have their own, more
detailed rules in [tests/AGENTS.md](tests/AGENTS.md).

**Contents**

<!-- toc -->
- [Layout](#layout)
- [Core engineering directives](#core-engineering-directives)
  - [1. Working in the repository](#1-working-in-the-repository)
  - [2. Dependency philosophy](#2-dependency-philosophy)
  - [3. Asynchronous operations and the task engine](#3-asynchronous-operations-and-the-task-engine)
  - [4. Windows SMB permissions guardrail](#4-windows-smb-permissions-guardrail)
  - [5. Security guardrails](#5-security-guardrails)
  - [6. EFI handover and netconsole telemetry](#6-efi-handover-and-netconsole-telemetry)
- [Testing](#testing)
- [Security and quality tooling](#security-and-quality-tooling)
- [Test ISO](#test-iso)
- [Installation and packaging](#installation-and-packaging)
- [Deployment](#deployment)
  - [Versioning](#versioning)
<!-- tocstop -->

## Layout

| Path | Contents |
| :--- | :--- |
| `olly_pxe.py`, `ollypxe/` | The application (standard library only) |
| `assets/` | Files served at runtime: logo, icons, iPXE menu backgrounds, `grub.efi` |
| `config/` | `smb-pxe.conf` (rendered with local paths by `ollypxe/services.py`) and `dnsmasq-pxe.conf` (used by the split layout), baked into the image at `/app/config/` |
| `ipxe/` | First-stage bootloader build: `build-ipxe.sh`, `embed.ipxe`, patches; compiled into the image by the `Dockerfile` |
| `docs/` | Install guides per platform (`docs/install/`), `test-iso.md` and `troubleshooting.md` |
| `packaging/` | `linux/install.sh`, `proxmox/create-lxc.sh`, `unraid/olly-pxe.xml`, `portainer/templates.json` |
| `scripts/` | Developer tools (`generate_menu_png.py`, `generate_favicon.py`, `update_toc.py`); not part of the image |
| `tests/` | Test suite; see [tests/README.md](tests/README.md) |
| `Dockerfile`, `docker-compose.yml`, `docker-compose.split.yml`, `.env.example` | One all-in-one image. The default compose runs one host-network container; the split file runs it as `pxe`, `tftp` and `smb` containers |

Site-specific operations (hostnames, addresses, hypervisors, secret stores, deployment scripts) do not belong
in this repository. Keep them in your own infrastructure repository and configure OllyPXE through its
environment variables.

## Core engineering directives

### 1. Working in the repository
- **Branches**: do not push directly to the default branch; work on a branch and open a pull request.
- **Pre-commit cleanliness**: stage only the files you changed. Inspect `git status` and `git diff` before committing.
- **No secrets, no site data**: never commit credentials, tokens, private addresses or hostnames. Use the
  reserved documentation addresses (`192.0.2.0/24`) in examples and tests.
- **Licenses**: the project is Apache-2.0 (`LICENSE`). Do not add code, assets or binaries without a clear
  open-source license, and record any third-party component in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- **Documentation**: update the docs in the same change as the code. After editing a Markdown heading run
  `python3 scripts/update_toc.py` to refresh the tables of contents (a test fails when they are stale).
- **Keep the dedication**: do not remove the note about Olly from `NOTICE` or the end of `README.md`.

### 2. Dependency philosophy
- **Zero external pip packages**: `olly_pxe.py` and `ollypxe/*` must use the Python standard library only.
  Developer tools in `scripts/` and CI may use packages (for example Pillow).
- **System utilities**: the stack relies on container system tools (`7z`, `wimlib-imagex`, `dnsmasq`, `smbd`). Do not introduce Python wrappers when a system binary suffices.

### 3. Asynchronous operations and the task engine
- **Non-blocking**: filesystem-heavy actions (`deploy`, `scan`, `delete`, remote fetch) run in daemon background threads.
- **Task contract**: update state via `task(filename, state, message, progress)` in the global `TASKS` dictionary.
- **HTTP responses**: return `202 Accepted` with the initial task status as soon as a background job is dispatched.
- **Frontend**: progress goes to the sidebar activity log; do not add intrusive banner notifications. The UI's `pollStatus()` tracks `wasWorking` to refresh the page silently when operations finish.

### 4. Windows SMB permissions guardrail
- Extracted Windows media is written with mode `0644`. Samba maps Windows `GENERIC_EXECUTE` to the Linux execute bit, so without an override WinPE fails to run `setup.exe` with `Access is denied.`
- `config/smb-pxe.conf` must keep `acl allow execute always = yes` under `[isos]`.
- After changing Samba configuration, reload or restart the service. In the default install smbd is a child of the manager, so restart the container (`docker compose restart olly-pxe`) or the unit (`systemctl restart olly-pxe`). In the split layout:
  ```bash
  docker compose -f docker-compose.split.yml restart smb
  # or signal without a restart
  docker compose -f docker-compose.split.yml kill -s HUP smb
  ```

### 5. Security guardrails
- **Client IP**: rate limiting and logging use `client_ip`. `X-Forwarded-For` (and `X-Forwarded-Proto`) are honored only when the direct peer is listed in `OLLY_PXE_TRUSTED_PROXIES` (empty by default); only the rightmost hop is parsed.
- **Login rate limiting**: 5 failed attempts per 300 s per (IP, username) (`LOGIN_RATE_LIMIT_MAX`, `LOGIN_RATE_LIMIT_WINDOW`) and `LOGIN_IP_RATE_LIMIT_MAX = 15` per IP across usernames, for the login form and HTTP Basic (`auth_locked()` / `record_auth_failure()` in `db.py`). Limited clients get `429`.
- **Sessions**: `session()` re-validates the user through `current_user()` on every request; call `invalidate_sessions(username)` whenever an account's password, enabled state or role changes.
- **No inline JavaScript**: the CSP forbids inline scripts and handlers. Use `data-click` / `data-submit` / `data-input` / `data-change` (with `data-args` as a JSON array) and register the function in `ACTIONS` in `app.js`.
- **Payload caps**: every mutating endpoint uses `body_length(handler, cap=...)` (64 KB for JSON and forms by default, larger only for uploads).
- **Unauthenticated writes** (netconsole, `POST /api/boots/log`, boot events) are rate limited per IP and size capped.
- **Outbound fetches** go through the guarded opener in `tasks.py`, which rejects loopback, link-local and private targets unless `OLLY_PXE_FETCH_ALLOW_PRIVATE` is set.
- **First-run setup**: with no `OLLY_PXE_PASSWORD` and no admin account, every page redirects to `/setup`, which needs the one-time code from `first-run-code` (`db.setup_token()`); failures count toward `auth_locked()`. Never add a default password or a way to skip the code.
- **Boot milestones**: PXE chain events are stored through `record_boot()` in SQLite `boot_events` and exposed to authenticated users at `/api/boots`.

### 6. EFI handover and netconsole telemetry
- **EFI GOP handover**: every boot adapter issues a bare `console ||` immediately before `boot` (iPXE has no `--reset` option; an option-less `console` is the reset: `efifb_configure(NULL)` calls `efifb_fini()` and restores the saved mode) to reset the EFI framebuffer state left by iPXE's graphical mode. Archiso profiles boot with `copytoram=auto console=tty0 earlycon=efifb` for a clean DRM/KMS takeover.
- **Netconsole listener (UDP 6666)**: default Archiso arguments configure `netconsole=+@/,6666@{host}/` so early kernel `printk` output reaches the server before userspace starts.
- **Kernel logs**: datagrams are stored in SQLite `kernel_logs` (indexed by client IP and time, capped at 5000 rows) and queried through authenticated `GET /api/boots/logs` (`client_ip`, `limit`), with `POST /api/boots/log` as a fallback.

## Testing

Read [tests/AGENTS.md](tests/AGENTS.md) before touching tests. In short:

```bash
python3 -m unittest discover -s tests -v          # unit, API and simulated BIOS/UEFI chain tests
OLLY_PXE_E2E=1 python3 -m unittest tests.e2e.test_qemu_boot -v   # real QEMU boots (see tests/README.md for prerequisites)
```

Run the first command before every commit or pull request. The QEMU tests need QEMU, OVMF and locally built
iPXE binaries; CI runs them on every push.

## Security and quality tooling

Runtime stays dependency-free, but CI and release audits use standard tools:

```bash
ruff check .                                                          # lint
bandit -r olly_pxe.py ollypxe scripts/generate_menu_png.py -ll        # SAST
gitleaks detect --source .                                            # secrets, including history
hadolint Dockerfile                                                   # Dockerfile lint
```

## Test ISO

`ollypxe/boottest.py` (engine) and `ollypxe/vmprovider.py` (where the machine comes from) implement the **Test ISO** page. Rules:

- **One-shot, one client.** A test only ever replaces `/boot.ipxe` for the client it claimed (`script_override`), and only one test runs at a time. Never make it affect other clients, and keep the rule that virtual-machine tests accept only loopback (`vmprovider.local_addresses()`): a LAN machine must never be able to claim one.
- **Admins start tests**, through `POST_ADMIN` (CSRF-checked). Read access follows the normal login rule.
- **No shell, ever.** The QEMU command is a fixed argument list built from validated values (`firmware` is an enum, memory/CPUs/timeout are clamped integers, the profile must exist). Do not interpolate user text into it.
- **Evidence over screens.** The boot check comes from what the server saw; screen text only upgrades `delivered` to `booted`. Every line iPXE prints must be discarded before looking for guest text (`IPXE_LINE`): a live run once reported a booted guest while iPXE was still downloading the initrd.
- **Interactive machines outlive the verdict.** A failed or stuck boot check must not stop the machine (the user is watching the console); only Stop, a shut down, or its time limit (`max_runtime`, set by the user within `vmprovider.limits()`) end it. Console input is whitelisted in `vmprovider.KEYS`/`qmp_input_events`; never forward free text to QMP.
- **The sandbox is a security boundary; do not weaken it.** The ISO runs untrusted code. `LocalQemu` must keep: the isolated network by default (`restrict=on`, reaching only the two `guestfwd` forwards to `10.0.2.100`), an unprivileged user (`drop_target`), an empty environment (OllyPXE's own holds its secrets), a private `0700` work folder, `-nodefaults` with the minimal device list, `-sandbox on`, and the `prlimit` caps plus the memory and disk checks (`preflight`). Anything that adds a device, a host path, a forward, an environment variable or a capability needs a stated reason and a test in `SandboxTests`. The `open` network and `OLLY_PXE_VM_SANDBOX=off` are explicit, documented, user choices, never defaults.
- **Scripts for a test machine name its own address.** The isolated network cannot route `OLLY_PXE_HOST`, so while answering a claimed test client `config.HOST_OVERRIDE` makes every generated script use `vmprovider.GUEST_HOST`. New code that builds a URL for the client must use `config.advertised_host()`, not `config.HOST`. The boot files' last-resort `chain tftp://${next-server}/olly.ipxe` (see `ipxe/embed.ipxe`) is how the isolated machine finds the server; keep it.
- **A new hypervisor is a new provider class** in `vmprovider.py` (`available`, `start`, `alive`, `screenshot`, `stop`, `manages_vm`, `screenshots`); the engine does not change.
- Tests: `tests/test_boottest.py` (no VM needed) and `tests/e2e/test_vm_boot_tests.py` (real QEMU, opt-in).

## Installation and packaging

The project is meant to be installed by people who are not technical, so the install paths are part of the product:

- `docker-compose.yml` must work with **no** `.env` and no edits (`tests/test_packaging.py` checks this). Every `${VAR}` needs a default.
- `ollypxe/services.py` owns the built-in TFTP/proxy-DHCP/SMB. Keep dnsmasq file names with their extension (dnsmasq appends `.0` to bare names), keep every writable path under `OLLY_PXE_RUN_DIR`, `/tmp` or a tmpfs, and never overwrite files the user put in the data directory.
- Proxy DHCP is **opt-in** (`OLLY_PXE_PROXY_DHCP`). Never enable it by default and never run it on a production network while testing; use an isolated Docker network and `tests/tools/pxe_client_probe.py`.
- A new `OLLY_PXE_*` variable needs a row in the README configuration table; installer, compose, Unraid and Portainer files may only set variables the program reads (a test enforces it).
- `packaging/linux/install.sh` downloads only files that `.github/workflows/release.yml` publishes, and verifies them against `SHA256SUMS`.
- Anything you cannot run (Unraid, Portainer, a real Proxmox host, real-LAN proxy DHCP) must be called out as untested in the change description.

## Deployment

The default install is a single container; see the [install guides](docs/install/docker.md). To run a checkout:

```bash
docker build -t olly-pxe:local .                  # the first build compiles iPXE and takes several minutes
OLLY_PXE_IMAGE=olly-pxe:local docker compose up -d
docker compose logs olly-pxe | grep "Setup code"
```

Then point your DHCP server at the host (`OLLY_PXE_PROXY_DHCP=on`, or next-server / option 66 and boot file name /
option 67: `undionly.kpxe` for legacy BIOS clients, `ipxe.efi` for UEFI clients). **Network setup** in the web page
shows the exact values. The three-container layout is `docker-compose.split.yml`.

### Versioning

`VERSION` (semantic version, no `v`) is the single source of truth; `ollypxe/version.py` reads it and lets
`OLLY_PXE_VERSION` override it for images built from a release tag. Bump `VERSION` in the same change as any
user-visible change. A release is a `v<VERSION>` tag; `.github/workflows/release.yml` fails if the tag and `VERSION`
disagree. Keep `VERSION` in the release tarball, the image and `install.sh` copies.
