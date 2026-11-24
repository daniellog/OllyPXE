# Agent instructions: tests

Read this before changing code under `ollypxe/`, `olly_pxe.py`, the Docker/Samba/dnsmasq files or anything in `tests/`. Human-oriented detail is in [README.md](README.md).

## Always

1. Run `python3 -m unittest discover -s tests` before you finish, and `ruff check .`. Use a Python that has `hashlib.scrypt` (not macOS system Python). The only acceptable failure on macOS is `test_output_and_time_limits` (needs `prlimit`).
2. Every behaviour change or bug fix gets a test that fails without it. Put it in the existing file for that area; do not create parallel files that repeat cases.
3. Never leave a test that writes outside a temp directory. Patch `ROOT` and `AUTH_DB` together, plus whichever of `ISOS`, `BOOT`, `WINDOWS`, `ASSETS`, `PROFILES`, `SETTINGS`, `METADATA` the code under test uses.
4. Clear shared module state your test dirties (`SESSIONS`, `LOGIN_ATTEMPTS`, `IP_FAILURES`, `RATE_BUCKETS`). The per-IP rate limiters make order-dependent failures if you do not.
5. Do not use `time.sleep` to wait for threads or servers; shut servers down in `tearDown`/`addCleanup`, and pass short explicit timeouts to anything that has one.

## Which tests a change needs

| You changed | You must add or update |
| :--- | :--- |
| `adapters.py`, `menu.py`, `/boot*`, `/grub*`, `/bootfiles`, `/live`, `/windows`, `/assets` routes | `test_boot_chain.py` assertions for **both** `pcbios` and `efi` |
| A new boot adapter / profile kind | fixture profile + files in `PROFILES`/`BOOT_FILES`, kernel-argument assertions, and a hardware target in `scripts/test_vm129_distros.py` (`test_vm_harness.py` enforces parity) |
| Anything firmware-specific (`${platform}`, `console`, `grub.efi`, `sanboot --drive`) | a case in `test_boot_chain.py` for the platform it applies to and one proving the other platform is handled (message and return to menu, never an iPXE shell) |
| `smb-pxe.conf`, `dnsmasq-pxe.conf`, `docker-compose.yml`, `Dockerfile`, `build-ipxe.sh`, `embed.ipxe` | `InfrastructureContractTests` in `test_boot_chain.py` |
| Auth, sessions, rate limits, CSRF, headers, uploads, fetch/SSRF | `test_security.py` |
| ISO detection, deploy workers, catalog, drivers | `test_metadata.py` / `test_pbs_boot.py` |
| `web/static/app.js` or templates | `test_navigation.js`; no inline `on*=` handlers (the CSP forbids them); every `data-args` must be a JSON array |
| The hardware harness | `test_vm_harness.py` |

## Rules for the simulator (`ipxe_sim.py`)

- It must behave like iPXE. Do not loosen it to make a test pass; if a generated script uses an unsupported command, implement the command faithfully.
- `chain` of an `.efi` on `pcbios` fails, as on real firmware. Keep it that way.
- Assert on outcomes: `handoff`, `requests`, `failed_requests`, `commands`, `menus`, `messages`. Do not assert on exact script text unless the text itself is the contract.

## Hardware (VM) tests

- They are opt-in (`OLLY_PXE_VM_TESTS=1`) and need SSH to the Proxmox and PXE hosts. **Do not run them unless the user asks** or you have confirmed you are on `infra.example.lan`: they reboot VMs and temporarily rewrite `/var/lib/olly-pxe/profiles.json` on production `192.0.2.53`.
- Run them only on `infra.example.lan` (`192.0.2.26`) in `/opt/OllyPXE` (branch `dev`): it holds the shared fleet SSH key. The fleet key is restricted to `192.0.2.0/23`, so a workstation cannot reach `python.example.lan` or `192.0.2.53`. Never generate, copy or hand-place SSH keys, never `scp`/`rsync` the repo to infra (push to `dev`, then `git pull` on infra), and never print key material. See *Access* in `README.md`.
- Start with `python3 scripts/test_vm129_distros.py --dry-run`. It changes nothing.
- VM 129 and 131 are UEFI, VM 132 (`pxe-test-bios`) is legacy BIOS. Do not create or reconfigure VMs yourself: VM changes on `python.example.lan` need the user's approval (129 is a reserved VMID).
- Never run two VM test sessions at once, and never while someone else is PXE booting from `192.0.2.53`.
- Never print, log or commit `OLLY_PXE_PASSWORD`; get it with `eval "$(bin/vault-env.sh)"`.
- A VM failure message contains the OCR text and missing server milestones; diagnose with those and `/tmp/pxe-tests/*.jpg` before changing code. A passing hermetic test with a failing VM test usually means the installer itself (arguments, hooks, kernel) rather than the served files.
- Add an installer family to `TARGETS` with realistic `expected` strings (lower-case, specific to the installer UI, not generic words like `linux`), a `timeout` with headroom, and `firmware`/`firmware_note` if it is firmware-limited.

## Do not

- Import `tests.pxe_compat` from production code, or reintroduce `sys.modules['olly_pxe']` style hooks.
- Weaken or delete a security test to get green; fix the code.
- Add third-party Python packages to tests (standard library only, like the runtime). Tooling such as `ruff`/`bandit` stays CI-only.
- Commit generated files (`/tmp/pxe-tests`, `__pycache__`, `.env`).
