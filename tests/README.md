# OllyPXE tests

Four layers, from fast and hermetic to slow and real. Run the first three on every change; run the hardware layer before releasing anything that touches boot scripts, adapters, the menu or the first-stage binaries.

| Layer | Files | Needs | Time |
| :--- | :--- | :--- | :--- |
| Unit and API | `test_metadata.py`, `test_security.py`, `test_pbs_boot.py`, `test_navigation.js` | Python 3.13 with `hashlib.scrypt`, `node`, and on Linux `7z`/`prlimit` | ~30 s |
| PXE chain (BIOS and UEFI, simulated) | `test_boot_chain.py`, `ipxe_sim.py` | nothing extra | ~2 s |
| Hardware harness logic | `test_vm_harness.py` | nothing extra | <1 s |
| **Hardware boot (real VMs)** | `test_vm_boot.py` (driven by `scripts/test_vm129_distros.py`) | Proxmox VMs, SSH, `tesseract` | 15-40 min |

```bash
# Everything except the real-VM tests (they skip themselves)
python3 -m unittest discover -s tests -v

# One file, one class, one test
python3 -m unittest tests.test_boot_chain
python3 -m unittest tests.test_boot_chain.InstallerBootChainTests.test_windows_pe_boots_with_wimboot_and_maps_the_install_share

# Lint and security scan, as CI runs them
ruff check . && bandit -r olly_pxe.py ollypxe generate_menu_png.py -ll
```

macOS caveat: the system Python lacks `hashlib.scrypt`, so use a Homebrew/python.org Python. `test_output_and_time_limits` needs `prlimit` and only passes on Linux. CI (`.github/workflows/ci.yml`) runs on Linux and has neither problem.

## PXE chain tests: BIOS and UEFI without hardware

`test_boot_chain.py` starts a real server against a fixture library with one deployed profile per boot adapter, then `ipxe_sim.py` walks the chain the way iPXE would, once with `${platform}` = `pcbios` and once with `efi`:

1. fetch `/boot.ipxe`, run the display-mode and category menus (hotkeys included),
2. chain the profile's script, fetching every kernel, initrd, hook, ISO and WinPE file over HTTP,
3. stop at the hand-off (`linux`, `wimboot`, `efi-app`, `sanboot-iso`, `local-disk`) and let the test inspect the kernel arguments, initrd list and every request made.

A boot passes only if no request 404s and the arguments the installer needs are present. The simulator raises `IpxeError` on any command it does not implement, so a new command in a generated script fails loudly instead of being skipped. Supported today: `goto iseq menu item choose console chain kernel initrd boot sanboot echo prompt exit shell dhcp`.

It proves the served chain is complete and consistent per firmware. It cannot prove a kernel boots or an installer reaches its UI; that is what the hardware layer is for.

## Hardware boot tests: real VMs

`test_vm_boot.py` generates one test per VM and installer (`test_vm131_boots_ubuntu_24_04_4_desktop_amd64`) plus one per VM that checks the firmware's first-stage binary (`test_vm129_first_stage_reaches_menu`). Each installer test:

1. rewrites `/var/lib/olly-pxe/profiles.json` on the PXE host so only that profile is enabled,
2. cold-boots the VM and sends the menu keys through `qm monitor`,
3. screendumps the console and OCRs it until an expected installer string appears,
4. passes only if the OCR matched **and** `/api/boots` shows `ipxe-menu`, `select` and a transfer for that run.

Profiles and VMs are restored in class cleanup even when a test fails or is interrupted. UEFI-only entries (the CachyOS archiso loopback, which chains `grub.efi`) are skipped on BIOS VMs.

### Prerequisites

