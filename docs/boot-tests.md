# Try an ISO (virtual machine with a console)

Pick an ISO in the web page, press **Run**, and OllyPXE starts a virtual machine on the server that network boots it exactly as a real computer would. You get its screen, keyboard and mouse in your browser. Use it to check that an ISO boots, to try a distribution, or to walk through an installer before you do it on real hardware.

**Contents**

<!-- toc -->
- [What you get](#what-you-get)
- [Requirements](#requirements)
- [Using it](#using-it)
- [What the boot check means](#what-the-boot-check-means)
- [From scripts (API)](#from-scripts-api)
- [Safety](#safety)
- [Adding another hypervisor](#adding-another-hypervisor)
<!-- tocstop -->

## What you get

- **One click.** Choose an ISO, choose UEFI or legacy BIOS, press **Run**.
- **A live console in the page.** The virtual machine's screen updates as it boots. Click the screen and type: your keyboard and mouse go to the machine. **Ctrl+Alt+Del** and **Reset** buttons are there for the awkward moments.
- **The real PXE path.** The machine boots from the same boot files and over the same HTTP chain as your real computers, so a successful run proves the ISO and your OllyPXE setup work. It is sent straight into the chosen ISO, even one that is not enabled in the menu yet, and only that machine skips the menu: every other computer on your network keeps seeing the normal menu.
- **A boot check.** A checklist ticks off as the machine finds OllyPXE, is given its boot script, downloads its boot files and starts. It tells you where a stuck boot got to.
- **A clean finish.** **Stop and delete** removes the machine and its disk. A machine is also stopped after four hours if nobody stops it.

Only administrators can start, control or stop a machine. Everyone who can sign in can see the recent runs.

## Requirements

The server running OllyPXE needs QEMU. The page tells you if something is missing.

| Install type | How to get QEMU |
| :--- | :--- |
| **Docker** | Use the image with VM support: `docker compose -f docker-compose.yml -f docker-compose.vmtest.yml up -d --build`. It adds QEMU, UEFI firmware and screen text recognition (about 60 MB) and passes `/dev/kvm` through. |
| **Native install (Debian, Ubuntu, Proxmox container)** | `sudo apt install qemu-system-x86 ipxe-qemu ovmf tesseract-ocr` |

Notes:

- **Speed.** With `/dev/kvm` a Linux installer is on screen in under a minute. Without it QEMU emulates the processor in software, so boots take several minutes and Windows is very slow; the page shows a note when `/dev/kvm` is missing. Inside a Proxmox container, an Unraid container or another virtual machine you may need to enable device access for `/dev/kvm` or nested virtualisation.
- **Memory.** Windows gets 4 GB and Proxmox VE 8 GB by default (it loads its installer into memory); everything else gets 2 GB. The server needs that much free.
- **UEFI** needs the `ovmf` firmware package; legacy BIOS works with QEMU alone.
- **Screen text recognition** needs `tesseract`. Without it you still see and use the screen; the boot check just cannot confirm from the screen that the guest started.
- **Disk space.** Each machine gets a 64 GB sparse disk in the data folder (`vmtest/`). It only uses what the installer writes and is deleted when you stop the machine.
- **One at a time.** A new machine cannot start while another is running.

## Using it

1. Open **Try an ISO**.
2. Choose the ISO and the firmware, then press **Run**.
3. Watch the console. When the installer or live system appears, click the screen and use it.
4. Press **Stop and delete** when you are done.

The machine boots from its disk first and from the network second, so after an installer finishes and reboots, you land in the system you just installed. Stopping the machine discards it.

## What the boot check means

The checklist and the status line under the heading follow the machine as it boots:

| Item | Meaning |
| :--- | :--- |
| Client found OllyPXE and asked for its boot script | The first stage worked and reached the server. |
| Installer boot script served | The ISO's boot script was handed out. |
| Boot files downloaded | The kernel and initrd (or the ISO, or Windows setup scripts) were fetched. |
| Guest is running | The guest's screen shows kernel or installer text, or the guest sent kernel messages back. Needs `tesseract` for the screen method. |

The status line then says **passed (booted)** when all of that happened, **passed (delivered)** when every boot file was fetched but the guest start could not be confirmed (many kernels print nothing to the display, especially under UEFI), or **failed** when the machine stalled (the message names the step) or its screen showed a kernel panic. A stuck boot does not stop the machine, so you can look at the console and see why.

This does not test your router's DHCP settings or the built-in TFTP server: a virtual machine gets its first boot file from a private network. Use **Network setup** for those, or boot a real computer.

## From scripts (API)

All requests need an administrator login. Starting returns `202` and the machine runs in the background.

```bash
# start (firmware: uefi or bios; interactive keeps the machine up for the console)
curl -u admin:PASSWORD -H 'Content-Type: application/json' \
  -d '{"slug":"ubuntu-24-04-desktop-amd64","provider":"qemu","firmware":"uefi","interactive":true}' \
  http://SERVER:16001/api/boot-tests

curl -u admin:PASSWORD http://SERVER:16001/api/boot-tests              # capabilities, ISOs, history
curl -u admin:PASSWORD http://SERVER:16001/api/boot-tests/ID           # one run with its events
curl -u admin:PASSWORD http://SERVER:16001/api/boot-tests/ID/screen.png
curl -u admin:PASSWORD -H 'Content-Type: application/json' \
  -d '{"events":[{"t":"key","code":"Enter","down":true},{"t":"key","code":"Enter","down":false}]}' \
  http://SERVER:16001/api/boot-tests/ID/input
curl -u admin:PASSWORD -H 'Content-Type: application/json' -d '{"action":"ctrl-alt-del"}' \
  http://SERVER:16001/api/boot-tests/ID/power                           # or "reset"
curl -u admin:PASSWORD -X POST http://SERVER:16001/api/boot-tests/ID/cancel
```

Without `"interactive": true` the machine is a one-shot test: it boots from the network only, is stopped as soon as the boot check reaches a result, and the run ends with that result. That is what automated checks want. Optional start fields: `memory` (MB, 512 to 16384), `cpus` (1 to 8) and `timeout` (seconds, 60 to 3600, how long the boot check waits).

Input events are `{"t":"key","code":"KeyA","down":true}` (browser key codes), `{"t":"move","x":0.5,"y":0.5}` (pointer position, 0 to 1), `{"t":"button","button":"left","down":true}` and `{"t":"wheel","dir":"up"}`, at most 64 per request.

A second provider, `manual`, waits for a real computer or a VM you start yourself instead of creating one (add `"client_ip"` to name it). It has no console; it exists for scripts that test real hardware.

## Safety

- Only administrators can start or control a machine, and the page checks the request's origin like every other change.
- The virtual machine runs with a fixed command line (no shell) on a private network, with a blank disk that is deleted afterwards. The only host folder it can read is the TFTP folder, over TFTP.
- Console input is a fixed list of keys, mouse buttons and positions; anything else is rejected. Each request carries at most 64 events.
- A run cannot claim a machine it should not: only connections from the server itself count as the virtual machine.

## Adding another hypervisor

Providers live in `ollypxe/vmprovider.py` and are small (start, stop, is-alive, screenshot, input, power). Proxmox, libvirt, Hyper-V and VirtualBox providers can be added there without touching the rest.

Problems? See [Troubleshooting](troubleshooting.md).
