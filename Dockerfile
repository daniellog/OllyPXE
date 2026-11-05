# OllyPXE image: the HTTP manager plus the two helper daemons it needs
# (dnsmasq for TFTP and smbd for the WinPE install share). One image, three
# containers, each selecting its process in docker-compose.yml.
FROM python:3.13-slim-bookworm

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        p7zip-full \
        util-linux \
        dnsmasq \
        samba \
        wimtools \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY olly_pxe.py dnsmasq-pxe.conf smb-pxe.conf ./
COPY ollypxe/ /app/ollypxe/
COPY assets/ /app/assets/

ENV OLLY_PXE_ROOT=/var/lib/olly-pxe \
    OLLY_PXE_ISO_DIR=/mnt/isos

EXPOSE 16001
CMD ["python3", "/app/olly_pxe.py"]
