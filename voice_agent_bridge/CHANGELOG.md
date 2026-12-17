# Changelog

All notable changes to this app are documented here.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and this project adheres to [Semantic Versioning](https://semver.org/).

## [1.10.0] - 2026-12-17

### Added

- Advanced mode: heavy requests go to a stronger model with its own limits, after a "yes" or with "in advanced mode, …".
- Five options for the advanced mode: model, effort, steps, budget and timeout.

### Changed

- A request stopped by a limit ends with an offer of the advanced mode.
- Disabled entities are searched before an answer says that something does not exist.

## [1.9.3] - 2026-12-13

### Fixed

- A blocked device is refused at once: no confirmation is asked first.

## [1.9.2] - 2026-12-13

### Added

- Security tab: a whole device can be selected; its entities are blocked together and shown as one line.

## [1.9.1] - 2026-12-13

### Changed

- Memory window: the general instructions are shown as one field per category; the file stays one text.

### Fixed

- Security tab: the list of entities is read in a home with thousands of entities (it stayed empty).

## [1.9.0] - 2026-12-12

### Changed

- Memory window: tabs with a count, a list of the sections next to the general
  instructions, Save and Cancel at the bottom, a cross to close.
- Panel texts in a neutral style.

### Fixed

- The local relay reads a request before it refuses an unknown address.

## [1.8.6] - 2026-12-12

### Changed

- Descriptions name the Anthropic API key only; the Claude plan token stays
  an option, described in the documentation.

## [1.8.5] - 2026-12-11

### Changed

- Option descriptions in one sentence.

## [1.8.4] - 2026-12-11

### Changed

- Shorter documentation.
- Option descriptions in one sentence.

## [1.8.3] - 2026-12-10

### Added

- Security tab in the Memory window: devices Domaestro never acts on. Add one
  from an entity picker (search by name, area, device or type); forget one
  with its button. Any command or planned action that names a blocked device
  is refused by the app, even after a yes. Changed in the panel only.

### Changed

- ha-mcp 9.5.0 (was 9.2.0), on Python 3.14.

## [1.8.2] - 2026-12-10

### Changed

- Memory window: the "i" buttons are gone. Each tab shows its name, the
  active one in colour, with one short grey line under the tabs.

## [1.8.1] - 2026-12-10

### Security

- The explicit yes is now checked by the app itself, not only asked of Claude.
  Each request gets its own address to the Home Assistant tools and to the
  planned actions. Unlocking, opening or disarming (locks, covers, valves,
  alarms), switches and buttons whose name names a door, gate or garage,
  and every tool that changes the configuration of Home Assistant (automations,
  scripts, scenes, devices, entities, backups, apps, updates, restarts...) are
  refused unless the request is a clear "yes" to a question Domaestro asked just
  before. Claude then asks the question and acts on the next request. Reading,
  everyday actions, running a scene or a script, to-do lists and adding calendar
  events need nothing.
- Planned actions: the same check; the word of Claude alone no longer plans an
  unlocking or an opening. A scene can now be planned without the yes.
- If the local relay that carries this check cannot start, Claude only gets the
  tools that read.
- Supervisor role lowered from `manager` to `default`.
- Behaviour rules: the filter also refuses rules about openings (windows,
  shutters, covers, valves, cameras, sirens...) and any rule that would lift the
  confirmation ("never ask me", "without asking", "you are allowed to...").

### Fixed

- Planned actions: a delay of "nan" or "inf" was accepted, saved, then broke the
  list of planned actions. It is refused now, and such a line in an older file is
  skipped when the app starts.

## [1.8.0] - 2026-12-07

### Added

- Actions for later. "Turn the heating down in an hour", "close the shutters at
  22:00", "switch it off in 10 minutes": Domaestro plans the action, says what
  will happen and when, and runs it at that time. Claude has no way to wait, so
  the gateway keeps the list (in the data folder of the app, so it survives a
  restart) and makes the Home Assistant call itself, through the same single
  place as every other write. Say "what is planned?" to hear the list and
  "cancel" (one, or all) to remove actions. Each action done, failed or too late
  is written in the log and as a logbook entry.
- Limits: 20 actions planned at the same time, from 5 seconds to 24 hours ahead.
  An action that fell due while the app was stopped is still done at the start
  if it is less than 10 minutes late; after that it is dropped, and the log and
  the logbook say so. An action is never run twice and never retried.
- Safety: unlocking, opening (doors, covers, valves), disarming and scenes are
  planned only after the explicit yes of the user, as for an immediate action.
  Services that run scripts, automations or commands, restart or reconfigure
  Home Assistant, toggles, and "all entities" targets are refused. Nothing can be
  planned in read-only mode, and actions already planned do not run while it
  is on.

### Changed

- Instructions: when a part of the request cannot be done as asked (for
  example a delay that cannot be planned, or a return to the previous value),
  Domaestro no longer does that part at another time or corrects it on its own.
  It says what it cannot do and asks what to do, and it does not do a part that
  only makes sense with it (a temporary change it could not undo).
## [1.7.8] - 2026-12-07

### Fixed

- Only the answer is said. The words Claude writes just before reading a
  sensor or acting ("I'll read the sensor…", sometimes in another language)
  were sent with the answer; they are now held back until the call to the
  model ends, and dropped when a tool call follows. The history and the
  logbook keep the answer only. The answer itself is now sent at the end of
  the last call to the model, not word by word.

### Changed

- Instructions: when a word of the request matches no room, device or action
  Domaestro knows (a likely misrecognition), and acting without it could touch
  the wrong device or do the wrong thing, it no longer guesses or acts, even
  for a simple command: it asks one short question that proposes the closest
  match.

## [1.7.7] - 2026-12-06

### Changed

- Instructions: a state just read is current. Its last_changed and
  last_updated times tell when the value last changed, not when it was read,
  so an unchanged value is no longer called stale; only an unavailable or
  unknown state is. A value from memory or from an earlier exchange is still
  never given as the current one.
- Instructions: a simple command on one named device (turn on, turn off, set
  a level) is done at once, without reading the state first (about one call
  to the model less), never with toggle, within the safety rules. Other
  actions still read the state first, and a request that may cover several
  devices still reads them all. Domaestro no longer says "it is already on"
  for such a simple command.

## [1.7.6] - 2026-12-06

### Changed

- Faster answers: the answer is sent as soon as Claude Code gives its result;
  the process ends in the background. A request that continues the same
  conversation waits for that end first.
- Instructions: the three tools loaded at once "need no ToolSearch", and any
  other tool is still loaded with ToolSearch (the 1.7.5 wording could be read
  as "do not search"). New general rules: when a search finds nothing useful,
  search once more by domain before answering; never give a remembered value
  as the current one.

### Added

- Log, "Timing" line: for each call to the model, the wait before its first
  word and its writing time; for each tool, its arguments in short (secrets
  masked).

## [1.7.5] - 2026-12-06

### Changed

- Faster answers that use Home Assistant: ha_search, ha_get_state and
  ha_call_service are loaded at once, so Claude no longer searches for them
  first (one call to the model less). A local relay between Claude Code and
  ha-mcp marks these three tools; every other tool is still loaded on demand.
- The instructions say that the fields of ha_call_service go in `data`: a call
  with `service_data` was refused and cost one more call to the model.

### Added

- Log: for each request, whether the answer is streamed or sent in one block,
  then a "Timing" line: total time, start of Claude Code, duration of each call
  to the model, of each tool (with its name) and time of the first words.

## [1.7.4] - 2026-12-06

### Changed

- License: article 3 shortened.

## [1.7.3] - 2026-12-06

### Added

- Panel: a discreet "by Pintjes" next to the title, linking to the repository
  (new tab).
- Panel: the version of the app next to the title ("Domaestro · v1.7.3 · by
  Pintjes"), read from the app at start (build argument, else the Supervisor);
  nothing is shown when it cannot be read. The start line of the log gives it
  too.

## [1.7.2] - 2026-12-06

### Changed

- Panel: the **Instructions** button is gone. The **🧠 Memory** window now has
  three tabs, in order of weight: **General instructions** (the house notes),
  **Behaviour** (formerly Preferences) and **Memories** (formerly Facts). The
  General instructions tab works even with the Memory option off.
- Each tab has an **ⓘ** with a short note on what it holds, shown on click or
  tap.
- After saving a house preference, Claude confirms it as its behaviour ("Noted
  for my behaviour: …"), the word used by the panel.
- The assistant selector of the panel is hidden when Home Assistant has only one
  assistant; it shows as soon as there are two or more.
- Asked who made it or what it is, Domaestro answers the same way whoever asks:
  an app made by Pintjes (github.com/Pintjes/ha-addons), powered by Claude from
  Anthropic, with the model and effort set in the configuration. No setting,
  behaviour or memory changes that answer.
- A request that may cover several devices: Claude reads all their states first,
  says "already done" when none would change, acts when only one would, asks
  only about those that would, and no longer offers an action that changes
  nothing or ends with a general offer.

### Fixed

- A noise caught by a satellite that listens again after a question ("À.",
  "Euh") no longer reaches Claude: Domaestro answers "…", costs nothing, does
  not ask again and keeps it out of the history. Short answers such as "OK",
  "no" or a number still go through.

## [1.7.1] - 2026-12-06

### Fixed

- Closing or locking no longer asks for a confirmation: only unlocking, opening
  or disarming does, as before.
- Asked how to change a safety rule, Claude now says plainly that it is fixed in
  the app and that no setting, instruction or preference can lift it.

## [1.7.0] - 2026-12-06

### Added

- **House preferences**: how Domaestro behaves, for the whole house ("from now
  on, don't comment after an action"). Claude saves one when you ask for it, or
  when you answer yes to "Do you want me to remember it?" after you corrected how
  it behaves. One preference per subject: a new one replaces the older one.
  - Never about safety: a preference that speaks of locks, doors, gates, the
    garage, the alarm, vehicles, the read-only mode or the budget is refused,
    and the explicit "yes" before unlocking, opening or disarming always stays.
  - Your house instructions win: when a preference contradicts them, Claude
    follows the instructions and says so in one sentence.
  - Sent with every request after the house instructions, then a fixed safety
    sentence, then the saved facts. At most 30 preferences of 300 characters.
  - New **Preferences** tab in the 🧠 Memory window: add, edit, forget. Facts
    can now be edited there too.
  - Follows the existing **Memory** option; no new option. Domaestro speaks
    first cannot save one.

### Changed

- Memory: **Forget everything** in the Facts tab deletes the facts only, not the
  preferences. Facts saved before 1.7.0 stay facts.

## [1.6.0] - 2026-12-06

### Added

- **Position of the person speaking** option (in French « Position de la
  personne qui parle »), off by default. Claude knows in which room the person
  speaking is, so "turn on the light" acts in that room without a question, and
  Claude says the room and the value of what it did. It needs one line in the
  agent prompt, `Domaestro device: {{ current_device_id }}`, which the app always
  removes before anything is sent to Claude.
  - A voice satellite: its room, sure.
  - A phone with the Home Assistant app, at home: the room of the Wi-Fi access
    point it is connected to (UniFi Network), probable. The access point is
    found in the device list of Home Assistant, even when its device is
    disabled. The router tracker of the phone must be listed in the person.
  - Anything else: unknown, and Claude asks for the room when it needs one.
  - Only the room, its level and the kind of source go to Anthropic: never an
    id, a MAC address or a name. Nothing is stored; the app log says the kind of
    source and the level, never the room.
  - Locks, garage doors, gates and alarms still need your explicit "yes".

## [1.5.5] - 2026-12-06

### Changed

- **No comment after an action.** Claude says what it did in one short
  sentence, without an explanation, a forecast or advice you did not ask for
  (for example "it will take a while for the heating to stop").

## [1.5.4] - 2026-12-06

### Changed

- **Claude finds out by itself instead of asking.** Three general rules, so
  that you do not have to write an instruction for each case:
  - it reads the current state before acting, and says so when it is already
    as asked, without changing anything;
  - it looks in Home Assistant before asking (the entities of the room, their
    attributes, the automations that use them), and asks only when Home
    Assistant cannot answer;
  - the instructions and saved facts describe the general case: when a rule
    does not fit a room, Claude uses what exists in that room, acts and says it.
    Safety rules (locks, doors, garage, alarm, vehicle) stay strict.

## [1.5.3] - 2026-12-06

### Fixed

- **The satellite keeps listening after a question.** Extended OpenAI
  Conversation keeps the microphone open only when the answer ends with a
  question mark. Claude could ask a question and then add a sentence, and the
  satellite stopped listening. Claude is now told to ask one question and to
  end its answer with it.
- **Shorter answers.** Claude now answers in two sentences at most, the
  essentials first, also in the panel. For a report or a list it gives the
  overall picture and asks whether you want the details.
- Documentation: Extended OpenAI Conversation 2.0.3 (not 3.x). It asks for the
  whole answer at once, so the satellite starts speaking when Claude has
  finished, not before: the README and the documentation no longer say
  otherwise.

## [1.5.2] - 2026-12-06

### Fixed

- French: the description of the **Claude token** option now uses « tu »,
  like the rest of the app.

## [1.5.1] - 2026-12-06

### Changed

- **New icon and logo**: you talk to your home, and your home answers. The
  same icon is shown in the panel.
- **New description**: talk with your home your way, powered by Claude, by
  voice on your Assist satellites or by typing or speaking in the panel or in
  Assist. No change to how the app works.

## [1.5.0] - 2026-12-05

### Added

- **Read configuration files** option (in French « Lire les fichiers de
  configuration »), off by default. When on, Claude can read your Home Assistant
  YAML files to diagnose a problem, with two tools of the app itself: one lists
  the files, one reads a file, 400 lines at a time. Read only: nothing is ever
  written.
  - A closed list: `configuration.yaml`, automations, scripts, scenes,
    customize, groups, `ui-lovelace.yaml`, the YAML files under `packages/`,
    `blueprints/` and `esphome/`, and the files `configuration.yaml` includes.
  - Never read: `secrets.yaml`, `ip_bans.yaml`, `known_devices.yaml`, hidden
    folders such as `.storage`, files outside the configuration folder, files
    over 1 MB. Never when Domaestro speaks first.
  - Values that look secret are masked (passwords, keys, tokens, ESPHome Wi-Fi,
    API and OTA secrets, long random-looking values), and so are secrets in URLs
    (webhook ids, tokens in the path or the query, `user:password@`); `!secret`
    references stay. The masking is not a guarantee, comments in particular:
    keep secrets in `secrets.yaml`.
  - What Claude reads is sent to Anthropic. The app log names each file read,
    never its content.

## [1.4.2] - 2026-12-05

### Fixed

- **Times are said in local time.** Home Assistant tools often give times in UTC
  (for example the next sunset, `15:42:04+00:00`), and Claude could say them as
  if they were local (15:42 instead of 16:42 in Brussels). Each request now
  gives the UTC offset of the home (`UTC+01:00`) and Claude is told to convert
  UTC times before saying them.
- **Domaestro speaks first: the limit per hour survives a restart.** Changing an
  option restarts the app, which reset the count: the app now takes back the
  speeches of the last hour from its history at start. **Clear** in the panel
  deletes that history and sets the count back to zero.

## [1.4.1] - 2026-12-04

### Security

- **Domaestro speaks first: a second lock.** When Claude speaks first, it now
  reaches the Home Assistant tools through ha-mcp's read-only address, where
  ha-mcp itself refuses any change. The closed list of reading tools stays: two
  locks, kept by two different programs. Normal requests are unchanged.

### Changed

- **"HAL" and "Speak first" are now "Domaestro speaks first"** (in French
  « Domaestro parle en premier »): option names, panel, documentation and the
  messages of the app.
- The marker is now `[Domaestro]`. **`[HAL]` still works**, so existing
  automations need no change. The logbook shows `[Domaestro]`.
- `binary_sensor.voice_agent_bridge_hal` keeps its id; only its displayed name
  changes, to "Domaestro speaks first".

## [1.4.0] - 2026-12-04

### Changed

- **The app is now called Domaestro** (formerly Voice Agent Bridge): name in the
  app list, panel, logo and documentation. Its ID (`voice_agent_bridge`) does not
  change: settings, instructions, memory and history are kept, nothing to do.
- The **House notes** button of the panel is now **✏️ Instructions** (in French
  « Consignes »), next to **Memory**: the instructions are what Claude follows,
  the memory is what it was asked to remember. The option is now
  **Instructions file**, and Claude receives them as "House instructions".
  Same file, same place: nothing to move. The current conversation starts
  again once after the update.

### Added

- **Speak first** option (in French « HAL parle en premier »), off by default.
  When on, an automation can make Claude speak on a satellite: it calls
  `conversation.process` on the app's agent with a text that starts with
  `[HAL]`, Claude turns the event into one or two spoken sentences and the app
  says them on the satellite (it listens for the answer after a question). While
  it speaks first, Claude only gets the tools that read: it cannot change
  anything, and your answer starts a normal request. When off, these requests
  are ignored: no call to Claude, nothing said. Quiet hours (22:00-07:00) and at
  most one speech per hour by default, both options.
  `binary_sensor.voice_agent_bridge_hal` shows whether the option is on.

## [1.3.0] - 2026-12-03

### Added

- **Memory**: say "remember that…" and Claude saves the fact for later
  conversations; say "forget…" and it deletes it. Claude saves only what you
  explicitly ask, refuses codes, passwords and long numbers, and treats saved
  facts as information, never as orders.
- Claude can search earlier conversations (all channels) to answer questions such
  as "what did we talk about yesterday?".
- **🧠 Memory** button in the panel: list, add and forget saved facts, or forget
  everything after a confirmation. **Clear** (the conversations) does not touch
  the memory.
- **Memory** option (on by default). When off, the memory is not used and nothing
  is deleted.

## [1.2.1] - 2026-12-01

### Changed

- The Anthropic API key is now the recommended way to connect, and is used first
  when a Claude token is set too. The Claude plan token stays available as an
  option, with a note about Anthropic's terms for third-party apps (see the
  Documentation tab). The start of the log says which one the app uses.
- The API key option comes before the Claude token in the configuration.

### Fixed

- README and DOCS no longer mention an "Agent SDK credit": with a Claude plan
  token, requests count against the plan's usage limits.

## [1.2.0] - 2026-11-29

### Added

- **Clear** button in the panel. After a confirmation it deletes every
  conversation shown (all channels) and starts a new conversation everywhere: no
  Claude session is continued and the recent exchanges are no longer given to
  Claude. Every open panel is emptied. The Home Assistant logbook, the app log
  and the house notes are kept.

## [1.1.7] - 2026-11-28

### Changed

- Shorter, factual texts: README (license badge and License section in English,
  the same format as the other apps), DOCS (full menu path to add the
  repository, Conversation history in the contents, Log level in the options
  table, License section replaced by a link to the README) and app description.
- The Log level option has a description.

### Fixed

- The path of the house notes folder: it is named after the app ID
  (`abcd1234_voice_agent_bridge`), not the hostname. The panel shows
  `/addon_configs/<app ID>/CLAUDE.md`.

## [1.1.6] - 2026-11-27

### Changed

- Home Assistant now calls add-ons "apps" (**Settings → Apps**): the documentation,
  the option descriptions, the spoken error messages and the log say "app"
  (also in French: « l'app »). No change to how the app works.

## [1.1.5] - 2026-11-26

### Fixed

- **Load tools on demand** now works. The add-on gave Claude Code a list of built-in
  tools without the tool search tool, so Claude Code turned tool search off and sent
  every Home Assistant tool in full with each request: more than 100,000 tokens, which
  also puts Claude Haiku 5.5 on its higher price for long prompts. Now only the tool
  names are sent and Claude loads the few tools it needs: a request is much smaller
  and cheaper. If you raised **Budget per request** because requests stopped
  with "I did not finish", you can lower it again.
- The log shows the cost of each request. In a continued conversation Claude Code
  reports the total of the whole conversation; it is now shown apart, for example
  `$0.0012 (conversation $0.0150)`.
- When a request stops (budget, steps, timeout) while a tool call is still waiting for
  its result, the `Claude error` line says so (`no result for: …`) and gives the cost.

## [1.1.4] - 2026-11-26

### Fixed

- When Claude fails, the log now says why: the kind of error, the error messages
  and the end of the Claude Code error output, the number of turns, the time and
  the tools called. Before, it only said "exit code 1". Secrets (token, key,
  private server path) are removed from these lines.
- A tool call refused or failed (for example wrong arguments) is logged as a
  warning, with the tool name and a short message.
- When a request goes over the turns or budget set for one request, the speaker
  says "I did not finish" instead of the general error message.
- A failed request is tried once more, by itself, only when nothing was said yet
  and only tools that read were called (search, states, history…): a device is
  never commanded twice. It is not tried again after a timeout, a sign-in error or
  a usage limit.

## [1.1.3] - 2026-11-22

### Changed

- License changed: proprietary from this version; earlier versions stay under
  GPL-3.0-or-later. The license agreement (French, with an English translation)
  is in the `LICENSE` file. No change to the code.

## [1.1.2] - 2026-11-15

### Changed

- The panel, logo and icon use the same blue as the other add-ons of the
  repository (#1f6feb). Your messages no longer take the color of the Home
  Assistant theme.
- Marked as beta (README and description).

## [1.1.1] - 2026-11-15

### Fixed

- A follow-up question now takes the edited house notes into account. A
  conversation started before the notes (or the options) changed is no longer
  resumed: Claude Code keeps the system prompt of the first request when it
  resumes a session, so the new notes were ignored until the next conversation.

## [1.1.0] - 2026-11-14

### Added

- Recent exchanges: Claude receives the last exchanges of every channel (panel,
  satellites, Assist, local Home Assistant answers) with each request, so it
  knows what was said before, even when Home Assistant answered. Options
  *Recent exchanges* (20) and *Recent exchanges (hours)* (24).

## [1.0.3] - 2026-11-14

### Changed

- Token option: link to the documentation explaining how to get it.

## [1.0.2] - 2026-11-14

### Changed

- New logo and accent color.

## [1.0.0] - 2026-11-14

### Added

- OpenAI-compatible endpoint that answers Assist requests with the official
  Claude Code CLI, connected to Home Assistant through a local ha-mcp server.
- Claude plan token (`claude setup-token`) or Anthropic API key.
- Streamed answers, tools loaded on demand, local intents first.
- Conversation panel in the sidebar: every conversation, text and voice input,
  house notes editor, log with time, cost and tokens.
- Safety: no shell or file tools, read-only option, budget per request, no
  unlocking, opening or disarming without an explicit confirmation.
- English and French.
