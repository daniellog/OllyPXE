# Install from Windows

OllyPXE is a Linux program, and a network boot server has to sit directly on your network. Docker Desktop and WSL2 hide their containers behind a private virtual network, so other computers cannot reach them. The reliable way to run OllyPXE from a Windows PC is a small **Linux virtual machine with a bridged network connection**, which appears on your network like a separate computer.

> **Better still:** if you have any always-on Linux box, NAS, Raspberry Pi or Proxmox server, use that instead ([Docker](docker.md), [Linux](linux.md), [Proxmox](proxmox.md), [Unraid](unraid.md)). A PC that is switched off cannot boot anything.

**Contents**

<!-- toc -->
- [What you need](#what-you-need)
- [Create the virtual machine](#create-the-virtual-machine)
  - [Hyper-V (Windows Pro, Enterprise, Education)](#hyper-v-windows-pro-enterprise-education)
  - [VirtualBox (any Windows edition, free)](#virtualbox-any-windows-edition-free)
  - [VMware Workstation Player](#vmware-workstation-player)
- [Install Debian and OllyPXE](#install-debian-and-ollypxe)
- [Keep it running](#keep-it-running)
<!-- tocstop -->

## What you need

- A Windows PC that stays on while other computers install from it, connected by **cable** (Wi-Fi adapters usually cannot be bridged).
- About 2 GB of memory and as much disk as the ISOs you want to keep.
- The Debian 12 "netinst" ISO from [debian.org](https://www.debian.org/distrib/netinst).

## Create the virtual machine

Pick one of the virtualisation programs. The important setting is the same in all of them: **bridged networking** on your wired adapter.

### Hyper-V (Windows Pro, Enterprise, Education)

1. Turn on Hyper-V (Windows Features), then open **Hyper-V Manager**.
2. **Virtual Switch Manager**, **New virtual network switch**, **External**, and choose your wired adapter. Leave "Allow management operating system to share this network adapter" ticked.
3. **New**, **Virtual Machine**: Generation 1 or 2 (Generation 2: turn off Secure Boot for the VM), 2048 MB memory, the External switch, a 40 GB or larger disk, and the Debian ISO as the install media.

### VirtualBox (any Windows edition, free)

1. Create a new VM: type Linux, Debian (64-bit), 2048 MB memory, a 40 GB or larger disk.
2. In **Settings**, **Network**, set **Attached to: Bridged Adapter** and choose your wired adapter.
3. Mount the Debian ISO and start the VM.

### VMware Workstation Player

Set the network adapter to **Bridged** (the "Replicate physical network connection state" box can stay off).

## Install Debian and OllyPXE

1. In the Debian installer choose the defaults. At **Software selection** untick the desktop environment and keep **SSH server** and **standard system utilities**.
2. When it reboots, sign in as root (or your user) and run:

   ```bash
   apt-get update && apt-get install -y curl sudo
   curl -fsSL https://github.com/daniellog/OllyPXE/releases/latest/download/install.sh | sudo bash
   ```

3. The installer prints the address and setup code. Open the address from your Windows PC's browser, enter the code, and follow **Network setup**.

Tell your network about the boot server: see [Telling computers where to boot](../../README.md#telling-computers-where-to-boot).

## Keep it running

Set the VM to start automatically with Windows (Hyper-V: *Automatic Start Action*; VirtualBox: use a startup task or run it headless), and give it a fixed address or a DHCP reservation in your router.

Problems? See [Troubleshooting](../troubleshooting.md).
