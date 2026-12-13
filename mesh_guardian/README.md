<p align="center">
  <img src="logo.png" alt="Mesh Guardian" width="300">
</p>

<p align="center">
  <a href="https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FPintjes%2Fha-addons"><img src="https://img.shields.io/badge/Home%20Assistant-app-41BDF5?logo=home-assistant&logoColor=white" alt="Home Assistant app"></a>
  <img src="https://img.shields.io/badge/dynamic/yaml?url=https%3A%2F%2Fraw.githubusercontent.com%2FPintjes%2Fha-addons%2Fmain%2Fmesh_guardian%2Fconfig.yaml&query=%24.version&label=version&color=blue" alt="Version">
  <img src="https://img.shields.io/badge/arch-amd64%20%7C%20aarch64-informational" alt="Architectures">
  <img src="https://img.shields.io/badge/status-beta-orange" alt="Status: beta">
  <a href="https://github.com/Pintjes/ha-addons/actions/workflows/ci.yml"><img src="https://github.com/Pintjes/ha-addons/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/Pintjes/ha-addons/blob/main/mesh_guardian/LICENSE"><img src="https://img.shields.io/badge/license-proprietary-lightgrey" alt="License: proprietary"></a>
</p>

**Mesh Guardian keeps Thread / Matter devices online**: recovery of lost nodes, a
live table of every node, border router monitoring and radio advice.

<p align="center">
  <img src="https://raw.githubusercontent.com/Pintjes/ha-addons/main/mesh_guardian/images/screenshot.png" alt="Mesh Guardian page (demo data)" width="900">
</p>

## What it does

- Brings lost Matter nodes back, with the *Automatic recovery* switch (off by default).
- Shows every node in one page: status, role, parent and signal, border router,
  response time, battery and advice.
- Follows the border routers: role, partition, OMR prefix, leader, Thread storms.
- Acts on a node from the page: ping, new link, recovery attempt, interview,
  pairing code, reset.
- Publishes entities and events in Home Assistant (MQTT).

## Installation

Requires Home Assistant OS or Supervised, the Matter integration with the Matter
Server app, the Mosquitto broker app and the MQTT integration.

1. Add the repository `https://github.com/Pintjes/ha-addons` in
   **Settings → Apps → Install app → ⋮ → Repositories**.
2. Install **Mesh Guardian** and start it.
3. Turn on **Show in sidebar**.

## Options

| Option | Default | Description |
|---|---|---|
| `language` | `en` | Language of the log and entities: `en` or `fr`. |
| `ping_after` | `120` | Seconds before the first ping of an unavailable node. |
| `ping_max_attempts` | `6` | Pings before giving up. |
| `advice` | `true` | Advice for the available nodes. |
| `passive_contact` | `false` | IPv6 packets of a node counted as contacts. |
| `matter_server_url` | empty | Address of a Matter Server that is not the Matter Server app. |

Every option is described in the **Configuration** tab; the rest is in the **Documentation** tab
([DOCS.md](https://github.com/Pintjes/ha-addons/blob/main/mesh_guardian/DOCS.md)). Beta: [report an issue](https://github.com/Pintjes/ha-addons/issues/new/choose).

## License

Proprietary, © 2026 Pintjes: see the [EULA](https://github.com/Pintjes/ha-addons/blob/main/mesh_guardian/LICENSE) (French text prevails, English translation included).
