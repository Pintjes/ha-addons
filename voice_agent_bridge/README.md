<p align="center">
  <img src="logo.png" alt="Domaestro" width="300">
</p>

<p align="center">
  <a href="https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FPintjes%2Fha-addons"><img src="https://img.shields.io/badge/Home%20Assistant-app-41BDF5?logo=home-assistant&logoColor=white" alt="Home Assistant app"></a>
  <img src="https://img.shields.io/badge/dynamic/yaml?url=https%3A%2F%2Fraw.githubusercontent.com%2FPintjes%2Fha-addons%2Fmain%2Fvoice_agent_bridge%2Fconfig.yaml&query=%24.version&label=version&color=blue" alt="Version">
  <img src="https://img.shields.io/badge/arch-amd64%20%7C%20aarch64-informational" alt="Architectures">
  <img src="https://img.shields.io/badge/status-beta-orange" alt="Status: beta">
  <a href="https://github.com/Pintjes/ha-addons/actions/workflows/ci.yml"><img src="https://github.com/Pintjes/ha-addons/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/Pintjes/ha-addons/blob/main/voice_agent_bridge/LICENSE"><img src="https://img.shields.io/badge/license-proprietary-lightgrey" alt="License: proprietary"></a>
</p>

**Domaestro lets you talk with your home, powered by Claude**: by voice on Assist
satellites, or by typing or speaking in its panel or in Assist, with the Home
Assistant tools of ha-mcp. Formerly Voice Agent Bridge.

## What it does

- Answers questions and runs the home with the [ha-mcp](https://github.com/homeassistant-ai/ha-mcp)
  tools: history, statistics, automation traces, logs, calendars.
- Shows every conversation in one panel, with a **Memory** window: general
  instructions, behaviour and memories.
- Keeps facts on request and searches past conversations.
- Speaks first on a satellite, started by an automation (off by default).
- Hands heavy requests to a stronger model, after a "yes" (advanced mode).
- Asks for an explicit "yes" before unlocking, opening or disarming.

## Installation

Requires an Anthropic API key, billed per use.

1. Add the repository `https://github.com/Pintjes/ha-addons` in
   **Settings → Apps → Install app → ⋮ → Repositories**.
2. Install **Domaestro**, paste the API key in **Configuration**, choose the
   language and start the app.
3. Add the **Extended OpenAI Conversation** integration: base URL
   `http://<hostname>:8791/v1` (hostname on the **Info** tab), model `claude`.
4. Create a voice assistant that uses this conversation agent, and select it on
   the satellites.

## Options

| Option | Default | Description |
|---|---|---|
| `anthropic_api_key` | empty | Claude Console API key, billed per use. |
| `language` | `en` | Language of the spoken answers: `en` or `fr`. |
| `model` | `haiku` | `haiku`, `sonnet` or `opus`, or a full model name. |
| `advanced_model` | `claude-opus-5-5` | Model of the heavy requests. Empty: advanced mode off. |
| `read_only` | `false` | Read-only access to the home. |
| `max_budget_usd` | `0.5` | Maximum cost of a request. |
| `memory` | `true` | Facts kept on request and search in past conversations. |
| `web_search` | `true` | Web search for questions outside the home. |

Every option is described in the **Configuration** tab; the rest is in the **Documentation** tab
([DOCS.md](https://github.com/Pintjes/ha-addons/blob/main/voice_agent_bridge/DOCS.md)). Beta: [report an issue](https://github.com/Pintjes/ha-addons/issues/new/choose).

## License

Proprietary, © 2026 Pintjes: see the [EULA](https://github.com/Pintjes/ha-addons/blob/main/voice_agent_bridge/LICENSE) (French text prevails, English translation included).

Claude Code, downloaded when the image is built, is Anthropic software under
Anthropic's terms. The agent's answers and actions come with no guarantee: do not
use it for safety, alarm or access control. Domaestro is not affiliated
with or endorsed by Anthropic; Claude is a trademark of Anthropic, PBC.
