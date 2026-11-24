# Install with Docker (Linux)

The quickest route if you already run Docker on a Linux machine, NAS or mini PC. One container does everything: the web page, the boot files, TFTP and the Windows file share.

**Contents**

<!-- toc -->
- [Before you start](#before-you-start)
- [Install](#install)
- [First start](#first-start)
- [Options](#options)
  - [Keeping ISOs in a folder you already have](#keeping-isos-in-a-folder-you-already-have)
- [Upgrade](#upgrade)
- [Build the image yourself](#build-the-image-yourself)
- [Separate containers (advanced)](#separate-containers-advanced)
- [Remove](#remove)
<!-- tocstop -->

## Before you start

- A Linux machine with [Docker Engine](https://docs.docker.com/engine/install/) and the Compose plugin (`docker compose version` should work).
- Docker Desktop on Windows or macOS **cannot** do this: it hides containers behind a virtual network, so computers on your network cannot reach them. Use a [Linux virtual machine](windows.md) instead.
- A wired connection is strongly recommended for the machine running OllyPXE.

## Install

```bash
mkdir olly-pxe && cd olly-pxe
curl -fsSLO https://github.com/daniellog/OllyPXE/releases/latest/download/docker-compose.yml
docker compose up -d
```

That is the whole installation. The container uses the machine's own network, so it needs no port mappings and no settings.

## First start

1. Find the setup code in the log:

   ```bash
   docker compose logs olly-pxe | grep "Setup code"
   ```

2. Open `http://<this machine's address>:16001/` in a browser, enter the code, and choose a username and password. The code works once.
3. Open **Network setup** in the menu. It checks everything and tells you what, if anything, is left to do.
4. Tell your network about the boot server: see [Telling computers where to boot](../../README.md#telling-computers-where-to-boot).

## Options

Settings go in a file called `.env` next to `docker-compose.yml`. Every one is optional:

| Setting | Meaning |
| :--- | :--- |
| `OLLY_PXE_PROXY_DHCP=on` | Answer PXE computers alongside your router, so the router needs no changes. See the warning below. |
| `OLLY_PXE_HOST=192.168.1.50` | The address computers use to reach this machine. Normally detected; set it if **Network setup** says the guess looks wrong. |
| `OLLY_PXE_INTERFACE=eth0` | Only serve on one network interface. |
| `OLLY_PXE_SMB=off` | Do not run the Windows file share (use this if the machine already shares files with Samba). |
| `OLLY_PXE_TFTP=off` | Do not run TFTP (use this if another TFTP server is already there). |
| `OLLY_PXE_TRUSTED_PROXIES=192.168.1.3` | Address of a reverse proxy in front of the web page. |
| `OLLY_PXE_IMAGE=...` | Use a different image, for example one you built yourself. |

> **Proxy DHCP.** With `OLLY_PXE_PROXY_DHCP=on` OllyPXE answers only computers that ask to network boot, and never hands out addresses, so your router stays in charge. Turn it on only when nothing else on the network gives out PXE boot options, otherwise two servers will answer the same computer.

### Keeping ISOs in a folder you already have

The default stores everything in Docker volumes. To use a folder instead, replace the volume lines in `docker-compose.yml`:

```yaml
    volumes:
      - olly-data:/var/lib/olly-pxe
      - /srv/isos:/mnt/isos
```

## Upgrade

```bash
docker compose pull
docker compose up -d
```

Your settings, boot menu and ISOs are kept. Boot files you replaced yourself are never overwritten.

## Build the image yourself

```bash
git clone https://github.com/daniellog/OllyPXE.git && cd OllyPXE
docker build -t olly-pxe:local .
OLLY_PXE_IMAGE=olly-pxe:local docker compose up -d
```

The first build compiles the iPXE boot files and takes several minutes.

## Separate containers (advanced)

`docker-compose.split.yml` runs the web page, TFTP and the file share as three containers, for example to publish them on different interfaces. You then supply `undionly.kpxe`, `ipxe.efi` and `wimboot` in the data directory yourself. Use it with `docker compose -f docker-compose.split.yml up -d --build`.

## Remove

```bash
docker compose down            # keep your data
docker compose down --volumes  # delete data and ISOs too
```

Problems? See [Troubleshooting](../troubleshooting.md).
