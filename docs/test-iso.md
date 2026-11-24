# Test ISO (virtual machine with a console)

Check that an ISO boots to its installer or setup. Pick an ISO in the web page, press **Run**, and OllyPXE starts a virtual machine on the server that network boots it exactly as a real computer would. You get its screen, keyboard and mouse in your browser, so you can also walk through an installer or try a live system before you do it on real hardware.

**Contents**

<!-- toc -->
- [What you get](#what-you-get)
- [Requirements](#requirements)
- [Using it](#using-it)
- [Advanced options](#advanced-options)
- [What the boot check means](#what-the-boot-check-means)
- [Security](#security)
- [From scripts (API)](#from-scripts-api)
- [Adding another hypervisor](#adding-another-hypervisor)
<!-- tocstop -->

## What you get

- **One click.** Choose an ISO, choose UEFI or legacy BIOS, press **Run**. Open **Advanced options** only if you need to change something (see [Advanced options](#advanced-options)).
- **A live console in the page.** The virtual machine's screen updates as it boots. Click the screen and type: your keyboard and mouse go to the machine. **Ctrl+Alt+Del** and **Reset** buttons are there for the awkward moments.
- **The real PXE path.** The machine boots from the same boot files and over the same HTTP chain as your real computers, so a successful run proves the ISO and your OllyPXE setup work. It is sent straight into the chosen ISO, even one that is not enabled in the menu yet, and only that machine skips the menu: every other computer on your network keeps seeing the normal menu.
- **A boot check.** A checklist ticks off as the machine finds OllyPXE, is given its boot script, downloads its boot files and starts. It tells you where a stuck boot got to.
- **A clean finish.** **Stop and delete** removes the machine and its disk. A machine is also stopped automatically after two hours by default.
- **A sandbox.** The machine is locked down so that an ISO you only want to check cannot reach your network or this server (see [Security](#security)).

Only administrators can start, control or stop a machine. Everyone who can sign in can see the recent runs.

## Requirements

The server running OllyPXE needs QEMU. The page tells you if something is missing.

| Install type | How to get QEMU |
| :--- | :--- |
| **Docker** | Use the image with VM support: `docker compose -f docker-compose.yml -f docker-compose.vmtest.yml up -d --build`. It adds QEMU, UEFI firmware and screen text recognition (about 60 MB) and passes `/dev/kvm` through. |
| **Docker, split layout** | `docker compose -f docker-compose.split.yml -f docker-compose.split.vmtest.yml up -d --build`. |
| **Native install (Debian, Ubuntu, Proxmox container)** | `sudo apt install qemu-system-x86 ipxe-qemu ovmf tesseract-ocr` |

Notes:

- **Speed.** With `/dev/kvm` a Linux installer is on screen in under a minute. Without it QEMU emulates the processor in software, so boots take several minutes and Windows is very slow; the page shows a note when `/dev/kvm` is missing. Passing `/dev/kvm` into a container or a Proxmox container is safe with the sandbox described below; the compose add-on does it for you.
- **Memory.** Windows gets 4 GB and Proxmox VE 8 GB by default (it loads its installer into memory); everything else gets 2 GB. OllyPXE checks the server has enough free before it starts.
- **UEFI** needs the `ovmf` firmware package; legacy BIOS works with QEMU alone.
- **Screen text recognition** needs `tesseract`. Without it you still see and use the screen; the boot check just cannot confirm from the screen that the guest started.
- **Disk space.** Each machine gets a sparse disk in `OLLY_PXE_VM_DIR` (the Docker add-ons use a local volume; otherwise the data folder's `vmtest/`), 32 GB (Windows 64 GB) by default. Keep it on local storage: sandboxing needs to give the files to an unprivileged user, which network and shared mounts often refuse. It only uses what the installer writes, OllyPXE checks there is room for the whole disk, and it is deleted when you stop the machine.
- **One at a time.** A new machine cannot start while another is running.

## Using it

1. Open **Test ISO**.
2. Choose the ISO and the firmware, then press **Run**.
3. Watch the console. When the installer or live system appears, click the screen and use it.
4. Press **Stop and delete** when you are done.

By default the machine boots from its disk first and from the network second, so after an installer finishes and reboots, you land in the system you just installed. Stopping the machine discards it.

## Advanced options

Open **Advanced options** under the form. Leave a box empty to use its default; the allowed range is shown under each box.

| Option | Default | What it does |
| :--- | :--- | :--- |
| **Memory (MB)** | 2048 (Windows 4096, Proxmox VE 8192) | RAM for the machine, 512 to 16384. Refused if the server does not have it free. |
| **CPUs** | 2 | Virtual processors, 1 up to the server's core count (at most 8). |
| **Disk size (GB)** | 32 (Windows 64) | The blank disk to install onto, 8 to 256. Sparse, deleted with the machine. |
| **Network** | **Isolated** | **Isolated:** the machine can only reach this server's boot and file-share ports. **Open:** it can also reach your network and the internet, which lets an installer download packages. Choose Open only for ISOs you trust: whatever runs in the machine can then reach your other computers. You are asked to confirm. |
| **Boot order** | Disk first, then network | *Disk first* lets an installed system boot after the installer reboots. *Network only* always boots the ISO and stops the machine if it reboots. |
| **Stop automatically after (minutes)** | 120 | The machine is stopped and deleted after this long, 5 to 480. |

## What the boot check means

The checklist and the status line under the heading follow the machine as it boots:

| Item | Meaning |
| :--- | :--- |
| Client found OllyPXE and asked for its boot script | The first stage worked and reached the server. |
| Installer boot script served | The ISO's boot script was handed out. |
| Boot files downloaded | The kernel and initrd (or the ISO, or Windows setup scripts) were fetched. |
| Guest is running | The guest's screen shows kernel or installer text, or the guest sent kernel messages back. Needs `tesseract` for the screen method. |

The status line then says **passed (booted)** when all of that happened, **passed (delivered)** when every boot file was fetched but the guest start could not be confirmed (many kernels print nothing to the display, especially under UEFI), or **failed** when the machine stalled (the message names the step) or its screen showed a kernel panic. A stuck boot does not stop the machine, so you can look at the console and see why.

This does not test your router's DHCP settings or the built-in TFTP server: the virtual machine gets its first boot file from its own private network. Use **Network setup** for those, or boot a real computer.

## Security

An ISO is software you do not fully control, and this feature runs it on your server. It is built so that running one only to check that it boots is safe, in layers, so that no single failure gives an ISO access to the host:

| Layer | What it does |
| :--- | :--- |
| **Isolated network** | By default the machine's network is cut off from everything except what a boot needs: the built-in DHCP and TFTP of its own private network, and this server's HTTP and SMB ports, reached through a small forwarder whose destination OllyPXE fixes. It cannot reach other services on this host, your LAN, your router or the internet. |
| **No privileges** | When OllyPXE runs as root, QEMU is started as the unprivileged `nobody` user, with no extra capabilities, in its own process group. If OllyPXE is not root, QEMU runs as that same user and the page says so. |
| **Syscall filter** | QEMU runs with its seccomp sandbox on (`-sandbox on`): obsolete calls and resource-control changes are denied. It stays allowed to start the forwarder, which is the only helper it runs. Privilege elevation is closed off by the unprivileged user, dropped capabilities and `no_new_privs` instead. |
| **Resource limits** | No core files, a cap on processes and threads, and a cap on the size of any file it writes (the disk size plus 1 GB), so a runaway guest cannot fill the server's disk. Memory and free disk space are checked before it starts, and it is stopped after a time limit. |
| **Minimal hardware** | No serial ports, parallel ports, audio, USB storage, CD-ROM, floppy or monitor: just a network card, a disk, a display and a pointer. Fewer emulated devices mean less attack surface. |
| **Nothing to steal** | QEMU starts with an empty environment (OllyPXE's own holds its secrets), in a private `0700` folder holding only its disk, its firmware variables and a private copy of the boot files. |
| **Locked-down control** | Only administrators can start or control a machine, and the page checks the request's origin like every other change. Console input is a fixed list of keys, mouse buttons and positions, at most 64 events per request; anything else is rejected. |
| **One machine, one client** | The test claims only the virtual machine's own connection (from the server's loopback address) and cannot be claimed by a computer on your network. Every other computer still sees the normal menu. |

What it does **not** defend against, so you can judge the risk:

- **A flaw in QEMU or the kernel.** A guest that exploits a bug in QEMU's emulation and a bug in the sandbox could break out. The layers above make that much harder and limit what an escaped process can do (an unprivileged user with no network access and no secrets), but nothing can promise it is impossible. Keep QEMU updated, and run this feature on a host that is not also holding secrets you cannot afford to expose.
- **Open network.** With **Network: Open** the machine can reach your LAN and the internet exactly as the server can. It is off by default and asks for confirmation.
- **Resource use.** A machine uses the CPU and memory you give it for as long as it runs. The time limit and the one-at-a-time rule bound this.

**How far this has been tested:** BIOS and UEFI boots to a running kernel under the full sandbox (read-only container, dropped capabilities, `nobody`, seccomp, isolated network) with an Alpine netboot ISO, in software emulation. Not yet tested: Windows and Proxmox ISOs, Network: Open, the SMB forward, mouse input, and probing the isolated network from inside the guest (the QEMU flags are checked by unit tests and on the running process, but a guest-side reachability test has not been run).

Passing `/dev/kvm` into the container (or a Proxmox container) is safe within this design: only the unprivileged QEMU process uses it, and it is how hardware acceleration works. KVM is a long-standing, widely used and heavily reviewed interface, but it is also kernel code; if you do not want it exposed, leave it out and the machine runs, slowly, without it.

If your host cannot run QEMU's syscall sandbox (very old kernels or a restrictive container profile), the machine fails to start with a message that says so. You can then set `OLLY_PXE_VM_SANDBOX=off` to turn that one layer off; the page then shows a warning. Prefer fixing the host.

## From scripts (API)

All requests need an administrator login. Starting returns `202` and the machine runs in the background.

```bash
# start (firmware: uefi or bios; interactive keeps the machine up for the console)
curl -u admin:PASSWORD -H 'Content-Type: application/json' \
  -d '{"slug":"ubuntu-24-04-desktop-amd64","provider":"qemu","firmware":"uefi","interactive":true}' \
  http://SERVER:16001/api/boot-tests

curl -u admin:PASSWORD http://SERVER:16001/api/boot-tests              # capabilities, ISOs, limits, history
curl -u admin:PASSWORD http://SERVER:16001/api/boot-tests/ID           # one run with its events
curl -u admin:PASSWORD http://SERVER:16001/api/boot-tests/ID/screen.png
curl -u admin:PASSWORD -H 'Content-Type: application/json' \
  -d '{"events":[{"t":"key","code":"Enter","down":true},{"t":"key","code":"Enter","down":false}]}' \
  http://SERVER:16001/api/boot-tests/ID/input
curl -u admin:PASSWORD -H 'Content-Type: application/json' -d '{"action":"ctrl-alt-del"}' \
  http://SERVER:16001/api/boot-tests/ID/power                           # or "reset"
curl -u admin:PASSWORD -X POST http://SERVER:16001/api/boot-tests/ID/cancel
```

Optional start fields (all validated against the limits above): `memory` (MB), `cpus`, `disk_gb`, `network` (`isolated` or `open`), `boot_order` (`disk-first` or `network-only`), `max_minutes` and `timeout` (seconds the boot check waits).

Without `"interactive": true` the machine is a one-shot test: it boots from the network only, is stopped as soon as the boot check reaches a result, and the run ends with that result. That is what automated checks want.

Input events are `{"t":"key","code":"KeyA","down":true}` (browser key codes), `{"t":"move","x":0.5,"y":0.5}` (pointer position, 0 to 1), `{"t":"button","button":"left","down":true}` and `{"t":"wheel","dir":"up"}`.

A second provider, `manual`, waits for a real computer or a VM you start yourself instead of creating one (add `"client_ip"` to name it). It has no console and no sandbox because OllyPXE does not run it; it exists for scripts that test real hardware.

## Adding another hypervisor

Providers live in `ollypxe/vmprovider.py` and are small (start, stop, is-alive, screenshot, input, power). Proxmox, libvirt, Hyper-V and VirtualBox providers can be added there without touching the rest. A new provider that runs guests must meet the same bar as the QEMU one: no privileges, no network beyond this server by default, and resource limits.

Problems? See [Troubleshooting](troubleshooting.md).
