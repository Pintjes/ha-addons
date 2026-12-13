<p align="center">
  <img src="logo.png" alt="USB/IP Link" width="300">
</p>

<p align="center">
  <a href="https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FPintjes%2Fha-addons"><img src="https://img.shields.io/badge/Home%20Assistant-app-41BDF5?logo=home-assistant&logoColor=white" alt="Home Assistant app"></a>
  <img src="https://img.shields.io/badge/dynamic/yaml?url=https%3A%2F%2Fraw.githubusercontent.com%2FPintjes%2Fha-addons%2Fmain%2Fusbip_link%2Fconfig.yaml&query=%24.version&label=version&color=blue" alt="Version">
  <img src="https://img.shields.io/badge/arch-amd64%20%7C%20aarch64-informational" alt="Architectures">
  <img src="https://img.shields.io/badge/status-beta-orange" alt="Status: beta">
  <a href="https://github.com/Pintjes/ha-addons/actions/workflows/ci.yml"><img src="https://github.com/Pintjes/ha-addons/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/Pintjes/ha-addons/blob/main/usbip_link/LICENSE"><img src="https://img.shields.io/badge/license-proprietary-lightgrey" alt="License: proprietary"></a>
</p>

**USB/IP Link uses the USB devices of another computer** (USB/IP: usbipd-win on
Windows) and keeps them attached, again by itself after a restart of that
computer. For Home Assistant in a virtual machine without USB (Hyper-V).

## What it does

- Attaches the device again after the computer that shares it restarts, then
  restarts the apps that use it.
- Finds the device by its `VID:PID`, whatever the USB port.
- Presents it as a local device (`/dev/serial/by-id/…`).
- Publishes one entity per device and the latency of the link (MQTT).

## Installation

1. On Windows, share the device with usbipd-win.
2. Add the repository `https://github.com/Pintjes/ha-addons` in
   **Settings → Apps → Install app → ⋮ → Repositories**, and install **USB/IP Link**.
3. Set `server` and `devices`, then start the app.

## Options

| Option | Default | Description |
|---|---|---|
| `server` | empty | Address of the computer that shares the devices. |
| `server_port` | `3240` | USB/IP server port. |
| `devices` | `ZBT-2` | Devices to attach, by `VID:PID` or bus id. |
| `check_interval` | `10` | Seconds between two checks of the link. |
| `restart_addons` | empty | Apps restarted after a new attachment. |
| `language` | `en` | Language of the log: `en` or `fr`. |
| `debug` | `false` | More details in the log. |

Every option is described in the **Configuration** tab; the rest is in the **Documentation** tab
([DOCS.md](https://github.com/Pintjes/ha-addons/blob/main/usbip_link/DOCS.md)). Beta: [report an issue](https://github.com/Pintjes/ha-addons/issues/new/choose).

## License

Proprietary, © 2026 Pintjes: see the [EULA](https://github.com/Pintjes/ha-addons/blob/main/usbip_link/LICENSE) (French text prevails, English translation included).

The idea comes from [rogerfar/ha-usbip-client](https://github.com/rogerfar/ha-usbip-client);
USB/IP Link is written anew and uses none of its code.
