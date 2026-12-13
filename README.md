<p align="center"><img src="images/pintjes-logo.png" alt="Pintjes" width="160"></p>

# Home Assistant apps by Pintjes

[![Add repository to my Home Assistant][repo-badge]][repo-link]
[![CI][ci-badge]][ci-link]
[![License: proprietary][license-badge]][license-link]

App repository for [Home Assistant](https://www.home-assistant.io/).

## Apps

| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp; | App | Version | Description |
|:-:|---|:-:|---|
| <img src="mesh_guardian/icon.png" width="48" alt=""> | **[Mesh Guardian](mesh_guardian/)** | ![version][mg-version] | Helps keep your Thread / Matter devices online: recovery of lost nodes (off by default), a live table of every node, border router monitoring and radio advice. Beta. |
| <img src="thread_anchor/icon.png" width="48" alt=""> | **[Thread Anchor](thread_anchor/)** | ![version][ta-version] | Keeps your Thread network on one OMR prefix: the OpenThread border router of Home Assistant anchors it, so Matter devices are less likely to drop out when another border router changes its prefix. Beta. |
| <img src="voice_agent_bridge/icon.png" width="48" alt=""> | **[Domaestro](voice_agent_bridge/)** | ![version][vab-version] | Talk with your home your way, powered by Claude: by voice on your Assist satellites, or by typing or speaking in its panel or in Assist, with the Home Assistant tools of ha-mcp. Anthropic API key required. Formerly Voice Agent Bridge. Beta. |
| <img src="side_door/icon.png" width="48" alt=""> | **[Side Door](side_door/)** | ![version][sd-version] | Opens web apps of your local network in the Home Assistant sidebar, behind the Home Assistant login, nothing exposed to the Internet. Beta. |
| <img src="usbip_link/icon.png" width="48" alt=""> | **[USB/IP Link](usbip_link/)** | ![version][ul-version] | Uses the USB devices of another computer (USB/IP: usbipd-win on Windows) and keeps them attached: again by itself after a restart of that computer. For Home Assistant in a virtual machine without USB (Hyper-V). Beta. |

## Installation

1. Click the button below, or add `https://github.com/Pintjes/ha-addons` in
   **Settings → Apps → Install app → ⋮ → Repositories**.

   [![Add repository to my Home Assistant][repo-badge]][repo-link]

2. Find the app in the store and click **Install**.

## Support

Something wrong, or an idea? [Open an issue](https://github.com/Pintjes/ha-addons/issues/new/choose).

## License

© 2026 Pintjes. The apps are proprietary: source public to read, not to copy, modify or redistribute without permission. See the `LICENSE` file of each app.

Not affiliated with or endorsed by Anthropic, the Connectivity Standards Alliance or the Thread Group.

[repo-badge]: https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg
[repo-link]: https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FPintjes%2Fha-addons
[ci-badge]: https://github.com/Pintjes/ha-addons/actions/workflows/ci.yml/badge.svg
[ci-link]: https://github.com/Pintjes/ha-addons/actions/workflows/ci.yml
[license-badge]: https://img.shields.io/badge/license-proprietary-lightgrey
[license-link]: https://github.com/Pintjes/ha-addons/blob/main/LICENSE
[mg-version]: https://img.shields.io/badge/dynamic/yaml?url=https%3A%2F%2Fraw.githubusercontent.com%2FPintjes%2Fha-addons%2Fmain%2Fmesh_guardian%2Fconfig.yaml&query=%24.version&label=&color=blue
[vab-version]: https://img.shields.io/badge/dynamic/yaml?url=https%3A%2F%2Fraw.githubusercontent.com%2FPintjes%2Fha-addons%2Fmain%2Fvoice_agent_bridge%2Fconfig.yaml&query=%24.version&label=&color=blue
[sd-version]: https://img.shields.io/badge/dynamic/yaml?url=https%3A%2F%2Fraw.githubusercontent.com%2FPintjes%2Fha-addons%2Fmain%2Fside_door%2Fconfig.yaml&query=%24.version&label=&color=blue
[ul-version]: https://img.shields.io/badge/dynamic/yaml?url=https%3A%2F%2Fraw.githubusercontent.com%2FPintjes%2Fha-addons%2Fmain%2Fusbip_link%2Fconfig.yaml&query=%24.version&label=&color=blue
[ta-version]: https://img.shields.io/badge/dynamic/yaml?url=https%3A%2F%2Fraw.githubusercontent.com%2FPintjes%2Fha-addons%2Fmain%2Fthread_anchor%2Fconfig.yaml&query=%24.version&label=&color=blue
