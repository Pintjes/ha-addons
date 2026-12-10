# The image is built on each machine: Python and the Alpine branch (3.24) are fixed by the base image.
# The Alpine packages are taken at their current version in that branch: Alpine keeps only the last
# revision of a package, so an exact one ("=7.1.5-r0") would make every install fail at its next update.
# usbip (attach, port, list) comes from Alpine; paho-mqtt is installed already built (--only-binary):
# nothing compiled on the machine.
FROM python:3.13.18-alpine3.24

RUN apk add --no-cache linux-tools-usbip kmod hwids-usb \
    && pip install --no-cache-dir --only-binary=:all: "paho-mqtt==2.2.0"

COPY usbip_link.py /
COPY LICENSE /LICENSE

LABEL \
    io.hass.name="USB/IP Link" \
    io.hass.description="Uses the USB devices of another computer and keeps them attached" \
    io.hass.type="addon" \
    io.hass.arch="amd64|aarch64" \
    org.opencontainers.image.title="USB/IP Link" \
    org.opencontainers.image.authors="Pintjes" \
    org.opencontainers.image.source="https://github.com/Pintjes/ha-addons" \
    org.opencontainers.image.licenses="LicenseRef-Proprietary"

CMD [ "python3", "-u", "/usbip_link.py" ]
