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

> **Beta.** Domaestro has been tested on one installation only. It relies
> on the Claude Code agent: a change on Anthropic's side can break it without
> notice.

**Domaestro lets you talk with your home the way you want**: by voice on any
Assist satellite (Home Assistant Voice, ESPHome, the companion app), or by
typing or speaking in its panel or in Assist. Claude understands the request,
answers and runs your home with the Home Assistant tools. Formerly
**Voice Agent Bridge**: same app, same settings.

## Why this app

**1. Your own Anthropic API key.**
Requests are billed per use to your key: with `haiku`, usually less than one cent
per question. A Claude plan token can be used instead, at your own risk (see the
Documentation tab).

**2. The Home Assistant toolset.**
Claude runs the official Claude Code agent with the
[ha-mcp](https://github.com/homeassistant-ai/ha-mcp) tools: history, statistics,
automation traces, logs, calendars, apps… It can chain several steps, loads only
the tools it needs and keeps the thread of the conversation, for questions such as
*"why did the office heating stop last night?"*. Simple commands go to local
intents first and do not reach Claude.

**3. Everything in one panel.**
A **Domaestro** panel in the sidebar shows every conversation, whatever the source
(a satellite and its room, the panel, Assist in the app), Claude on the left, you
on the right. Type or tap the microphone to talk from there. The **Memory** window
gathers, in order of weight, the **general instructions** that tell Claude your
rooms, words and rules, its **behaviour** and its **memories**. The log shows the
time, cost and tokens of each request.

## Also

- Memory: say *"remember that…"* and Claude keeps the fact for later conversations;
  ask *"what did we talk about yesterday?"* and it searches the history. Every
  memory is shown, and can be forgotten, in the panel.
- Behaviour: say *"from now on, don't comment after an action"* and Domaestro
  behaves that way for the whole house. Never about safety; your general
  instructions win. Edit it in the panel.
- Domaestro speaks first (off by default): your automations can make Claude speak
  on a satellite when something happens, with quiet hours and a limit per hour.
- Follow-up questions: when Claude asks you something, the satellite keeps
  listening for your answer.
- Position of the person speaking (option, off by default): "turn on the light"
  acts in your room, the room of the satellite or of the Wi-Fi access point of
  your phone. Only the room is sent to Anthropic.
- Read configuration files (option, off by default): Claude can read your YAML
  files to diagnose a problem. Read only, closed list, `secrets.yaml` never read,
  values that look secret masked.
- Safety: no shell or code tools for Claude and no file tool beyond that
  read-only one, read-only option, budget per request, and no unlocking, opening
  or disarming without your explicit "yes".
- English and French.

See the **Documentation** tab for installation and setup.


## Contributing

Bug reports and ideas are welcome: [open an issue](https://github.com/Pintjes/ha-addons/issues/new/choose).
Please include the app version and the relevant lines of the log.

## License

Proprietary, © 2026 Pintjes: see the [EULA](https://github.com/Pintjes/ha-addons/blob/main/voice_agent_bridge/LICENSE)
(French text prevails, English translation included).

Claude Code, downloaded when the image is built, is Anthropic software under
Anthropic's terms. The agent's answers and actions come with no guarantee: do not
use it for safety, alarm or access control. Domaestro is not affiliated
with or endorsed by Anthropic; Claude is a trademark of Anthropic, PBC.
