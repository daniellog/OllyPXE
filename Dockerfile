# syntax=docker/dockerfile:1.7
# OllyPXE image: the manager plus everything it needs to be a complete PXE server in one container
# (iPXE boot files, wimboot, dnsmasq for TFTP / proxy-DHCP, smbd for the Windows install share).
#
# Pinned by digest for reproducible, tamper-evident builds; bump deliberately
# (docker buildx imagetools inspect python:3.13-slim-bookworm).
ARG PYTHON_IMAGE=python:3.13-slim-bookworm@sha256:c3f3ace1c09d3d90cb79b17c6a1037282e82df75a8870929b2cbc667ddb7898e


# --- Stage 1: build the iPXE boot files (x86 firmware, whatever architecture the image is for) ---------
FROM --platform=$BUILDPLATFORM ${PYTHON_IMAGE} AS ipxe
RUN apt-get update \
 && apt-get install -y --no-install-recommends git make gcc libc6-dev binutils perl liblzma-dev ca-certificates \
 && rm -rf /var/lib/apt/lists/*
COPY ipxe/ /src/ipxe/
ENV OLLY_PXE_BUILD_DIR=/out \
    IPXE_CACHE_DIR=/cache/ipxe.git
# On a non-x86 builder the x86 firmware needs a cross compiler.
RUN --mount=type=cache,target=/cache \
    set -e; \
    if [ "$(dpkg --print-architecture)" != "amd64" ]; then \
        apt-get update && apt-get install -y --no-install-recommends gcc-x86-64-linux-gnu; \
        export CROSS_COMPILE=x86_64-linux-gnu-; \
    fi; \
    /src/ipxe/build-ipxe.sh


# --- Stage 2: wimboot (GPL-2.0+ Windows PE loader), verified against a pinned checksum -------------------
FROM ${PYTHON_IMAGE} AS wimboot
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl ca-certificates \
 && curl -fsSL -o /wimboot https://github.com/ipxe/wimboot/releases/download/v2.9.0/wimboot \
 && echo "5f067ccdc4d084d5bf77b6c853bd0f8402dfc2b4cd1b103d358993ae97fae8e3  /wimboot" > /wimboot.sums \
 && sha256sum -c /wimboot.sums \
 && rm -f /wimboot.sums \
 && rm -rf /var/lib/apt/lists/*


# --- Final image ------------------------------------------------------------------------------------------
FROM ${PYTHON_IMAGE}
ARG VERSION=
LABEL org.opencontainers.image.title="OllyPXE" \
      org.opencontainers.image.description="Self-hosted network boot server: PXE/iPXE menu, ISO library and Windows/Linux installers" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.version="${VERSION}"

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        p7zip-full \
        util-linux \
        dnsmasq \
        samba \
        wimtools \
        tini \
 && rm -rf /var/lib/apt/lists/*

# Optional: `--build-arg VM_TESTS=1` adds QEMU, UEFI firmware and OCR so the Boot tests page can create a disposable
# virtual machine and read its screen. Left out by default because it roughly doubles the image size.
ARG VM_TESTS=0
RUN if [ "$VM_TESTS" = "1" ]; then \
        apt-get update \
     && apt-get install -y --no-install-recommends qemu-system-x86 ipxe-qemu ovmf tesseract-ocr \
     && rm -rf /var/lib/apt/lists/*; \
    fi

WORKDIR /app
COPY olly_pxe.py VERSION ./
COPY LICENSE NOTICE THIRD_PARTY_NOTICES.md /usr/share/doc/olly-pxe/
COPY config/ /app/config/
COPY ollypxe/ /app/ollypxe/
COPY assets/ /app/assets/

# Boot files copied into the data directory on first start (never over files that are already there).
COPY --from=ipxe /out/ /usr/share/olly-pxe/defaults/tftp/
COPY --from=wimboot /wimboot /usr/share/olly-pxe/defaults/assets/wimboot
COPY assets/grub.efi /usr/share/olly-pxe/defaults/assets/grub.efi

ENV OLLY_PXE_ROOT=/var/lib/olly-pxe \
    OLLY_PXE_ISO_DIR=/mnt/isos \
    OLLY_PXE_VERSION=${VERSION} \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

VOLUME ["/var/lib/olly-pxe", "/mnt/isos"]
EXPOSE 16001/tcp 69/udp 4011/udp 445/tcp 6666/udp
HEALTHCHECK --interval=30s --timeout=10s --start-period=20s --retries=3 \
    CMD ["python3", "-c", "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:%s/healthz'%os.getenv('OLLY_PXE_PORT','16001'),timeout=5)"]

# tini reaps the helper daemons' children and forwards SIGTERM for a clean stop.
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python3", "/app/olly_pxe.py"]