- Run it on `infra.example.lan` (see [Access](#access-and-where-to-run-them)). It needs key-based SSH as `root` to `python.example.lan` (`192.0.2.23`) and the PXE host (`192.0.2.53`), `tesseract` locally and `ppmtojpeg` on the Proxmox host; infra already has all of these.
- **Test VMs:** VM 129 `pxe-test` (OVMF/UEFI), VM 131 `legion-s7-16arha7` (OVMF/UEFI, TPM) and VM 132 `pxe-test-bios` (SeaBIOS, legacy BIOS, `vga: std`, 8 GB RAM, net boot first). Each VM's firmware is read from `qm config`, never assumed, and `test_both_firmware_types_are_covered` fails if the selected VMs do not include both types.
- The stack is up (`olly-pxe`, `olly-pxe-tftp`, `olly-pxe-smb`), `undionly.kpxe` and `ipxe.efi` are in the TFTP root, and the installers you test are deployed.
- Nothing else should PXE boot while it runs: the profiles file is rewritten temporarily.

Check all of that without booting anything:

```bash
python3 scripts/test_vm129_distros.py --dry-run
```

### Access and where to run them

Access follows the example-infra fleet rules (`example-infra/AGENTS.md` -> *Fleet SSH key*):

- There is **one shared fleet SSH keypair**, stored in OpenBao (`secret/example/example-infra`) and installed as `~/.ssh/id_ed25519` on the control and hypervisor nodes only. Every managed host trusts its public key with a `from="192.0.2.0/23"` restriction.
- So the tests must run **on `infra.example.lan`** (`192.0.2.26`), which already holds the key and can reach `python.example.lan` and `192.0.2.53`. A workstation outside `192.0.2.0/23` (for example `10.5.5.x`) is refused, even with a key pushed by hand.
- Do **not** generate, copy or hand-place keys, edit `authorized_keys`, or `scp`/`rsync` this repo to infra. Extra keys go through `playbooks/fleet-ssh-authorise.yml` in example-infra; rotation through `scripts/rotate-ssh-key.sh`.
- The canonical checkout is `/opt/OllyPXE` on branch `dev`. Commit and push your change to `dev`, then on infra: `git -C /opt/OllyPXE pull`.
- Secrets: `eval "$(bin/vault-env.sh)"` in the repo (OpenBao `secret/example/olly-pxe`); never print or log them.
- Avoid the 01:00-03:00 UTC backup window and the 04:00-05:00 UTC LanCache prefill window for long runs.

```bash
ssh root@192.0.2.26                       # from a workstation allowed to reach infra
cd /opt/OllyPXE && git pull
python3 scripts/test_vm129_distros.py --dry-run
```

### Running

```bash
eval "$(bin/vault-env.sh)"            # exports OLLY_PXE_PASSWORD; enables the server-side milestone check
export OLLY_PXE_VM_TESTS=1

python3 -m unittest tests.test_vm_boot -v                      # all installers on both VMs
OLLY_PXE_VM_IDS=131 python3 -m unittest tests.test_vm_boot -v   # one VM
OLLY_PXE_VM_SLUGS=ubuntu-24-04-4-desktop-amd64,debian-13-7-0-amd64-netinst python3 -m unittest tests.test_vm_boot -v
python3 -m unittest tests.test_vm_boot -k first_stage -v        # firmware first stage only (up to 90 s per VM)

python3 scripts/test_vm129_distros.py                           # same checks with a summary table, exits 1 on failure
```

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `OLLY_PXE_VM_TESTS` | unset | `1` enables the tests; otherwise they skip |
| `OLLY_PXE_VM_IDS` | `129,131,132` | Proxmox VM IDs to use |
| `OLLY_PXE_VM_SLUGS` | all | Comma-separated target slugs to run |
| `OLLY_PXE_USER` / `OLLY_PXE_PASSWORD` | `admin` / unset | Credentials for `/api/boots`. Without a password the installer tests are OCR-only and print a notice |

### When one fails

The failure message includes the last OCR text and which server milestone was missing.

- **Never reached the menu:** the first-stage binary for that firmware is missing or DHCP option 67 (OPNsense) points at the wrong file. BIOS needs `undionly.kpxe`, UEFI needs `ipxe.efi`.
- **Menu seen, no `select` milestone:** the menu keys did not land; check the `category_key` and `extra_keys` for the target in `TARGETS`.
- **`select` and `transfer` present, OCR never matched:** the installer started but did not reach its UI, or the expected strings changed. Screenshots are kept in `/tmp/pxe-tests/`.
- **OCR matched, milestones `missing`:** the screen text matched something unrelated (a stale frame or the menu's own text); look at the screenshot.

## Writing tests

- **New boot adapter or profile kind:** add a fixture profile and its files to `PROFILES`/`BOOT_FILES` in `test_boot_chain.py`, add assertions for its kernel arguments, and add a hardware target to `TARGETS` in `scripts/test_vm129_distros.py`. `test_vm_harness.py` checks the two stay in step.
- **New iPXE command in generated scripts:** implement `cmd_<name>` in `ipxe_sim.py` with the same semantics as iPXE.
- **Anything else:** extend the closest existing file. Prefer asserting behaviour (what a client would fetch, what an API returns) over asserting exact script text.

### `pxe_compat.py`

Tests import `from tests import pxe_compat as pxe`. It is a test-only flat namespace over the `ollypxe` package: reading `pxe.ISOS` or calling `pxe.boot_script()` works, and assigning or `mock.patch.object(pxe, 'ISOS', path)` is propagated to every `ollypxe` module that defines that name, so one patch affects the whole app. Production code must never import it. When you add a module-level setting that tests need to patch, re-export it there.

### Shared state

Module-level state leaks between tests. Tests that exercise logins or boot events must clear what they touch: `pxe.SESSIONS`, `pxe.LOGIN_ATTEMPTS`, `pxe.IP_FAILURES`, `pxe.RATE_BUCKETS`. Always patch `ROOT` **and** `AUTH_DB` (and `ISOS`, `BOOT`, `WINDOWS`, `PROFILES`, `SETTINGS`, `METADATA` when used) to a temp directory; a test must never write under `/var/lib/olly-pxe`.
