# Troubleshooting

Start with **Network setup** in the OllyPXE web page. It runs the checks below for you, explains anything that is wrong in plain language, and shows the exact values your router needs.

**Contents**

<!-- toc -->
- [A computer does not start booting at all](#a-computer-does-not-start-booting-at-all)
- [The computer starts but cannot reach the menu](#the-computer-starts-but-cannot-reach-the-menu)
- [Secure Boot](#secure-boot)
- [Two servers answering](#two-servers-answering)
- [Windows installer cannot find its files](#windows-installer-cannot-find-its-files)
- [Test ISO does not work](#test-iso-does-not-work)
- [Where are the logs?](#where-are-the-logs)
- [I forgot the administrator password](#i-forgot-the-administrator-password)
- [Still stuck](#still-stuck)
<!-- tocstop -->

## A computer does not start booting at all

| What you see | Likely cause | Fix |
| :--- | :--- | :--- |
| Boots straight to its disk or "no boot device" | Network boot is not enabled in the computer's firmware | Enable "Network boot", "PXE" or "IPv4 PXE" and put it first in the boot order. |
| `PXE-E53: No boot filename received`, "No bootfile name", or it keeps asking for DHCP | Nothing is telling the computer where to boot | Turn on proxy DHCP (`OLLY_PXE_PROXY_DHCP=on`), or set your router's boot options. See [Telling computers where to boot](../README.md#telling-computers-where-to-boot). |
| `PXE-E32: TFTP open timeout`, or it hangs after finding the server | TFTP is not reachable | **Network setup** shows whether TFTP answers. Allow UDP 69 through any firewall; make sure no other TFTP server is on the same address. |
| It worked, then stopped after you put OllyPXE on another address | The router still points at the old address | Update the boot server address in the router, or use proxy DHCP. |
| Wi-Fi computer | Network boot does not work over Wi-Fi | Use a cable. |
| 32-bit UEFI or ARM computer | The bundled boot files are for x86-64 BIOS and UEFI | Not supported. |

## The computer starts but cannot reach the menu

You see iPXE start and then a failure to load `boot.ipxe`.

- **Network setup** shows the address computers are told to use. If it is wrong (for example a container address like `172.17.x.x`), set `OLLY_PXE_HOST` to the machine's real address and restart.
- Allow TCP 16001 through any firewall.
- Computers on a different VLAN need a route to the server on TCP 16001 and UDP 69.

## Secure Boot

The boot files are not signed by Microsoft or your computer's maker, so a computer with **Secure Boot** on will refuse them. Turn Secure Boot off in the firmware settings of the computer you are installing onto. Linux and Windows installers still work with it off, and you can turn it back on afterwards.

## Two servers answering

If your router hands out PXE options **and** `OLLY_PXE_PROXY_DHCP` is on, computers get two answers and may boot unpredictably. Use one or the other. Proxy DHCP never hands out addresses, so it cannot break normal DHCP, but it does add a second PXE answer.

## Windows installer cannot find its files

Windows setup reads its files from a file share (SMB) on the OllyPXE address.

- **Network setup** shows whether the share is running. If it says it was **skipped**, something else on the same address is already using port 445 (for example Samba on the same machine, or Unraid itself). Give OllyPXE its own address ([Unraid](install/unraid.md), [Proxmox](install/proxmox.md) do this by default) or turn the other share off.
- Allow TCP 445 through any firewall.

## Test ISO does not work

- **"This server may not hand files to the unprivileged user..."**: the data folder is on a network or shared mount. Set `OLLY_PXE_VM_DIR` to a local folder or Docker volume (the `docker-compose*.vmtest.yml` add-ons already do); see [Test ISO](test-iso.md).
- **"Virtual machines are not available"** / **"QEMU is not installed"**: use the image with test support (`docker-compose.vmtest.yml`) or install `qemu-system-x86 ipxe-qemu ovmf tesseract-ocr`; see [Test ISO](test-iso.md).
- **It is very slow**: there is no hardware acceleration. Pass `/dev/kvm` into the container, or enable nested virtualisation if OllyPXE itself runs in a virtual machine.
- **The machine never reaches OllyPXE** (the checklist stays at the first line): the virtual machine could not reach the server. Make sure the first-stage boot files exist (**Network setup**) and that `OLLY_PXE_HOST` is an address the server itself can connect to.
- **The result says "delivered", not "booted"**: the boot files were fetched but the guest start could not be confirmed. Install `tesseract-ocr` for the screen text check; some kernels print nothing to the display, so look at the console.
- **The console is blank or slow**: without `/dev/kvm` the machine is emulated in software and the screen updates slowly.

## Where are the logs?

| Installed with | Command |
| :--- | :--- |
| Docker | `docker logs olly-pxe` (follow with `-f`) |
| Portainer | Containers, `olly-pxe`, Logs |
| Unraid | Docker tab, the container's icon, Logs |
| Linux / Proxmox | `journalctl -u olly-pxe -f` |

Boot events from each computer also appear under **Boot activity** in the web page, and early kernel messages from a booting computer arrive there too.

## I forgot the administrator password

Reset it from the machine running OllyPXE (use a new password of at least 12 characters):

```bash
# Docker
docker exec olly-pxe python3 -c "import sys; sys.path.insert(0, '/app'); from ollypxe import db; db.change_password('admin', 'a-new-password-here')"

# Linux / Proxmox container
sudo OLLY_PXE_ROOT=/var/lib/olly-pxe python3 -c "import sys; sys.path.insert(0, '/opt/olly-pxe'); from ollypxe import db; db.change_password('admin', 'a-new-password-here')"
```

Change `admin` if you chose a different username. The password then sits in your shell history, so change it again from **My account** after signing in.

## Still stuck

Open an issue at <https://github.com/daniellog/OllyPXE/issues> and include the version (shown on **Network setup**), the log, and a description of what the computer's screen shows.
