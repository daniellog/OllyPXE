# TODO

Open work, roughly in priority order. Tick items off (or delete them) as they land.

## Test ISO (virtual machine with a console)

- [ ] **Finish the end-to-end boot check with KVM** on a real deployment: a BIOS and a UEFI boot of a small installer through the API, with the machine files on `OLLY_PXE_VM_DIR`.
- [ ] **Prove the isolated network from inside the guest.** Type a few `wget` commands into the console and confirm only the server's HTTP port answers (the LAN, the host's other ports and the internet must not). Today the flags are unit-tested and checked on the running process, but not probed from the guest.
- [ ] **Add a console "type text" box.** Typing shell punctuation (`$ ; | > &`) through the key events is unreliable; a paste field that sends the right key and Shift events would make guest-side checks practical.
- [ ] Test Windows and Proxmox VE ISOs in the machine (memory defaults, `e1000e` NIC, wimboot path, the SMB forward).
- [ ] Test **Network: Open** and the SMB forward on a real machine.
- [ ] Hand-test mouse input in the browser console.
- [ ] Add a one-shot "check every enabled profile" run (one per boot adapter) that uses the machine and reports pass or fail in the Recent runs table.
- [ ] Let a failed hand-off to the unprivileged user fall back to `OLLY_PXE_VM_DIR` automatically instead of only explaining it.
- [ ] Show the sandbox state on the page (user, seccomp, isolated network) next to the console so it is clear what protects the host.

## Compose and install

- [x] **Fix the SMB container healthcheck** in `docker-compose.split.yml`. It inherits the image check, which probes port 16001 and so always reports `unhealthy`. (Now probes its own 445 listener; `tftp` likewise stopped passing on the pxe container's published port and checks the dnsmasq process. `test_every_split_service_healthchecks_its_own_protocol` guards both.)
- [x] Make the GHCR image publicly pullable. `release.yml` already pushes `ghcr.io/daniellog/ollypxe` and `docker-compose.yml` already pulls it, so only the package visibility was unverified: an anonymous manifest request now returns `200`. (`docker-compose.split.yml` keeps `build:` on purpose; the vmtest overlay adds build args.)
- [ ] Try the Unraid template and the Portainer stack on real systems; both are untested.
- [ ] Add a VM-enabled variant of the Unraid and Proxmox LXC guides (`/dev/kvm` passthrough, `OLLY_PXE_VM_DIR`).

## Boot scripts

- [x] Scripts emit `console --reset ||`, which is not an iPXE command (it prints usage and the boot carries on). Replace it with something that really resets the framebuffer, or remove it. (Now a bare `console ||`; the simulator rejects unknown options so this cannot regress.)
- [ ] Windows 11 and Proxmox VE failed a legacy-BIOS boot earlier and were never investigated.

## Tests

- [x] `tests/test_metadata.py::CapabilitySafetyTests::test_output_and_time_limits` fails on macOS (it relies on Linux `prlimit` behaviour). Skip it there or make it portable. (Skipped when `prlimit` is missing.)
- [x] Run `tests/e2e/test_vm_boot_tests.py` in CI on a runner with QEMU, not only by hand. (Added to the `qemu-boot` job alongside `test_qemu_boot`.)

## Before going public

- [x] Re-clone the remote and re-scan the whole history (`gitleaks detect`, plus a search for internal hostnames, addresses and personal emails) now that it has been rewritten.
- [x] Ask the Git host to garbage-collect the old objects, and check for forks, mirrors and open pull requests that still hold them.
- [x] Decide whether `poc/refind-boot` should be published at all.
- [x] Confirm the copyright notices and `THIRD_PARTY_NOTICES.md` are final.
