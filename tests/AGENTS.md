# Agent instructions: tests

Read this before changing code under `ollypxe/`, `olly_pxe.py`, the Docker/Samba/dnsmasq files, `ipxe/` or anything in `tests/`. Human-oriented detail is in [README.md](README.md).

**Contents**

<!-- toc -->
- [Always](#always)
- [Which tests a change needs](#which-tests-a-change-needs)
- [Rules for the simulator (`ipxe_sim.py`)](#rules-for-the-simulator-ipxe_simpy)
- [QEMU tests (`e2e/test_qemu_boot.py`)](#qemu-tests-e2etest_qemu_bootpy)
- [Do not](#do-not)
<!-- tocstop -->

## Always

1. Run `python3 -m unittest discover -s tests` before you finish, and `ruff check .`. Use a Python that has `hashlib.scrypt` (not the macOS system Python). The only acceptable failure on macOS is `test_output_and_time_limits` (needs `prlimit`).
2. Every behaviour change or bug fix gets a test that fails without it. Put it in the existing file for that area; do not create parallel files that repeat cases.
3. A test must never write outside a temp directory. Patch `ROOT` and `AUTH_DB` together, plus whichever of `ISOS`, `BOOT`, `WINDOWS`, `ASSETS`, `PROFILES`, `SETTINGS`, `METADATA` the code under test uses.
4. Clear shared module state your test dirties (`SESSIONS`, `LOGIN_ATTEMPTS`, `IP_FAILURES`, `RATE_BUCKETS`). The per-IP rate limiters cause order-dependent failures otherwise.
5. Do not use `time.sleep` to wait for threads or servers; shut servers down in `tearDown` / `addCleanup`, and pass short explicit timeouts to anything that has one.
6. Tests must be runnable locally and on GitHub Actions with nothing but the documented packages. Never add a test that needs a private network, a specific host, credentials or a secret store.
7. Keep docs and tests in step: after changing a Markdown heading run `python3 scripts/update_toc.py`; `test_documentation_tables_of_contents_are_current` fails otherwise.
8. Use only documentation addresses in fixtures (`192.0.2.0/24`, `198.51.100.0/24`, `203.0.113.0/24`) or loopback. No real hostnames, no site-specific names.

## Which tests a change needs

| You changed | You must add or update |
| :--- | :--- |
| `adapters.py`, `menu.py`, `/boot*`, `/grub*`, `/bootfiles`, `/live`, `/windows`, `/assets` routes | `test_boot_chain.py` assertions for **both** `pcbios` and `efi` |
| A new boot adapter / profile kind | fixture profile and files in `PROFILES` / `BOOT_FILES`, kernel-argument assertions, and a QEMU case in `e2e/test_qemu_boot.py` if Alpine's kernel can boot it |
| Anything firmware-specific (`${platform}`, `console`, `grub.efi`, `sanboot --drive`) | a case for the platform it applies to and one proving the other platform is handled (message and return to the menu, never an iPXE shell) |
| `config/*.conf`, `docker-compose*.yml`, `Dockerfile`, `ipxe/build-ipxe.sh`, `ipxe/embed.ipxe` | `InfrastructureContractTests` in `test_boot_chain.py` |
| `services.py` (dnsmasq/smbd config, seeding), `diagnostics.py`, `/setup`, `/api/diagnostics` | `test_services.py` |
| `boottest.py`, `vmprovider.py`, `/api/boot-tests`, the Boot tests page | `test_boottest.py`; and a case in `e2e/test_vm_boot_tests.py` when the QEMU launch changes |
| `packaging/*`, `.github/workflows/release.yml`, an `OLLY_PXE_*` variable, any doc link | `test_packaging.py` |
| Auth, sessions, rate limits, CSRF, headers, uploads, fetch/SSRF | `test_security.py` |
| ISO detection, deploy workers, catalog, drivers | `test_metadata.py` / `test_pbs_boot.py` |
| `web/static/app.js` or templates | `test_navigation.js`; no inline `on*=` handlers (the CSP forbids them); every `data-args` must be a JSON array |

## Rules for the simulator (`ipxe_sim.py`)

- It must behave like iPXE. Do not loosen it to make a test pass; if a generated script uses an unsupported command, implement the command faithfully.
- `chain` of an `.efi` on `pcbios` fails, as on real firmware. Keep it that way.
- Assert on outcomes: `handoff`, `requests`, `failed_requests`, `commands`, `menus`, `messages`. Do not assert on exact script text unless the text itself is the contract.

## QEMU tests (`e2e/test_qemu_boot.py`)

- They are opt-in (`OLLY_PXE_E2E=1`). CI runs them; run them locally when you change anything that affects what a real client does (boot scripts, menu, embedded iPXE script, kernel arguments, first-stage build).
- The iPXE binaries must be built with `OLLY_PXE_BOOT_URL=http://10.0.2.2:16001/boot.ipxe`, otherwise iPXE cannot find the server. A missing binary is a loud failure, not a skip.
- Keep the guest minimal and pinned: Alpine's netboot kernel and initramfs with a SHA-256 in the test. Never commit downloaded kernels, initramfs files or built iPXE binaries (`build/` is gitignored). If you bump the Alpine version, update the URL and both checksums together.
- Assert on what the kernel itself reports (its command line) and on what the server saw, not on timing.
- A flaky boot is a bug to diagnose (the failure message includes serial and server logs), not a reason to add retries or longer sleeps.

## Do not

- Import `tests.pxe_compat` from production code, or reintroduce `sys.modules['olly_pxe']` style hooks.
- Weaken or delete a security test to get green; fix the code.
- Add third-party Python packages to tests (standard library only, like the runtime). Tooling such as `ruff` and `bandit` stays CI-only.
- Commit generated files (`build/`, `__pycache__`, `.env`).
