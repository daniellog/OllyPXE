# Boot tests

Check that an installer really boots, without walking to a computer and without risking your real machines. Open **Boot tests** in the web page, pick an installer, press **Start test**, and watch the result.

**Contents**

<!-- toc -->
- [What it does](#what-it-does)
- [Two ways to test](#two-ways-to-test)
- [What a result means](#what-a-result-means)
- [Using a virtual machine](#using-a-virtual-machine)
  - [Requirements](#requirements)
  - [Steps](#steps)
- [Testing a real machine or your own VM](#testing-a-real-machine-or-your-own-vm)
- [From scripts (API)](#from-scripts-api)
- [Safety](#safety)
- [Adding another hypervisor](#adding-another-hypervisor)
<!-- tocstop -->

## What it does

- **Tests one installer at a time**, on UEFI or legacy BIOS.
- **Skips the menu for the test machine only.** The first machine that matches the test goes straight into the chosen installer, even one that is not enabled in the menu yet. Every other computer on your network keeps seeing the normal menu, so testing never disturbs anyone.
- **Judges the result from what the machine actually did**, as seen by the server: it asked for the boot script, downloaded the kernel and initrd (or the ISO, or the Windows setup scripts), and, when it can see the screen, started the installer.
- **Keeps a history** of recent tests, including what the machine asked for and, for virtual machines, a live screenshot.

Only administrators can start a test. Everyone who can sign in can look at the results.

## Two ways to test

| Method | What happens | Good for |
| :--- | :--- | :--- |
| **A virtual machine OllyPXE creates here** | OllyPXE starts a disposable virtual machine with QEMU on the machine it runs on, boots it over a private virtual network, and removes it afterwards. | Checking an installer or a new ISO quickly, on any host. |
| **A machine I will power on** | OllyPXE waits for a real computer or a VM you start yourself (enter its IP address, or leave it empty to take the next machine that boots). | Testing real hardware, or a hypervisor OllyPXE cannot control. |

## What a result means

A test finishes with one of these results:

| Result | Meaning |
| :--- | :--- |
| **Passed (booted)** | The machine fetched every boot file **and** the guest is running: its screen showed the installer or live system, or it sent kernel messages back. |
| **Passed (delivered)** | The machine fetched every boot file, but the guest itself could not be confirmed: either the server cannot see its screen, or the screen showed nothing recognisable within three minutes (many kernels print nothing to the display, especially under UEFI). It proves the network side of the boot works, and the screenshot is there for you to look at. |
| **Failed** | The machine stopped at a named step (the message says which), never appeared, or its screen showed a kernel panic. |

The test does not install the operating system. Nor does it test your router's DHCP settings or the built-in TFTP server: a virtual machine gets its first boot file from a private network. Use **Network setup** for those, or the "machine I will power on" method to test the full path with real hardware.

## Using a virtual machine

### Requirements

The server running OllyPXE needs QEMU. The page tells you if something is missing.

| Install type | How to get QEMU |
| :--- | :--- |
| **Docker** | Use the image with test support: `docker compose -f docker-compose.yml -f docker-compose.vmtest.yml up -d --build`. It adds QEMU, UEFI firmware and screen text recognition (about 60 MB) and passes `/dev/kvm` through. |
| **Native install (Debian, Ubuntu, Proxmox container)** | `sudo apt install qemu-system-x86 ipxe-qemu ovmf tesseract-ocr` |

Notes:
- **Speed.** With `/dev/kvm` a Linux installer is on screen in under a minute. Without it QEMU emulates the processor in software and boots take several minutes (Windows is very slow). The page shows a note when `/dev/kvm` is missing. Inside a Proxmox container, an Unraid container or a virtual machine you may need to enable nested virtualisation or device access for `/dev/kvm`.
- **Memory.** Windows gets 4 GB and Proxmox VE 8 GB by default (it needs that much to load its installer into memory); everything else gets 2 GB. Make sure the server has that much free.
- **UEFI** needs the `ovmf` firmware package; legacy BIOS works with QEMU alone.
- **Screen text** needs `tesseract`. Without it the screenshot is still shown, but the best result is "delivered".

### Steps

1. Open **Boot tests**.
2. Choose the installer and the firmware, leave the method on the virtual machine, and press **Start test**.
3. Watch the checklist tick off and the screenshot update. Press **Cancel test** to stop early.

The virtual machine is deleted when the test ends (or when OllyPXE stops).

## Testing a real machine or your own VM

1. Choose **A machine I will power on**.
2. Optionally type the machine's IP address so no other machine can be picked up by mistake. Leave it empty to use the next machine that asks for the boot menu.
3. Press **Start test**, then power the machine on and let it network boot as usual.

The test waits up to 10 minutes (adjustable through the API) for the machine to appear.

## From scripts (API)

All requests need an administrator login. Starting a test returns `202` and the test runs in the background.

```bash
# start (provider: qemu or manual; firmware: uefi or bios)
curl -u admin:PASSWORD -H 'Content-Type: application/json' \
  -d '{"slug":"ubuntu-24-04-desktop-amd64","provider":"qemu","firmware":"uefi"}' \
  http://SERVER:16001/api/boot-tests

curl -u admin:PASSWORD http://SERVER:16001/api/boot-tests              # capabilities, installers, history
curl -u admin:PASSWORD http://SERVER:16001/api/boot-tests/ID           # one test with its events
curl -u admin:PASSWORD http://SERVER:16001/api/boot-tests/ID/screen.png
curl -u admin:PASSWORD -X POST http://SERVER:16001/api/boot-tests/ID/cancel
```

Optional start fields: `client_ip` (manual method), `memory` (MB, 512 to 16384), `cpus` (1 to 8) and `timeout` (seconds, 60 to 3600). Only one test runs at a time.

## Safety

- Tests are started by administrators only, and the web page checks the request's origin like every other change.
- The virtual machine runs with a fixed command line (no shell), on a private network, with a blank disk that is deleted afterwards. The only host folder it can read is the TFTP folder, over TFTP.
- A test cannot claim a machine that is not its target: in virtual machine mode only connections from the server itself count, and in manual mode only the address you typed (or the next machine, if you left it empty).

## Adding another hypervisor

Providers live in `ollypxe/vmprovider.py` and are small (start, stop, is-alive, screenshot). Proxmox, libvirt, Hyper-V and VirtualBox providers can be added there without touching the rest.

Problems? See [Troubleshooting](troubleshooting.md).
