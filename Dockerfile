# OllyPXE image: the HTTP manager plus the two helper daemons it needs
# (dnsmasq for TFTP and smbd for the WinPE install share). One image, three
# containers, each selecting its process in docker-compose.yml.
# Pinned by digest for reproducible, tamper-evident builds; bump deliberately (docker buildx imagetools inspect python:3.13-slim-bookworm).
FROM python:3.13-slim-bookworm@sha256:c3f3ace1c09d3d90cb79b17c6a1037282e82df75a8870929b2cbc667ddb7898e

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        p7zip-full \
        util-linux \
        dnsmasq \
        samba \
        wimtools \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY olly_pxe.py ./
COPY LICENSE NOTICE THIRD_PARTY_NOTICES.md /usr/share/doc/olly-pxe/
COPY config/ /app/config/
COPY ollypxe/ /app/ollypxe/
COPY assets/ /app/assets/

ENV OLLY_PXE_ROOT=/var/lib/olly-pxe \
    OLLY_PXE_ISO_DIR=/mnt/isos \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

EXPOSE 16001
CMD ["python3", "/app/olly_pxe.py"]
