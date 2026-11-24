# Install on Debian, Ubuntu or any Linux machine

A native install as a systemd service, without Docker. It works on Debian, Ubuntu, Raspberry Pi OS and other apt-based systems (including Proxmox containers: see [the Proxmox guide](proxmox.md), which wraps this).

**Contents**

<!-- toc -->
- [Install](#install)
- [First start](#first-start)
- [Everyday use](#everyday-use)
- [Use Docker instead](#use-docker-instead)
- [Uninstall](#uninstall)
<!-- tocstop -->

## Install

```bash
curl -fsSL https://github.com/daniellog/OllyPXE/releases/latest/download/install.sh | sudo bash
```

The script installs the helpers OllyPXE needs (dnsmasq, Samba, 7-Zip, wimlib), downloads OllyPXE and its boot files, **checks them against the release's published checksums**, installs a systemd service and starts it. It prints the address to open and the setup code. Run it again at any time to upgrade; your settings, boot menu and ISOs are kept.

Read it before running it if you like: it is [packaging/linux/install.sh](../../packaging/linux/install.sh), and `install.sh --help` lists the options.

Where things go:

| Path | Contents |
| :--- | :--- |
| `/opt/olly-pxe` | the program |
| `/var/lib/olly-pxe` | settings, users, boot menu, TFTP files, extracted Windows media |
| `/srv/olly-pxe/isos` | your ISO library (to use another folder, install with `curl ... \| sudo OLLY_PXE_ISO_DIR=/data/isos bash`) |
| `/etc/olly-pxe/olly-pxe.env` | optional settings, such as `OLLY_PXE_PROXY_DHCP=on` |

If your machine already runs its own dnsmasq or Samba, it is left alone. OllyPXE starts its own private copies, and a file share or TFTP server that is already using the port is detected and skipped (shown in **Network setup**).

## First start

1. The installer prints the setup code. To see it again: `sudo cat /var/lib/olly-pxe/first-run-code` (it disappears once used).
2. Open `http://<this machine's address>:16001/`, enter the code and create your administrator account.
3. Open **Network setup** in the menu and follow it.
4. Tell your network about the boot server: see [Telling computers where to boot](../../README.md#telling-computers-where-to-boot).

## Everyday use

```bash
sudo systemctl status olly-pxe          # is it running?
sudo journalctl -u olly-pxe -f          # follow the log
sudo nano /etc/olly-pxe/olly-pxe.env    # change a setting, then:
sudo systemctl restart olly-pxe
```

## Use Docker instead

If you would rather run the container on this machine, `install.sh --docker` downloads the compose file and starts it. See [the Docker guide](docker.md).

## Uninstall

```bash
curl -fsSL https://github.com/daniellog/OllyPXE/releases/latest/download/install.sh | sudo bash -s -- --uninstall
```

This keeps your data and ISOs. Add `--purge` to delete the settings and data in `/var/lib/olly-pxe` and `/etc/olly-pxe` (ISOs are never deleted by the script).

Problems? See [Troubleshooting](../troubleshooting.md).
