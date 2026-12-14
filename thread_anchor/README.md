<p align="center">
  <img src="logo.png" alt="Thread Anchor" width="300">
</p>

<p align="center">
  <a href="https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FPintjes%2Fha-addons"><img src="https://img.shields.io/badge/Home%20Assistant-app-41BDF5?logo=home-assistant&logoColor=white" alt="Home Assistant app"></a>
  <img src="https://img.shields.io/badge/dynamic/yaml?url=https%3A%2F%2Fraw.githubusercontent.com%2FPintjes%2Fha-addons%2Fmain%2Fthread_anchor%2Fconfig.yaml&query=%24.version&label=version&color=blue" alt="Version">
  <img src="https://img.shields.io/badge/arch-amd64%20%7C%20aarch64-informational" alt="Architectures">
  <img src="https://img.shields.io/badge/status-beta-orange" alt="Status: beta">
  <a href="https://github.com/Pintjes/ha-addons/actions/workflows/ci.yml"><img src="https://github.com/Pintjes/ha-addons/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/Pintjes/ha-addons/blob/main/thread_anchor/LICENSE"><img src="https://img.shields.io/badge/license-proprietary-lightgrey" alt="License: proprietary"></a>
</p>

**Thread Anchor keeps a Thread network on one OMR prefix**: the OpenThread border
router of Home Assistant anchors it, so Matter devices are less likely to drop
out when another border router changes its prefix.

## What it does

- Gives the Home Assistant border router a prefix with a high preference: the
  other border routers favor it and withdraw their own.
- Sets it again after each restart of the border router, and checks it every 30 s.
- Without a prefix set, only watches.
- Publishes three entities (MQTT): *OMR prefix anchored*, *Favored OMR prefix*
  and *Thread role*.

## Installation

Requires the OpenThread Border Router app.

1. Add the repository `https://github.com/Pintjes/ha-addons` in
   **Settings → Apps → Install app → ⋮ → Repositories**.
2. Install **Thread Anchor**, turn **Protection mode** off and start it without
   `omr_prefix`.
3. Put the prefix shown by *Favored OMR prefix* in `omr_prefix` and restart.

## Options

| Option | Default | Description |
|---|---|---|
| `omr_prefix` | empty | `/64` OMR prefix kept on the border router. Empty: watch only. |
| `omr_preference` | `high` | Prefix preference: `high`, `med` or `low`. |
| `omr_method` | `auto` | How the prefix is kept on the border router: `auto`, `omrconfig` or `netdata`. |
| `otbr_addon` | `core_openthread_border_router` | Slug of the border router app. |
| `check_interval` | `30` | Seconds between two readings of the border router. |
| `tx_power` | empty | Transmit power of the border router radio, in dBm. Empty: unchanged. |
| `language` | `en` | Language of the log: `en` or `fr`. |
| `debug` | `false` | More details in the log. |

Every option is described in the **Configuration** tab; the rest is in the **Documentation** tab
([DOCS.md](https://github.com/Pintjes/ha-addons/blob/main/thread_anchor/DOCS.md)). Beta: [report an issue](https://github.com/Pintjes/ha-addons/issues/new/choose).

## License

Proprietary, © 2026 Pintjes: see the [EULA](https://github.com/Pintjes/ha-addons/blob/main/thread_anchor/LICENSE) (French text prevails, English translation included).
