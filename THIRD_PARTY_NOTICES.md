# Third-party software and notices

OllyPXE's own source code is original work, released under the Apache License 2.0 (see `LICENSE` and `NOTICE`). It does not bundle or link against third-party libraries: the
Python application uses only the standard library, and every other component below is run as a separate
program (a subprocess or a container service) or fetched at build or test time. This file lists what is
used, under which license, and whether anything from it is redistributed in this repository.

Open-source status of everything below was checked against the projects' own license statements. No
proprietary software is required to build, run or test OllyPXE.

**Contents**

<!-- toc -->
- [Redistributed in this repository](#redistributed-in-this-repository)
- [Used at build or run time, not redistributed here](#used-at-build-or-run-time-not-redistributed-here)
- [Development and CI tooling](#development-and-ci-tooling)
- [Operating-system images](#operating-system-images)
- [Trademarks](#trademarks)
<!-- tocstop -->

## Redistributed in this repository

| File | Component | License | Notes |
| :--- | :--- | :--- | :--- |
| `assets/grub.efi` | GNU GRUB 2.12 (build `2.12-9+pmx2`, Proxmox's packaging of Debian's GRUB) | GPL-3.0-or-later | A binary. The corresponding source is available from the GRUB project (<https://www.gnu.org/software/grub/>, <https://git.savannah.gnu.org/git/grub.git>) and from Proxmox (<https://git.proxmox.com/?p=grub.git>), tag/version `2.12-9+pmx2`. Used only for the optional UEFI archiso loopback entry. |
| `ipxe/patches/ipxe-fbcon-scale.patch` | Patch to iPXE `src/core/fbcon.c` | GPL-2.0-or-later with the UBDL exception (derivative of iPXE) | Applied to iPXE at build time; not covered by OllyPXE's own license. |
| `ipxe/embed.ipxe` | Script embedded into iPXE builds | OllyPXE's license | Original, three lines. |

## Used at build or run time, not redistributed here

| Component | License | How it is used |
| :--- | :--- | :--- |
| [iPXE](https://ipxe.org/) | GPL-2.0-or-later with UBDL | Cloned from upstream and compiled by `ipxe/build-ipxe.sh`; you build and host the binaries. |
| [wimboot](https://ipxe.org/wimboot) | GPL-2.0-or-later | Supplied by the operator for Windows PE boots; not shipped. |
| [dnsmasq](https://thekelleys.org.uk/dnsmasq/doc.html) | GPL-2.0 or GPL-3.0 | TFTP service in the Docker image (installed from Debian). |
| [Samba](https://www.samba.org/) | GPL-3.0-or-later | SMB shares in the Docker image (installed from Debian). |
| [p7zip](https://github.com/p7zip-project/p7zip) (Debian `p7zip-full`) | LGPL-2.1-or-later; Debian's build excludes the non-free unRAR code | ISO listing and extraction. |
| [wimlib](https://wimlib.net/) (Debian `wimtools`) | GPL-3.0-or-later or LGPL-3.0-or-later | Injecting drivers into Windows `boot.wim`. |
| util-linux (`prlimit`) | GPL-2.0-or-later and others | Resource limits on inspection subprocesses. |
| Python 3.13 and its standard library | PSF-2.0 | Runtime (`python:3.13-slim-bookworm` base image, Debian). |
| Docker / Docker Compose | Apache-2.0 | Packaging and orchestration. |

If you publish a container image built from this repository you become a distributor of the Debian and
GPL components inside it and must provide their corresponding source (Debian publishes it for every
package; `apt-get source <package>` fetches it).

## Development and CI tooling

| Tool | License | Use |
| :--- | :--- | :--- |
| [Ruff](https://github.com/astral-sh/ruff) | MIT | Lint |
| [Bandit](https://github.com/PyCQA/bandit) | Apache-2.0 | Security scan |
| [Gitleaks](https://github.com/gitleaks/gitleaks) | MIT | Secret scan (CLI image, not the licensed GitHub Action) |
| [Hadolint](https://github.com/hadolint/hadolint) | GPL-3.0 | Dockerfile lint (run, not distributed) |
| [Pillow](https://python-pillow.org/) | MIT-CMU (HPND) | `scripts/generate_menu_png.py` and `scripts/generate_favicon.py` only; not a runtime dependency |
| [DejaVu fonts](https://dejavu-fonts.github.io/) | Bitstream Vera license / public domain additions (free to use, modify and redistribute) | Text rendered into `assets/menu*.png`; the fonts themselves are not included |
| [QEMU](https://www.qemu.org/) | GPL-2.0 | End-to-end boot tests |
| [OVMF / EDK II](https://github.com/tianocore/edk2) | BSD-2-Clause-Patent | UEFI firmware for the end-to-end boot tests |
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
