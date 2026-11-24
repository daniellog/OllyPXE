# Install on Unraid

OllyPXE runs on Unraid as a Docker container with its **own IP address** on your network. The own address matters: Unraid already uses port 445 for its file shares, and network booting needs its own TFTP and Windows file share.

**Contents**

<!-- toc -->
- [Install](#install)
- [First start](#first-start)
- [Notes](#notes)
<!-- tocstop -->

## Install

1. Open the Unraid web terminal (or SSH in) and download the template:

   ```bash
   wget -O /boot/config/plugins/dockerMan/templates-user/olly-pxe.xml \
     https://raw.githubusercontent.com/daniellog/OllyPXE/main/packaging/unraid/olly-pxe.xml
   ```

2. Go to the **Docker** tab, click **Add Container**, and choose **OllyPXE** from the **Template** list.
3. Leave **Network Type** as `br0` (or another custom network) and give the container a **Fixed IP address** that is outside your router's DHCP range, for example `192.168.1.50`.
4. Check the two folders: **Data** (settings and boot files, default `/mnt/user/appdata/olly-pxe`) and **ISO library** (default `/mnt/user/isos`).
5. Click **Apply**.

## First start

1. Click the container's icon, choose **Logs**, and find the line starting `Setup code`.
2. Choose **WebUI**, enter the code, and create your administrator account.
3. Open **Network setup** in the menu and follow it. It checks everything and shows what your router needs.
4. Tell your network about the boot server: see [Telling computers where to boot](../../README.md#telling-computers-where-to-boot). The easy way is to set **Answer PXE clients automatically** to `on` in the container settings, so your router needs no changes (only if nothing else on the network provides PXE options).

## Notes

- **Custom network on `br0`:** Unraid itself cannot reach a container on `br0` by its own address unless *Host access to custom networks* is enabled under Settings, Docker. Other computers are unaffected, and those are the ones that boot.
- **Upgrade:** use the Docker tab's *Check for updates* and apply the update. Your data is kept.
- **Resources:** a few hundred MB of RAM. ISOs are what take space; keep them on an array or pool share.

Problems? See [Troubleshooting](../troubleshooting.md).
