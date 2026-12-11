# Domaestro

Talk with your home, by voice or text, powered by Claude. Domaestro answers the
requests of Assist (voice satellites, the companion app) and of its own panel,
and acts on your home through the Home Assistant tools.

## What you need

- Home Assistant OS or Supervised.
- An Anthropic API key (pay per use), or a Claude plan token
  (`claude setup-token`, Pro or Max plan). Anthropic's terms restrict the use of
  plan credentials by third-party apps: a plan token is used at your own risk.
- [Extended OpenAI Conversation](https://github.com/jekalmin/extended_openai_conversation)
  (HACS), to connect Assist to Domaestro.

## Installation

1. Add the repository `https://github.com/Pintjes/ha-addons` and install **Domaestro**.
2. Paste your API key in **Configuration**, choose the language, start the app.
3. Add the **Extended OpenAI Conversation** integration:
   base URL `http://<hostname>:8791/v1` (hostname on the **Info** tab),
   model `claude`, functions empty.
4. Create a voice assistant that uses this conversation agent, and select it on
   your satellites.

## The panel

The **Domaestro** panel in the sidebar shows every conversation. The
**Memory** window holds the general instructions, the behaviour, the memories
and the blocked devices.

## Safety

- Unlocking, opening, disarming and changes to Home Assistant need an explicit
  "yes".
- Blocked devices are never controlled.
- A **Read-only** option and a budget per request are available.

## Beta

Tested on one installation. Reports are welcome:
[open an issue](https://github.com/Pintjes/ha-addons/issues/new/choose).

## License

See the [License section of the README](https://github.com/Pintjes/ha-addons/blob/main/voice_agent_bridge/README.md#license).
