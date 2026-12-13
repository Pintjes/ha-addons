<p align="center">
  <img src="logo.png" alt="Side Door" width="300">
</p>

<p align="center">
  <a href="https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FPintjes%2Fha-addons"><img src="https://img.shields.io/badge/Home%20Assistant-app-41BDF5?logo=home-assistant&logoColor=white" alt="Home Assistant app"></a>
  <img src="https://img.shields.io/badge/dynamic/yaml?url=https%3A%2F%2Fraw.githubusercontent.com%2FPintjes%2Fha-addons%2Fmain%2Fside_door%2Fconfig.yaml&query=%24.version&label=version&color=blue" alt="Version">
  <img src="https://img.shields.io/badge/arch-amd64%20%7C%20aarch64-informational" alt="Architectures">
  <img src="https://img.shields.io/badge/status-beta-orange" alt="Status: beta">
  <a href="https://github.com/Pintjes/ha-addons/actions/workflows/ci.yml"><img src="https://github.com/Pintjes/ha-addons/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/Pintjes/ha-addons/blob/main/side_door/LICENSE"><img src="https://img.shields.io/badge/license-proprietary-lightgrey" alt="License: proprietary"></a>
</p>

**Side Door opens web apps of the local network in the Home Assistant sidebar**,
behind the Home Assistant login, nothing exposed to the Internet.

## What it does

- Shows an app served in plain HTTP inside a Home Assistant opened in HTTPS.
- Rewrites links, redirections and cookies, and relays WebSockets.
- Holds several apps in one panel, each on its tab, with a link to open it from
  a dashboard.
- Opens the apps to administrators only; an app can be shared with named accounts.

Only for apps you trust: an app shown by Side Door runs at the address of Home
Assistant.

## Installation

1. Add the repository `https://github.com/Pintjes/ha-addons` in
   **Settings → Apps → Install app → ⋮ → Repositories**.
2. Install **Side Door**.
3. Set the address of the app in the **Configuration** tab, then start Side Door.
4. Turn on **Show in sidebar**.

## Options

| Option | Default | Description |
|---|---|---|
| `target_url` | empty | Address of the single app, for example `http://192.168.1.10:8000`. |
| `apps` | empty | List of the apps, one per tab, each with its own settings. |
| `rewrite_prefixes` | empty | Texts before a path to rewrite. |
| `auto_settings` | `apply` | Detection of each app's start page at start. |
| `max_body_mb` | `100` | Largest upload, in MB. |
| `timeout` | `120` | Seconds to wait for an answer of the app. |

Every option is described in the **Configuration** tab; the rest is in the **Documentation** tab
([DOCS.md](https://github.com/Pintjes/ha-addons/blob/main/side_door/DOCS.md)). Beta: [report an issue](https://github.com/Pintjes/ha-addons/issues/new/choose).

## License

Proprietary, © 2026 Pintjes: see the [EULA](https://github.com/Pintjes/ha-addons/blob/main/side_door/LICENSE) (French text prevails, English translation included).
