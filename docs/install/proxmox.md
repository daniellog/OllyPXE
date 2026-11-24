# Install on Proxmox VE

One command in the Proxmox shell creates a small Debian container, installs OllyPXE in it and prints the address to open. The container has its own IP address on your network, which is what PXE needs, and it is unprivileged (it has no special access to the Proxmox host).

**Contents**

<!-- toc -->
- [Install](#install)
- [First start](#first-start)
- [Notes](#notes)
<!-- tocstop -->

## Install

Open the Proxmox web page, select your node, choose **Shell**, and run:

```bash
bash -c "$(curl -fsSL https://github.com/daniellog/OllyPXE/releases/latest/download/create-lxc.sh)"
```

With no options it takes the next free container ID, a 32 GB disk, 1 GB of memory, the `vmbr0` bridge and an address from DHCP. When it finishes it prints the address to open.

To choose settings, or to see exactly what it will do first (`--dry-run`), download the script and run it yourself:

```bash
curl -fsSLO https://github.com/daniellog/OllyPXE/releases/latest/download/create-lxc.sh
bash create-lxc.sh --dry-run
bash create-lxc.sh --ctid 210 --hostname olly-pxe --storage local-lvm --disk 64 \
  --bridge vmbr0 --ip 192.168.1.50/24 --gateway 192.168.1.1
```

| Option | Default | Meaning |
| :--- | :--- | :--- |
| `--ctid` | next free | Container ID |
| `--storage` | `local-lvm` if present, else `local` | Where the disk lives; ISOs are stored here, so leave room |
| `--disk` | `32` | Disk size in GB |
| `--memory`, `--cores` | `1024`, `2` | Resources |
| `--bridge` | `vmbr0` | Network bridge |
| `--ip`, `--gateway` | `dhcp` | A fixed address needs both |
| `--installer FILE` | downloaded | Use a local copy of `install.sh` |

A fixed address (or a DHCP reservation) is a good idea, because your router will point at it.

## First start

1. The setup code is printed at the end of the install. To see it again:

   ```bash
   pct exec <ctid> -- cat /var/lib/olly-pxe/first-run-code
   ```

2. Open `http://<container address>:16001/`, enter the code and create your administrator account.
3. Open **Network setup** in the menu and follow it.
4. Tell your network about the boot server: see [Telling computers where to boot](../../README.md#telling-computers-where-to-boot). To avoid touching the router, set `OLLY_PXE_PROXY_DHCP=on` in `/etc/olly-pxe/olly-pxe.env` inside the container and run `systemctl restart olly-pxe` (only if nothing else on the network provides PXE options).

## Notes

- **Firewall:** if the Proxmox firewall is on for this container, allow TCP 16001 and 445 and UDP 69, 4011 and 6666.
- **Upgrade:** run `pct exec <ctid> -- bash -c "curl -fsSL https://github.com/daniellog/OllyPXE/releases/latest/download/install.sh | bash"`. Settings and ISOs are kept.
- **More space:** `pct resize <ctid> rootfs +32G`.
- **Remove:** `pct stop <ctid> && pct destroy <ctid>`.
- Prefer a VM running Docker? Follow [the Docker guide](docker.md) inside the VM.

Problems? See [Troubleshooting](../troubleshooting.md).
