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
- [Deployment](#deployment)
<!-- tocstop -->

## Layout

| Path | Contents |
| :--- | :--- |
| `olly_pxe.py`, `ollypxe/` | The application (standard library only) |
| `assets/` | Files served at runtime: logo, icons, iPXE menu backgrounds, `grub.efi` |
| `config/` | `dnsmasq-pxe.conf` and `smb-pxe.conf`, baked into the image at `/app/config/` |
| `ipxe/` | First-stage bootloader build: `build-ipxe.sh`, `embed.ipxe`, patches |
| `scripts/` | Developer tools (`generate_menu_png.py`, `generate_favicon.py`, `update_toc.py`); not part of the image |
| `tests/` | Test suite; see [tests/README.md](tests/README.md) |
| `Dockerfile`, `docker-compose.yml`, `.env.example` | One image, three services (`pxe`, `tftp`, `smb`) |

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
- After changing Samba configuration, reload or restart the service:
  ```bash
  docker compose restart smb
  # or signal without a restart
  docker compose kill -s HUP smb
  ```

### 5. Security guardrails
- **Client IP**: rate limiting and logging use `client_ip`. `X-Forwarded-For` (and `X-Forwarded-Proto`) are honored only when the direct peer is listed in `OLLY_PXE_TRUSTED_PROXIES` (empty by default); only the rightmost hop is parsed.
- **Login rate limiting**: 5 failed attempts per 300 s per (IP, username) (`LOGIN_RATE_LIMIT_MAX`, `LOGIN_RATE_LIMIT_WINDOW`) and `LOGIN_IP_RATE_LIMIT_MAX = 15` per IP across usernames, for the login form and HTTP Basic (`auth_locked()` / `record_auth_failure()` in `db.py`). Limited clients get `429`.
- **Sessions**: `session()` re-validates the user through `current_user()` on every request; call `invalidate_sessions(username)` whenever an account's password, enabled state or role changes.
- **No inline JavaScript**: the CSP forbids inline scripts and handlers. Use `data-click` / `data-submit` / `data-input` / `data-change` (with `data-args` as a JSON array) and register the function in `ACTIONS` in `app.js`.
- **Payload caps**: every mutating endpoint uses `body_length(handler, cap=...)` (64 KB for JSON and forms by default, larger only for uploads).
- **Unauthenticated writes** (netconsole, `POST /api/boots/log`, boot events) are rate limited per IP and size capped.
- **Outbound fetches** go through the guarded opener in `tasks.py`, which rejects loopback, link-local and private targets unless `OLLY_PXE_FETCH_ALLOW_PRIVATE` is set.
- **Boot milestones**: PXE chain events are stored through `record_boot()` in SQLite `boot_events` and exposed to authenticated users at `/api/boots`.

### 6. EFI handover and netconsole telemetry
- **EFI GOP handover**: every boot adapter issues `console --reset ||` immediately before `boot` to reset the EFI framebuffer state left by iPXE's graphical mode. Archiso profiles boot with `copytoram=auto console=tty0 earlycon=efifb` for a clean DRM/KMS takeover.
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

## Deployment

Build and start the stack on the host that will serve PXE clients:

```bash
cp .env.example .env     # set OLLY_PXE_HOST, OLLY_PXE_PASSWORD, paths
docker compose up -d --build
```

Install the iPXE binaries (`ipxe/build-ipxe.sh`) into `<data dir>/tftp/` and point your DHCP server's
next-server (option 66) and boot file name (option 67) at the host: `undionly.kpxe` for legacy BIOS clients,
`ipxe.efi` for UEFI clients.
