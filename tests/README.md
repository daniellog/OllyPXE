# OllyPXE tests

Everything here runs on a laptop or on GitHub Actions. Nothing needs access to any particular network, hypervisor or secret store.

**Contents**

<!-- toc -->
- [Simulated BIOS and UEFI chain (`test_boot_chain.py`)](#simulated-bios-and-uefi-chain-test_boot_chainpy)
- [QEMU boots (`e2e/test_qemu_boot.py`)](#qemu-boots-e2etest_qemu_bootpy)
  - [Running locally (Linux)](#running-locally-linux)
  - [Reading a failure](#reading-a-failure)
- [Checking proxy DHCP by hand](#checking-proxy-dhcp-by-hand)
- [Writing tests](#writing-tests)
  - [`pxe_compat.py`](#pxe_compatpy)
  - [Shared state](#shared-state)
<!-- tocstop -->

| Layer | Files | Needs | Time |
| :--- | :--- | :--- | :--- |
| Unit and API | `test_metadata.py`, `test_security.py`, `test_pbs_boot.py`, `test_services.py` (embedded services, first-run setup, diagnostics), `test_navigation.js` | Python 3.13 with `hashlib.scrypt`, `node`; on Linux also `7z` and `prlimit` | ~30 s |
| PXE chain, simulated BIOS and UEFI | `test_boot_chain.py`, `ipxe_sim.py` | nothing extra | ~2 s |
| Packaging and docs contracts | `test_packaging.py` (installer scripts, Unraid/Portainer templates, release workflow, documentation links) | `bash`; `shellcheck` if present | ~1 s |
| **PXE boot in QEMU, real BIOS and UEFI** | `e2e/test_qemu_boot.py`, `e2e/test_vm_boot_tests.py` (the web feature creating the VM itself) | QEMU, OVMF, iPXE binaries you built, one download | 2-10 min |

```bash
# Everything except the QEMU boots (they skip themselves)
python3 -m unittest discover -s tests -v

# One file, one class, one test
python3 -m unittest tests.test_boot_chain
python3 -m unittest tests.test_boot_chain.InstallerBootChainTests.test_windows_pe_boots_with_wimboot_and_maps_the_install_share

# Lint and security scan, as CI runs them
ruff check . && bandit -r olly_pxe.py ollypxe scripts/generate_menu_png.py -ll
```

macOS caveat: the system Python lacks `hashlib.scrypt`, so use a Homebrew or python.org Python. `test_output_and_time_limits` needs `prlimit` and only passes on Linux. GitHub Actions (`.github/workflows/ci.yml`) runs on Linux and has neither problem.

## Simulated BIOS and UEFI chain (`test_boot_chain.py`)

It starts a real server against a fixture library with one deployed profile per boot adapter, and `ipxe_sim.py` walks the chain the way iPXE would, once with `${platform}` = `pcbios` and once with `efi`:

1. fetch `/boot.ipxe`, run the display-mode and category menus (hotkeys included),
2. chain the profile's script, fetching every kernel, initrd, hook, ISO and WinPE file over HTTP,
3. stop at the hand-off (`linux`, `wimboot`, `efi-app`, `sanboot-iso`, `local-disk`) and let the test inspect the kernel arguments, initrd list and every request made.

A boot passes only if no request 404s and the arguments the installer needs are present. The simulator raises `IpxeError` on any command it does not implement, so a new command in a generated script fails loudly instead of being skipped. Supported: `goto iseq menu item choose console chain kernel initrd boot sanboot echo prompt exit shell dhcp`.

It also checks that the Samba, dnsmasq, Docker and iPXE build files agree with the server, and that every path the Dockerfile and compose file use exists.

## QEMU boots (`e2e/test_qemu_boot.py`)

This boots virtual machines, so it covers what the simulator cannot: a real iPXE, real firmware and a real kernel.

```
QEMU DHCP/TFTP -> iPXE (undionly.kpxe on SeaBIOS, ipxe.efi on OVMF) -> olly_pxe.py (a real subprocess)
  -> /boot.ipxe menu (keys typed through the QEMU monitor) -> profile script -> kernel + initramfs over HTTP
```

The guest is Alpine Linux's netboot kernel and initramfs (downloaded once, checksum-verified, cached in `build/e2e/cache`). A boot passes when the serial console shows the kernel started and handed over to the initramfs **and** the kernel's own command line contains what OllyPXE generated, including iPXE's expansion of `${netX/mac:hexhyp}`. Four boots run: an archiso profile and a casper profile (kernel plus a second hook initrd), each on legacy BIOS and on UEFI.

What it proves: the complete chain works on both firmware types. What it does not: that a distribution's installer then reaches its UI. Real installer ISOs are multi-gigabyte; boot those on your own hardware or VMs.

### Running locally (Linux)

```bash
# 1. Packages (Debian/Ubuntu)
sudo apt-get install qemu-system-x86 ipxe-qemu ovmf build-essential liblzma-dev perl git

# 2. iPXE binaries that chain to QEMU's host address (10.0.2.2), built once
OLLY_PXE_BOOT_URL=http://10.0.2.2:16001/boot.ipxe OLLY_PXE_BUILD_DIR=build/e2e ./ipxe/build-ipxe.sh

# 3. Run
OLLY_PXE_E2E=1 python3 -m unittest tests.e2e.test_qemu_boot -v
```

Port 16001 must be free on the machine running the tests. Without KVM, QEMU falls back to software emulation, which is slower (the default timeout adapts). On macOS, install QEMU with Homebrew (`brew install qemu`), which bundles OVMF; building iPXE needs an x86 Linux toolchain, so build the binaries in a Linux container or VM and point `OLLY_PXE_E2E_IPXE_DIR` at the result.

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `OLLY_PXE_E2E` | unset | `1` enables the tests; otherwise they skip |
| `OLLY_PXE_E2E_IPXE_DIR` | `build/e2e` | Directory with `undionly.kpxe` and `ipxe.efi` |
| `OLLY_PXE_E2E_CACHE` | `build/e2e/cache` | Where the Alpine kernel and initramfs are cached |
| `OLLY_PXE_E2E_TIMEOUT` | 120 s with KVM, 300 s without | Seconds allowed per boot |

When enabled, missing prerequisites fail loudly with the command to fix them rather than skipping.

### Reading a failure

The message includes the tail of the serial console and of the server log.

- **Nothing on serial, no `GET /boot.ipxe` in the server log:** iPXE never started or could not reach the host. Check the e2e iPXE binaries were built with the `10.0.2.2:16001` URL and that port 16001 is free.
- **`/boot.ipxe` requested but no profile request:** the menu keys did not land; check the menu still has the `1`, `o`, `ret` hotkeys.
- **Kernel and initrd fetched but no kernel output:** the kernel arguments lack `console=ttyS0`, or the kernel failed early on that firmware.

## Checking proxy DHCP by hand

`tests/tools/pxe_client_probe.py` behaves like PXE firmware: it sends a DHCP discover (BIOS or UEFI, plain PXE or already-iPXE), follows the boot menu in the answer and prints the boot file the server hands out. It needs UDP port 68, so run it as root in a container attached to the network under test, never on a production network:

```bash
docker network create --subnet 172.29.78.0/24 probe-net
docker run -d --name olly --network probe-net --ip 172.29.78.2 --cap-add NET_ADMIN -e OLLY_PXE_PROXY_DHCP=on -e OLLY_PXE_HOST=172.29.78.2 olly-pxe:local
docker run --rm --network probe-net -v "$PWD/tests/tools:/t:ro" python:3.13-slim python3 /t/pxe_client_probe.py --arch efi64 --ipxe
```

Expected files: `undionly.kpxe` (BIOS), `ipxe.efi` (UEFI) for plain PXE clients and `olly.ipxe` for clients already running iPXE.

## Writing tests

- **New boot adapter or profile kind:** add a fixture profile and its files to `PROFILES` and `BOOT_FILES` in `test_boot_chain.py` with assertions for its kernel arguments. If it can boot with Alpine's kernel, add a QEMU case.
- **New iPXE command in generated scripts:** implement `cmd_<name>` in `ipxe_sim.py` with the same semantics as iPXE.
- **Anything else:** extend the closest existing file. Prefer asserting behaviour (what a client would fetch, what an API returns) over exact script text.

### `pxe_compat.py`

Tests import `from tests import pxe_compat as pxe`. It is a test-only flat namespace over the `ollypxe` package: reading `pxe.ISOS` or calling `pxe.boot_script()` works, and assigning or `mock.patch.object(pxe, 'ISOS', path)` is propagated to every `ollypxe` module that defines that name, so one patch affects the whole app. Production code must never import it. When you add a module-level setting that tests need to patch, re-export it there.

### Shared state

Module-level state leaks between tests. Tests that exercise logins or boot events must clear what they touch: `pxe.SESSIONS`, `pxe.LOGIN_ATTEMPTS`, `pxe.IP_FAILURES`, `pxe.RATE_BUCKETS`. Always patch `ROOT` **and** `AUTH_DB` (and `ISOS`, `BOOT`, `WINDOWS`, `PROFILES`, `SETTINGS`, `METADATA` when used) to a temp directory; a test must never write under `/var/lib/olly-pxe`.
