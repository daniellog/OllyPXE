# Third-party software and notices

OllyPXE's own source code is original work, released under the Apache License 2.0 (see `LICENSE` and `NOTICE`). It does not link against third-party libraries: the
Python application uses only the standard library, and every other component below is run as a separate
program (a subprocess or a container service). This file lists what is used, under which license, and what is
redistributed in this repository, in the published container image, and in release downloads.

Open-source status of everything below was checked against the projects' own license statements. No
proprietary software is required to build, run or test OllyPXE.

**Contents**

<!-- toc -->
- [Redistributed in this repository](#redistributed-in-this-repository)
- [Redistributed in the container image and release files](#redistributed-in-the-container-image-and-release-files)
- [Corresponding source](#corresponding-source)
- [Used at build or run time, not redistributed](#used-at-build-or-run-time-not-redistributed)
- [Development and CI tooling](#development-and-ci-tooling)
- [Operating-system images](#operating-system-images)
- [Trademarks](#trademarks)
<!-- tocstop -->

## Redistributed in this repository

| File | Component | License | Notes |
| :--- | :--- | :--- | :--- |
| `assets/grub.efi` | GNU GRUB 2.12 (build `2.12-9+pmx2`, Proxmox's packaging of Debian's GRUB) | GPL-3.0-or-later | A binary. Corresponding source: GRUB upstream (<https://ftp.gnu.org/gnu/grub/>, `grub-2.12` tarball) with the Debian/Proxmox packaging and patches applied (Proxmox GRUB repository, <https://git.proxmox.com/?p=grub.git>, tag `2.12-9+pmx2`; Debian packaging at <https://salsa.debian.org/grub-team/grub>). The maintainer will also supply the exact corresponding source for this build on request. Used only for the optional UEFI archiso loopback entry. |
| `ipxe/patches/ipxe-fbcon-scale.patch` | Patch to iPXE `src/core/fbcon.c` | GPL-2.0-or-later with the UBDL exception (derivative of iPXE) | Applied to iPXE at build time; not covered by OllyPXE's own license. |
| `ipxe/embed.ipxe` | Script embedded into iPXE builds | OllyPXE's license | Original, three lines. |

## Redistributed in the container image and release files

The published image (`ghcr.io/<owner>/ollypxe`) and the release downloads (`olly-pxe-boot-files.tar.gz`) contain these third-party programs. They run as separate programs and are not linked into OllyPXE.

| Component | License | In the image as |
| :--- | :--- | :--- |
| [iPXE](https://ipxe.org/) | GPL-2.0-or-later with the UBDL exception | `undionly.kpxe`, `ipxe.efi`, `snponly.efi`: built in the image from upstream commit `65450656e502c2456b9b32b9dff09152f2a754b8`, with `ipxe/patches/ipxe-fbcon-scale.patch` applied and `ipxe/embed.ipxe` embedded. |
| [wimboot](https://ipxe.org/wimboot) | GPL-2.0-or-later | `wimboot` v2.9.0, downloaded from the upstream release and verified against a pinned SHA-256 (see `Dockerfile`). |
| GNU GRUB | GPL-3.0-or-later | `grub.efi`, the same binary as in the repository (above). |
| [dnsmasq](https://thekelleys.org.uk/dnsmasq/doc.html) | GPL-2.0 or GPL-3.0 | Debian package: TFTP and optional proxy DHCP. |
| [Samba](https://www.samba.org/) | GPL-3.0-or-later | Debian package: the Windows setup file share. |
| [p7zip](https://github.com/p7zip-project/p7zip) (Debian `p7zip-full`) | LGPL-2.1-or-later; Debian's build excludes the non-free unRAR code | Debian package: ISO listing and extraction. |
| [wimlib](https://wimlib.net/) (Debian `wimtools`) | GPL-3.0-or-later or LGPL-3.0-or-later | Debian package: injecting drivers into Windows `boot.wim`. |
| [tini](https://github.com/krallin/tini) | MIT | Debian package: init process that reaps child processes. |
| QEMU (`qemu-system-x86`), `ipxe-qemu`, OVMF (`ovmf`), [Tesseract](https://github.com/tesseract-ocr/tesseract) (`tesseract-ocr`) | GPL-2.0 and others; BSD-2-Clause-Patent; Apache-2.0 | **Only** in an image built with `--build-arg VM_TESTS=1` (`docker-compose.vmtest.yml`): Debian packages used by the Test ISO page to create a virtual machine and read its screen. They run as separate programs. The default image does not contain them. |
| util-linux (`prlimit`) | GPL-2.0-or-later and others | Debian package: resource limits on inspection subprocesses. |
| Python 3.13 and its standard library | PSF-2.0 | `python:3.13-slim-bookworm` base image (Debian). |

## Corresponding source

For every GPL or LGPL component above, the exact source is publicly available:

- **iPXE** at the commit named above from <https://github.com/ipxe/ipxe>; the only changes are `ipxe/patches/ipxe-fbcon-scale.patch`, `ipxe/embed.ipxe` and the configuration written by `ipxe/build-ipxe.sh`, all in this repository, so the binaries can be rebuilt exactly with `ipxe/build-ipxe.sh`.
- **wimboot** v2.9.0 from <https://github.com/ipxe/wimboot> (tag `v2.9.0`).
- **GRUB** from the sources named in the first table.
- **Debian packages** with `apt-get source <package>` (Debian publishes the source of every package it distributes), at the versions in the image's base layer.

If you cannot obtain any of this, open an issue and the corresponding source will be provided.

## Used at build or run time, not redistributed

| Component | License | How it is used |
| :--- | :--- | :--- |
| Docker, Docker Compose, BuildKit | Apache-2.0 | Packaging, orchestration and image builds. |
| systemd | LGPL-2.1-or-later | Runs the native Linux install as a service. |
| Debian, Ubuntu (apt) | Various | Base for the native Linux install: `install.sh` installs the packages above from the system's own repositories. |
| GitHub Actions (`actions/*`, `docker/*`) | MIT / Apache-2.0 | CI and release automation. |

If you publish your own build of the image you become a distributor of the components in the first table and
should keep the [Corresponding source](#corresponding-source) statement accurate for it.

## Development and CI tooling

| Tool | License | Use |
| :--- | :--- | :--- |
| [Ruff](https://github.com/astral-sh/ruff) | MIT | Lint |
| [Bandit](https://github.com/PyCQA/bandit) | Apache-2.0 | Security scan |
| [Gitleaks](https://github.com/gitleaks/gitleaks) | MIT | Secret scan (CLI image, not the licensed GitHub Action) |
| [Hadolint](https://github.com/hadolint/hadolint) | GPL-3.0 | Dockerfile lint (run, not distributed) |
| [ShellCheck](https://www.shellcheck.net/) | GPL-3.0 | Lint of the installer scripts (run, not distributed) |
| [Pillow](https://python-pillow.org/) | MIT-CMU (HPND) | `scripts/generate_menu_png.py` and `scripts/generate_favicon.py` only; not a runtime dependency |
| [DejaVu fonts](https://dejavu-fonts.github.io/) | Bitstream Vera license / public domain additions (free to use, modify and redistribute) | Text rendered into `assets/menu*.png`; the fonts themselves are not included |
| [QEMU](https://www.qemu.org/) | GPL-2.0 | End-to-end boot tests, and the virtual machines created by the Test ISO page (optional; see below) |
| [OVMF / EDK II](https://github.com/tianocore/edk2) | BSD-2-Clause-Patent | UEFI firmware for the end-to-end boot tests and the Test ISO page |
| [Alpine Linux](https://alpinelinux.org/) netboot kernel and initramfs | GPL-2.0 and others (per package) | Downloaded at test time as a real kernel to boot; never committed or redistributed |

## Operating-system images

OllyPXE does not include or distribute any operating-system image. The download catalog only stores URLs of
images published by their own projects (Ubuntu, Debian, Alpine, Linux Mint, Fedora, Bazzite, CachyOS,
Clonezilla, GParted, DBAN, virtio-win). Each image is downloaded by the operator from the publisher and
remains under the publisher's license. Windows installation media is never provided; operators bring
their own licensed media.

## Trademarks

Ubuntu, Debian, Fedora, Windows, Proxmox, Clonezilla, VirtIO and other product names are trademarks of
their respective owners and are used only to describe compatibility. OllyPXE is not affiliated with or
endorsed by any of them.
