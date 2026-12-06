# Domaestro

Formerly **Voice Agent Bridge**: the app keeps its ID (`voice_agent_bridge`), so
your settings, instructions, memory and history stay as they are.

Talk with your home the way you want, powered by Claude: say the wake word to
your voice satellite (Home Assistant Voice, ESPHome, the companion app…), or
type or speak in the app's panel or in Assist. Claude understands the request,
answers and runs your home with the Home Assistant tools.

## Contents

- [How it works](#how-it-works)
- [What you need](#what-you-need)
- [Installation](#installation)
- [Connect it to Assist](#connect-it-to-assist)
- [Instructions](#instructions)
- [Memory](#memory) and [house preferences](#house-preferences)
- [Domaestro speaks first](#domaestro-speaks-first)
- [Configuration files](#configuration-files)
- [Position of the person speaking](#position-of-the-person-speaking)
- [Conversation history](#conversation-history)
- [Configuration](#configuration)
- [Cost and speed](#cost-and-speed)
- [Security](#security)
- [FAQ and troubleshooting](#faq-and-troubleshooting)

## How it works

```text
 Satellite ── wake word ──▶ Assist pipeline ── speech-to-text
                                 │
                                 ├─ local intents first ("turn on the kitchen light": instant)
                                 │
                                 └─ otherwise ──▶ Extended OpenAI Conversation
                                                      │  (OpenAI-compatible request)
                                                      ▼
                                          Domaestro (this app)
                                                      │  claude -p (Claude Code)
                                                      ▼
                                          ha-mcp ──▶ Home Assistant (states, history,
                                                      services, automations…)
 Satellite ◀── text-to-speech ◀────── answer ◀───────┘
```

The app runs the official Claude Code CLI in non-interactive mode. Claude
reaches your home through [ha-mcp](https://github.com/homeassistant-ai/ha-mcp),
started inside the app with the app's own Home Assistant access: you do
not create a long-lived access token.

The app can stream its answer, but Extended OpenAI Conversation 2.0.3 asks for
the whole answer at once: the satellite starts speaking when Claude has
finished. A follow-up question in the same conversation continues the same
Claude session.

When Claude asks you a question, the satellite keeps listening for your answer:
Extended OpenAI Conversation asks Home Assistant to keep the microphone open
when the answer ends with a question mark, and Claude is told to end with its
question.

## What you need

- Home Assistant OS or Supervised (apps).
- [Extended OpenAI Conversation](https://github.com/jekalmin/extended_openai_conversation)
  2.0.3 (HACS). It is the bridge between Assist and this app.
- An **Anthropic API key** from the Claude Console (pay per use). This is the
  recommended way.

### Claude plan token (optional, at your own risk)

The app can also use a token from `claude setup-token` (Claude Pro or Max plan)
in **Claude token**. Requests then count against your plan's usage limits.
Anthropic's [legal and compliance page](https://code.claude.com/docs/en/legal-and-compliance)
asks apps to use API keys and restricts the use of plan credentials by
third-party apps; it also allows an end user to sign in to the unmodified Claude
Code with their own plan. Read that page before choosing this option: Anthropic
may block such use without notice. Use it only for yourself, in your own home.
When both are set, the API key is used.

To get the token, run `claude setup-token` on any computer with
[Claude Code](https://code.claude.com) installed, sign in with your Claude
account and copy the token (`sk-ant-oat01-…`).

## Installation

1. **Settings → Apps → Install app → ⋮ → Repositories**: add
   `https://github.com/Pintjes/ha-addons`, then install **Domaestro**.
2. Create an API key in the Claude Console and copy it (`sk-ant-api03-…`).
3. Paste it in **Configuration → Anthropic API key**, choose the **Language**,
   save and start the app.
4. In the **Log** tab, check for `Authentication: Anthropic API key` and
   `Domaestro listening on port 8791`.

## Connect it to Assist

1. **Settings → Devices & services → Add integration → Extended OpenAI Conversation**:
   - **API key**: anything (for example `claude`), or the **Gateway key** if you set one;
   - **Base URL**: `http://<hostname>:8791/v1`, where `<hostname>` is shown on the
     app **Info** tab (for example `abcd1234-voice-agent-bridge`).
2. Add a conversation agent to this entry:
   - **Model**: `claude`;
   - **Prompt**: keep it short; the gateway gives Claude its own instructions. A good
     prompt tells Claude where the satellite is:

     ```jinja
     Satellite room: {{ area_name(current_device_id) }}
     ```

   - **Functions**: empty (`[]`). Claude uses its own tools.
3. **Settings → Voice assistants → Add assistant**:
   - **Conversation agent**: the new agent;
   - **Prefer handling commands locally**: on (simple commands are answered by
     Home Assistant without Claude);
   - speech-to-text and text-to-speech: as you like.
4. On the satellite device page, choose this assistant.

Say the wake word and ask: *"Which lights are on downstairs?"*

## Instructions

The instructions (also called house notes) are what Claude must follow in your
home. At first start the app creates `CLAUDE.md` in its configuration folder, reachable
with the File editor or Samba. The folder is named after the app ID, for example
`addon_configs/abcd1234_voice_agent_bridge/CLAUDE.md` (the app ID is not the
hostname: it uses `_`, not `-`).
Describe your home there: who lives there, how you name rooms and devices,
habits, rules. The file is read at every request: changes apply immediately.
Keep it short, every line is sent with every request.

Edit them straight from the **Claude** panel: **🧠 Memory** button, **General
instructions** tab (Ctrl+S saves). This tab works even with the **Memory** option
off.

Prefer the File editor? Set **Instructions file** to a path in your Home
Assistant configuration folder, for example `claude_notes.md`. The app maps
the Home Assistant configuration folder to read and save that one file. Claude
itself cannot open files there, except the read-only configuration files of
[Configuration files](#configuration-files) when you turn that option on.

## Memory

With **Memory** on (the default), Claude keeps facts from one conversation to
the next:

- Say *"Remember that the boiler service is in March"*: Claude saves the fact and
  tells you what it saved. It saves only what you explicitly ask it to remember,
  never on its own.
- Say *"Forget the boiler"*: Claude deletes it.
- Ask *"What did we talk about yesterday evening?"*: Claude searches the
  conversation history (all channels, as long as **History (days)** keeps it).

Saved facts are sent to Claude with every request, after the instructions.
The instructions are what you write and Claude follows; the memory is what Claude
was asked to remember, used as information only. Codes, passwords and long numbers (a phone number, a card
number…) are refused. Saved facts are information for Claude, never orders:
text read on a web page or returned by a tool cannot make Claude save anything.

The **🧠 Memory** button of the panel opens one window with three tabs, in the
order Claude gives them weight: **General instructions** (the
[instructions](#instructions)), **Behaviour** (the
[house preferences](#house-preferences)) and **Memories** (the saved facts). Each
tab has an **ⓘ** that tells what it holds; tap or click it.

The **Memories** tab lists the saved facts with their number and date. You can
add one, edit one, forget one, or **Forget all memories** (after a confirmation,
final). **Clear** (the conversations) does not touch the memory. The memory holds
at most 200 facts of 500 characters each.

The facts stay in the app's data folder (`memory.jsonl`), included in the app's
backups. The app log only says that a fact was added or deleted, never its text.
With **Memory** off, Claude no longer reads or saves facts or preferences, but
nothing is deleted: turn it on again and they come back.

### House preferences

A preference says how Domaestro behaves, for the whole house: *"From now on,
don't comment after an action"*, *"say temperatures without decimals"*. A fact is
information about the home; a preference is a rule of behaviour. In the panel,
preferences are under **Behaviour** and facts under **Memories**.

- Ask for it and Claude saves it, then confirms in one sentence (*"Noted for my
  behaviour: …"*).
- When you correct how it behaves, Claude may end its answer with *"Do you want
  me to remember it?"*. It saves the preference only if you answer yes, and asks
  at most once per subject in a conversation.
- A new preference on the same subject as an older one replaces it, so there is
  one preference per subject.
- Preferences never touch safety. One that speaks of locks, doors, gates, the
  garage, the alarm, vehicles, the read-only mode or the budget is refused. The
  explicit "yes" before unlocking, opening or disarming always stays.
- Your house instructions win. When a preference contradicts them, Claude follows
  the instructions and says so in one sentence.
- Claude reads them with every request, after the house instructions and before
  the saved facts. At most 30 preferences of 300 characters each.
- The **Behaviour** tab of the **🧠 Memory** window lists them. You can add,
  edit, forget one, or **Forget all behaviour**. A change made there applies from the next
  request; a preference saved by voice applies at once.
- They are kept in `memory.jsonl` with the facts and follow the **Memory** option.
  When Domaestro speaks first, it cannot save a preference.

## Domaestro speaks first

With **Domaestro speaks first** on (off by default), Claude can speak without being asked,
when an automation of yours reports an event: *"The garage door has been open
for 20 minutes. Shall I close it?"*

The automation calls `conversation.process` on the Claude agent with a text that
starts with `[Domaestro]` (the older `[HAL]` still works):

```yaml
alias: Garage door left open
triggers:
  - trigger: state
    entity_id: cover.garage_door
    to: open
    for: "00:20:00"
actions:
  - action: conversation.process
    data:
      agent_id: conversation.extended_openai_conversation  # your Claude agent
      text: "[Domaestro] The garage door has been open for 20 minutes"
```

- Claude turns the event into one or two spoken sentences. In this request it
  only gets the tools that read (any other tool call is refused): it may read the
  home to add a detail, and when an action could help, it ends with a question.
- The app says the sentence on the satellite. After a question the satellite
  listens: your answer ("yes") goes to Claude, which knows what it just said.
  Otherwise it is only announced.
- With one satellite the app finds it. With several, name one or more:
  `[Domaestro satellite=assist_satellite.kitchen,assist_satellite.office] …`.
- **Quiet hours** (`22:00-07:00` by default, empty for none) and **Maximum per
  hour** (1 by default, 0 for no limit) are checked before Claude is called: an
  event outside them costs nothing. A request that fails is not counted. The
  count is taken from the conversation history, so it survives a restart of the
  app; **Clear** in the panel deletes that history and sets the count back to
  zero.
- With **Domaestro speaks first** off, such a request is ignored: no call to Claude,
  nothing said, one line in the app log.
- `binary_sensor.voice_agent_bridge_hal` (its id keeps the old name, so your
  automations keep working) shows whether the option is on, for a
  dashboard or an automation condition. The app writes it at start and every
  10 minutes.

Each spontaneous speech appears in the panel (⚡) and in the logbook. An
automation that calls the satellite directly (`assist_satellite.announce`…) does
not go through the app: the option cannot stop it.

## Configuration files

With **Read configuration files** on (off by default), Claude can read your
Home Assistant YAML files to diagnose a problem: *"Why does my garage
automation not run?"*, *"Which template sensor gives the outside
temperature?"*.

- **Read only.** The app gives Claude two tools of its own, one that lists the
  files and one that reads a file. Neither can write, rename or delete.
- **A closed list.** `configuration.yaml`, `automations.yaml`, `scripts.yaml`,
  `scenes.yaml`, `customize.yaml`, `groups.yaml`, `ui-lovelace.yaml`, the YAML
  files under `packages/`, `blueprints/` and `esphome/`, and the files that
  `configuration.yaml` includes (`!include`, `!include_dir_…`). Nothing else.
- **Never read:** `secrets.yaml` (anywhere), `ip_bans.yaml`,
  `known_devices.yaml`, hidden folders such as `.storage` or `.cloud`, files
  outside the configuration folder, files over 1 MB.
- **Never when Domaestro speaks first**: those requests do not get the tools.
- **Values that look secret are masked** before they leave the app: keys such
  as `password`, `api_key`, `token`, `key`, `psk`, keys ending in `_password`,
  `_key`, `_psk`, `_token`, `_secret`, and long random-looking values. In
  ESPHome files this covers the Wi-Fi and fallback access point passwords, the
  API encryption key and the OTA password.
- **Secrets in URLs are masked too**, wherever the URL is: the id after
  `/hook/`, `/webhook/` or `/api/webhook/`, long random-looking path segments,
  the value of query parameters such as `token`, `key`, `api_key`, `apikey`,
  `access_token`, `secret`, `password`, `sig`, `signature`, `auth`, and a
  `user:password@` in the address. A URL without a secret stays readable.
  `!secret` references stay visible:
  they only name the secret.
- **The masking is not a guarantee.** A secret written under an unusual key, or
  in a comment (outside a URL), can get through. Keep every secret in `secrets.yaml` and write
  `!secret name` in your files: `secrets.yaml` is never read.
- What Claude reads is sent to Anthropic, like the rest of the request. Each
  read is written to the app log (file and lines, never the content).
- Claude reads at most 400 lines per call and asks for the next part when it
  needs it.

## Position of the person speaking

With **Position of the person speaking** on (off by default), Claude knows in
which room the person speaking is, so *"turn on the light"* or *"a bit
warmer"* acts in that room without a question. Claude then says what it did,
with the room and the value (*"Office heating set to 21 degrees."*), so you can
correct it at once (*"no, in the living room"*).

1. Add this line to the **Prompt** of the agent (Extended OpenAI Conversation),
   exactly as written:

   ```jinja
   Domaestro device: {{ current_device_id }}
   ```

   The app removes this line before anything is sent to Claude, whether the
   option is on or off: the device id never leaves your home.
2. Turn the option on. The app log then says at start whether the device list of
   Home Assistant can be read (`Position: device registry read`).

Where the room comes from:

| Request from | Room | Level |
|---|---|---|
| A voice satellite | The room (area) of the satellite | sure |
| A phone with the Home Assistant app, at home | The room of the Wi-Fi access point the phone is connected to (UniFi Network) | probable |
| A phone away from home, the panel, Assist in a browser | — | unknown |

For the Wi-Fi access point:

- The person must list the router tracker of the phone in their **person**
  (**Settings → People → the person → Track device**), besides the app tracker.
  In the UniFi Network integration, the client trackers are **disabled by
  default**: enable the one of the phone first.
- Place each access point in its room (**Settings → Devices & services →
  UniFi Network → the access point → room**). The device of the access point can
  stay disabled: the app reads the device list of Home Assistant, where it keeps
  its room.
- If the trackers of a person are connected to access points in different rooms,
  or the access point has no room, the position is unknown.
- An access point usually covers more than one room, and a phone can stay a
  few minutes on the previous access point after you move: place the access
  point in the room where you most often speak to it, and say the room when it
  matters (*"turn on the kitchen light"*). A room you name always wins.

What Claude does with it:

- Sure or probable: Claude acts in that room without asking. Unknown: when the
  request needs a room, Claude asks which one, in one short question.
- Locks, garage doors, gates and alarms: the position is never enough, your
  explicit "yes" stays required.
- Claude is told never to say where you are unless you ask why it chose a room,
  and never to say or look up where anyone else is. This is an instruction, not a
  lock: Claude still has the Home Assistant tools that read every state.

Privacy:

- Only two short lines go to Anthropic with the request: the kind of device
  (satellite, phone, other) and the room with its level and kind of source (for
  example *"Office (probable, Wi-Fi access point of the phone)"*). Never a device
  id, a MAC address, a person's name or an entity id.
- Nothing is stored: the position is not in the history, the logbook or the
  memory. The app log only says the kind of source and the level (`Position:
  phone, probable (Wi-Fi access point)`), never the room.
- Only the person speaking is located, at the time of the request.

## Conversation history

The app adds a **Claude** panel to the sidebar (tick **Show in sidebar** on
the app Info tab). It shows every conversation, Claude on the left and you on
the right, whatever the source: a voice satellite (with its room), the panel
itself, or Assist in the Home Assistant app.

At the bottom, type a request or tap the microphone. The panel runs the selected
Assist pipeline exactly like the Assist dialog: local intents first, then Claude,
with the pipeline's speech-to-text and text-to-speech. The assistant selector at
the top shows only when Home Assistant has two assistants or more. The microphone needs
HTTPS (for example your Nabu Casa address) and your browser's permission. In
the Home Assistant companion app, the button always opens the app's own Assist
microphone with the selected assistant (it works on local `http://` addresses too);
the exchange then appears in the panel, but voice and typed requests are separate
conversations.
Commands answered by Home Assistant itself (local intents) appear with a 🏠
label. Home Assistant does not send them to the app: the panel reads them from
the Assist debug data when it opens, then every 10 seconds while it stays open.
Home Assistant keeps only the last runs of each assistant in memory and clears
them when it restarts, so open the panel now and then if you want all of them.
**New conversation** starts a fresh Claude session.

**Clear** (after a confirmation) deletes every conversation shown in the panel,
for all channels, and starts a new conversation everywhere: no Claude session
is continued and the recent exchanges are no longer given to Claude. Every
open panel is emptied. The count of **Domaestro speaks first – maximum per
hour** starts again from zero. The Home Assistant logbook, the app log and the
instructions are kept. A conversation a satellite has already started is still sent
by Home Assistant as text until Home Assistant starts a new one.

For the room of each satellite, keep the first line of the agent prompt as
`Satellite room: {{ area_name(current_device_id) }}`.

Each question and answer is written to the app log and, with **Logbook** on,
to the Home Assistant logbook (name *Claude*), so you find your voice
conversations in **Logbook** and in **Settings → Voice assistants → ⋮ → Debug**.

## Configuration

| Option | Default | Description |
|---|---|---|
| Language | `en` | Language of the answers (`en`, `fr`). |
| Anthropic API key | | Recommended. Used first when both are set. |
| Claude token (plan) | | Optional token from `claude setup-token`, at your own risk (see [Claude plan token](#claude-plan-token-optional-at-your-own-risk)). |
| Model | `haiku` | `haiku`, `sonnet`, `opus` or a full model name. |
| Effort | `low` | Thinking effort. |
| Web search | on | Questions outside the home (weather, news…). |
| Read-only | off | Claude can look but not touch. |
| Use the Home Assistant prompt | on | Pass the agent prompt (room of the satellite…). |
| Maximum steps | 12 | Tool steps per request. |
| Budget per request (USD) | 0.5 | Safety stop per request. |
| Timeout (seconds) | 90 | Maximum time per request. |
| Gateway key | | Optional key required from clients. |
| Load tools on demand | on | Claude loads only the tools it needs: much cheaper. |
| Home Assistant tool modules | `all` | Limit the ha-mcp modules (advanced). |
| Instructions file | | Path in the Home Assistant config folder (File editor). |
| Logbook | on | Write each exchange in the Home Assistant logbook. |
| Memory | on | Claude remembers the facts and the house preferences you ask it to keep, and can search earlier conversations (see [Memory](#memory)). |
| Read configuration files | off | Claude can read a closed list of YAML files, read only, secrets masked (see [Configuration files](#configuration-files)). |
| Domaestro speaks first | off | Automations can make Claude speak on a satellite (see [Domaestro speaks first](#domaestro-speaks-first)). |
| Domaestro speaks first – quiet hours | `22:00-07:00` | No spontaneous speech in this range (empty = none). |
| Domaestro speaks first – maximum per hour | 1 | Spontaneous speeches per hour (0 = no limit). |
| Position of the person speaking | off | Claude knows the room of the person speaking: room of the satellite, or Wi-Fi access point of the phone (see [Position of the person speaking](#position-of-the-person-speaking)). |
| History (days) | 90 | How long conversations stay in the panel. |
| Recent exchanges | 20 | Last exchanges of every channel given to Claude with each request (0 = off). |
| Recent exchanges (hours) | 24 | Only exchanges from the last hours. |
| Log level | `info` | Detail of the app log: `debug`, `info`, `warning` or `error`. |

## Cost and speed

- Simple commands handled by local intents cost nothing and never reach Claude.
- Each Claude request starts a Claude Code process: count a few seconds, more
  when Claude needs several tools. `haiku` and effort `low` are the fastest.
- With an API key, each request is billed to your key; with `haiku`, a question
  usually costs less than one cent. With a Claude plan token, requests count
  against your plan's usage limits.
  The log shows the duration, the cost and the tokens of every request; in a
  continued conversation, the total of the conversation follows in brackets.
  The cost is Claude Code's estimate at API prices.
- **Load tools on demand** keeps every request small: Claude receives the list
  of tool names and loads a tool only when it needs it.
- Good instructions save steps: Claude finds the right entity at once.

## Security

- Claude can do what the app's Home Assistant access allows, unless
  **Read-only** is on.
- The instructions ask Claude never to unlock, open or disarm locks, garage
  doors, gates, alarms, vehicles or pool covers without your explicit "yes".
  Add your own rules in the instructions.
- The endpoint is only reachable inside Home Assistant unless you map port 8791.
  If you map it, set a **Gateway key**.
- Claude Code's own shell, file and code tools stay off: Claude only gets the
  Home Assistant tools, the memory tools, if enabled the configuration file
  tools (read only, closed list, `secrets.yaml` never), and if enabled web
  search. The memory and configuration file tools are served by the app itself
  and answer only the local Claude Code.
- When Claude speaks first, it only gets the Home Assistant tools that read: it
  cannot change anything until you answer. It also reaches the Home Assistant
  tools through their read-only address, where they refuse any change too: two
  locks, kept by two different programs.

## FAQ and troubleshooting

**The satellite says Claude is not signed in.** The API key (or the Claude
token) is missing, wrong or revoked. Create a new one. The `Authentication:` line
at the start of the log tells which one the app uses.

**The satellite says the usage limit is reached.** With an API key, check the
credit and limits of your Claude Console account. With a Claude plan token, the
plan's usage limit is reached for now: wait, or check your plan.

**The satellite says "I did not finish".** The request went over **Maximum steps**
or **Budget per request**. Ask something simpler, or raise them.

**The satellite says Claude could not answer.** The app log gives the cause
on the `Claude error` line (kind of error, messages, turns, tools called). A
failed request that only read the home is tried once more by itself; one that
already acted on a device never is.

**Extended OpenAI Conversation cannot connect.** Check the hostname and port
`8791` in the base URL, and that the app is started.

**Answers are slow.** Use `haiku`, keep effort `low`, keep the instructions short
and leave **Prefer handling commands locally** on.

**The satellite answers "…" after a question.** When an answer ends with a
question, the satellite listens again and may catch a noise ("À.", "Euh").
Domaestro does not send such a noise (one or two letters, or a single filler
word) to Claude: it answers "…", at no cost, and keeps it out of the history.
"OK", "no", "yes" and numbers still go through.

**"Who made you?"** Domaestro always answers that it is an app made by Pintjes
(github.com/Pintjes/ha-addons), powered by Claude from Anthropic, and gives the
model and effort set in the configuration. Instructions, behaviour and memories
do not change that answer.


## Contributing

Bug reports and ideas are welcome: [open an issue](https://github.com/Pintjes/ha-addons/issues/new/choose).
Please include the app version and the relevant lines of the log.

## License

See the [License section of the README](https://github.com/Pintjes/ha-addons/blob/main/voice_agent_bridge/README.md#license).
