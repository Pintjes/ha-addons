# Mesh Guardian

Mesh Guardian watches a Thread / Matter network, brings lost Matter nodes back
(with the *Automatic recovery* switch, off by default) and reports the weak
radio links with the action to take.

## Contents

- [How it works](#how-it-works)
- [Installation](#installation)
- [Configuration](#configuration)
- [Entities](#entities)
- [Notifications and events](#notifications-and-events)
- [Node table](#node-table)
- [Radio advice and network quality](#radio-advice-and-network-quality)
- [Names and parents](#names-and-parents)
- [Supervisor access](#supervisor-access)
- [FAQ and troubleshooting](#faq-and-troubleshooting)
- [Known limitations](#known-limitations)

## How it works

```text
            mDNS (_meshcop, _matter, _googlecast, _airplay)
 Border routers ─────────────────────────────────────┐
 Matter nodes   ─────────────────────────────────────┤
                                                     ▼
 Home Assistant ── node availability ──▶  Mesh Guardian ── MQTT ──▶ Home Assistant entities
 Matter Server  ◀── ping_node / get_nodes ──┘        │
                                                     └──▶ app log, /share/mesh_guardian/events.jsonl
```

1. **Listening.** The mDNS announcements of the Thread border routers (any
   vendor), of the Matter nodes of the Home Assistant fabric and of smart
   speakers are followed, and every known service is probed every minute.
2. **Recovery.** A node unavailable for 2 minutes is pinged through the Matter
   Server, then every 5 minutes, at most 6 times. The ping makes the Matter
   Server resolve the node again on its current address. When many nodes drop
   at once (Home Assistant or Matter Server restart), pinging pauses for
   5 minutes.
3. **Radio survey.** Every 30 minutes, the Thread diagnostics of the nodes are
   read: neighbor tables, parents, roles and counters.
4. **Statistics.** Outages are counted per node over 7 days. On first start,
   the last 7 days are rebuilt from the Home Assistant history.
5. **Restarts.** A restart of the Matter Server or of Home Assistant is read in
   the Supervisor log, with its cause. The nodes it took down share one card.

Only the Thread network used by your Matter nodes is followed by default.

## Installation

> **Requirements:** Home Assistant OS or Supervised, the Matter integration with
> the Matter Server app, an MQTT broker (the **Mosquitto broker** app) and the
> **MQTT** integration. Without MQTT no entity is created.

1. Add the repository `https://github.com/Pintjes/ha-addons` to Home Assistant
   (**Settings → Apps → Install app → ⋮ → Repositories**).
2. Install **Mesh Guardian** and start it.
3. Pick your **language** in the *Configuration* tab and restart the app.
4. Enable **Start on boot** and **Watchdog**.

After about 2½ minutes the log shows `Monitoring ready`, and a **Mesh
Guardian** device with its entities appears in the MQTT integration.

## Configuration

| Option | Default | Description |
|---|---|---|
| `language` | `en` | Language of the log, events and entity names: `en` or `fr`. |
| `ping_after` | `120` | Seconds a node must be unavailable before the first ping. |
| `ping_retry` | `300` | Seconds between two pings of the same node. |
| `ping_max_attempts` | `6` | Pings before reporting that the node needs attention. |
| `ping_all_interval` | `60` | Minutes between two sweeps of the mains-powered nodes (`0` = never). |
| `radio_interval` | `30` | Minutes between two radio surveys. |
| `rebuild_history` | `true` | On first start, rebuild 7 days of outage statistics from the Home Assistant history. |
| `all_thread_networks` | `false` | Also follow Thread networks not used by your Matter nodes. |
| `log_events_to_file` | `true` | Also write events to `/share/mesh_guardian/events.jsonl` (rotated at 5 MB). |
| `advice` | `true` | Advice for the available nodes: cards, *Advice* column, log and events. |
| `thread_diag_recovery` | `true` | With the Thread Anchor app: an unavailable mains node that a neighbor still hears is reached through the mesh and announced on its current address. |
| `passive_contact` | `false` | Count every IPv6 packet of a node seen on the host as a contact. Only the source address is read. Uses the `NET_RAW` privilege. |
| `matter_fabric` | *(empty)* | Advanced: compressed fabric id of Home Assistant. Detected automatically when empty. |
| `matter_server_url` | *(empty)* | Advanced: WebSocket address of a Matter Server that does not run as the Matter Server app, for example `ws://192.168.1.10:5580/ws`. |

Automatic recovery is switched with `switch.mesh_guardian_auto_recovery`, off
at first start.

## Entities

All entities belong to the **Mesh Guardian** device (MQTT integration).

| Entity | State |
|---|---|
| `sensor.mesh_guardian_border_routers_online` | Border routers online; role of each in `border_routers`. |
| `sensor.mesh_guardian_br_<id>` | One per border router: `leader`, `router`, `child`, `detached` or `offline`; detaches over 24 hours, partition, OMR prefix, addresses. |
| `sensor.mesh_guardian_thread_leader` | Name of the Thread leader. |
| `sensor.mesh_guardian_thread_partitions` | Number of partitions (1 = normal). |
| `binary_sensor.mesh_guardian_thread_network_partitioned` | Problem with more than one partition or leader. |
| `sensor.mesh_guardian_omr_prefix` | OMR prefix; several at once is an anomaly. |
| `binary_sensor.mesh_guardian_thread_storm` | Problem during a Thread storm; start, duration, nodes, border routers, prefixes. |
| `sensor.mesh_guardian_last_event` | Text of the last event. |
| `sensor.mesh_guardian_matter_nodes_unavailable` | Nodes unavailable in Home Assistant. |
| `sensor.mesh_guardian_matter_nodes_available` | Nodes available in Home Assistant. |
| `sensor.mesh_guardian_recovered_by_ping` | Nodes back less than 3 minutes after a ping or a recovery attempt; counters since start and over 24 hours. |
| `switch.mesh_guardian_auto_recovery` | Automatic recovery on / off. |
| `button.mesh_guardian_ping_all_nodes` | Pings every node now, battery and unavailable nodes included. |
| `sensor.mesh_guardian_network_quality` | Network quality in % over the last hour; parts and 24-hour score in the attributes. |
| `button.mesh_guardian_reset_statistics` | Resets every statistic; names, settings and the switch are kept. |
| `sensor.mesh_guardian_weak_radio_links` | Weak links among the links in use (link quality 1 or 0). |
| `sensor.mesh_guardian_thread_parents` | Number of children; parent and signal of each. |
| `button.mesh_guardian_find_better_parents` | Asks the end devices with a poor link to attach again. |
| `sensor.mesh_guardian_parent_search` | Date and result of the last parent search. |
| `sensor.mesh_guardian_nodes_to_rename` | Nodes whose Matter name differs from Home Assistant. |
| `button.mesh_guardian_rename_nodes` | Writes the Home Assistant name into these nodes. |

Per-node details are in the node table.

## Notifications and events

Two automation blueprints are in the repository (**Settings → Automations →
Blueprints → Import blueprint**, with the raw URL):

- `blueprints/mesh_guardian_node_unavailable.yaml` — nodes unavailable for
  longer than a delay, with their names;
- `blueprints/mesh_guardian_network_alert.yaml` — border router offline,
  network partitioned, or quality below a threshold.

Every event is written to the app log, published on the MQTT topic
`mesh_guardian/event` (JSON) and, optionally, appended to
`/share/mesh_guardian/events.jsonl`.

| Events | Subject |
|---|---|
| `startup`, `addon_stop`, `statistics`, `stats_reset`, `auto_recovery` | The app itself. |
| `br_appeared`, `br_back`, `br_offline`, `br_change`, `br_renamed`, `br_removed`, `br_merged`, `br_split`, `br_detach` | Border routers. |
| `leader_change`, `partition_change`, `omr_change`, `node_prefix_change`, `node_stale_prefix` | Network-wide changes, the usual cause of lost nodes. |
| `omr_takeover`, `omr_takeover_end`, `omr_anchor_set`, `omr_fixed_lost`, `omr_fixed_back` | OMR prefix fixed by Thread Anchor. |
| `usb_link_lost`, `usb_link_back`, `recovery_paused`, `recovery_resumed`, `recovery_catchup` | Radio over USB/IP Link, and the pause of the recovery while it is cut off. |
| `matter_offline`, `matter_back`, `matter_appeared`, `mdns_burst`, `speaker_appeared`, `speaker_back`, `speaker_offline` | mDNS presence of nodes and smart speakers. |
| `node_unavailable`, `node_recovered_by_ping`, `node_back_on_its_own`, `ping`, `ping_gave_up`, `ping_rearmed`, `ping_error` | Automatic recovery of one node. |
| `global_outage`, `global_return`, `server_restart`, `routing_problem`, `routing_ok` | Many nodes at once: restart of Home Assistant or of the Matter Server, no route to the Thread network. |
| `storm_start`, `storm_end` | Thread storm. |
| `sweep`, `ping_all`, `ping_all_done` | Periodic ping of the mains nodes, ping of every node. |
| `radio_survey`, `radio_advice`, `parent_change` | Radio quality and advice. |
| `names`, `name_synced` | Names Home Assistant → Matter. |
| `reattach`, `reattach_node`, `reattach_result`, `reattach_done` | Parent search. |
| `recover_node`, `recover_alive`, `recover_radio`, `recover_proxy`, `recover_result`, `auto_diag`, `proxy_released`, `proxy_expired` | Recovery attempt and Thread diagnostic of an unavailable node. |
| `node_reset`, `node_removed` | Node reset from a distance, node removed from Home Assistant. |

Example: a notification when a node needs attention.

```yaml
triggers:
  - trigger: mqtt
    topic: mesh_guardian/event
    value_template: "{{ value_json.type }}"
    payload: ping_gave_up
actions:
  - action: notify.notify
    data:
      message: "{{ trigger.payload_json.msg }}"
```

## Node table

Open **Mesh Guardian** in the Home Assistant sidebar (**Show in sidebar** on
the *Info* tab of the app). The page follows the theme of Home Assistant,
adapts to phones and refreshes itself every minute.

- **Summary** — a card with the verdict (*All good*, *1 node unavailable*,
  *2 actions advised*) and five tiles: *Nodes*, *Border routers*,
  *Partitions*, *Automatic recovery* and *Quality*.
- **Good to know** — one card per point: new nodes, network notes, unavailable
  and silent nodes, advice. *Seen* hides a card in this browser until it
  changes.
- **Border routers** — one card each, with role and last contact. Its panel
  gives the Thread network, the OMR prefix (with **Fix this prefix** when one
  is proposed), the stability over 24 hours and 7 days, its nodes and its
  identity. **Delete** removes a border router that was taken away.
- **Nodes** — problems first. Filters (all, to handle, Thread, Wi-Fi,
  Ethernet, on battery) and a search box. Columns: *Node*, *Status · Role*,
  *Attachment · signal*, *Border router*, *Response*, *Power*, *Last contact*,
  *Advice*, *Actions*. More columns with the button next to the filters; sort,
  filter, columns and their order are kept by the browser.
- **Node panel** — click a node: advice, Thread network, signal and response
  over 7 days, stability, parent changes, pairing, identity, and the counts
  read in the Matter Server log over 24 hours (subscriptions lost, sessions
  closed, address unreachable, pings without answer).
- **Report** — an anonymized Markdown report (no names, areas, addresses or
  prefixes) to copy or download and paste in an issue.

The signal is the weakest direction of the link in use, as RSSI in dBm and
Thread link quality: 3 good, 2 fair, 1 weak, 0 very weak. A value more than
2 hours old is shown in grey and gives no advice. A node silent for much
longer than its usual pace is shown **silent** (with `passive_contact`).

Matter nodes on Wi-Fi or Ethernet are listed too, with their link and Wi-Fi
signal; radio advice and the radio part of the quality score only concern
Thread.

### Actions on one node

- **Ping** — through the Matter Server; the answer counts as a contact.
- **Find a new link** — an end device attaches again and picks the best parent
  it hears now; the new parent can be weaker. On a router, the button restarts
  its Thread interface, after a warning.
- **Recovery attempt** — on an unavailable Thread node: a ping, then the same
  command. The result comes within a few minutes: back, still unavailable, or
  out of reach. Needs the Matter Server app 9 or later.
- **Interview** — the Matter Server reads again everything the node describes;
  useful after a firmware update.
- **Reset** — the node leaves every fabric and goes back to its factory state.
- **Remove** — the node leaves Home Assistant. On most devices, leaving their
  last ecosystem is a factory reset.

### Pairing codes, pairing and reset

A node cannot be asked for the code it was paired with, and Home Assistant
does not keep it. The **Pairing** block of the node panel keeps it: a photo of
the QR code (read in the browser, not sent anywhere) or the code typed
(11 or 21 digits, or the `MT:…` text).

- A node paired in the last 24 hours whose code is not kept is shown first
  under **Good to know**.
- The codes are kept by the app (`/data/pairing_codes.json`): they survive the
  reset or the removal of the node, and are part of the backup of the app.
  They are not written to the log, the events or the report.
- Anyone who can open the Mesh Guardian page can read these codes: a pairing
  code gives full control of a device once it is reset.
- A device paired again finds its code by its serial number, hardware address
  or unique id. Otherwise the code waits under **Pairing codes**, at the top
  of the page.

**Pair** (top of the page) starts the pairing of a new or reset device. In the
Home Assistant app on a phone, the QR code reader opens first and the code is
kept for the new node, then the pairing of Home Assistant starts; the page
then asks the name and the area. In a browser, the "Add Matter device" screen
of Home Assistant opens.

**Reset** (node panel) removes the node from every fabric, Home Assistant
last. Most devices then restart, ready to be paired again.

- Only for an available node whose pairing code is kept. It cannot be undone.
- The node has to be paired again within Bluetooth range, with its code. In
  the other ecosystems the device stays listed as offline: delete it there.
- After the reset of a Thread router, wait 2 to 3 minutes before pairing it.
- A pairing that stops halfway leaves the device paired with the phone only.
  Remove it in the Matter devices of the phone, **only the entry of that
  device**, then pair it once more.

## Radio advice and network quality

In Thread, a device picks its parent when it joins the network; many firmwares
keep a weak parent as long as the link holds. Each advice rests on one proof
and names one action.

| Advice | When |
|---|---|
| *Find a new link* | An end device with a weak link, when no search was made since the link became weak. |
| *Move the node* | The search found nothing better, and routers are in its room. |
| *Add a router near <room>* | The same, without any router in its room; or a router with a weak first hop that hears no other router well. |
| *Update its firmware* | The node crashed at least twice in 24 hours. |
| *Check the power* | A mains node that restarted 3 times or more in 24 hours without a reason, or unavailable and heard by no neighbor. |
| *Change the batteries* | Low batteries; an unavailable battery node heard by no neighbor. |
| *Weak Wi-Fi signal* | A Wi-Fi node at -85 dBm or below. |
| *Launch the recovery attempt* | An unavailable node that a neighbor still hears, or that answers now and then. |
| *Stuck: cut the power for 10 s* | An unavailable node heard on the radio that does not answer through the mesh, proven by the Thread diagnostic of a recovery attempt; the last resort. |

A power cut is not counted as instability. A low-level advice is shown as
*Good to know*. Network notes (border router offline or detaching, OMR prefix
changes, USB/IP link of a radio) are shown among the cards.

**Network quality** — one score in % over the last hour, with the 24-hour
score, in the *Quality* tile and in `sensor.mesh_guardian_network_quality`.

| Part | Weight | 100 % when… | 0 % when… |
|---|---|---|---|
| Availability | 50 % | every node available in Home Assistant | 20 % of the nodes unavailable the whole time |
| Radio | 25 % | no weak link among the links in use | half of them weak |
| Outages | 10 % | no node became unavailable | 1 outage per 10 nodes per hour |
| Backbone | 10 % | every border router online and a leader known | no border router online |
| Partition | 5 % | a single partition | partitioned the whole time |

A network partitioned for 5 minutes or more is capped at 70 %. Global outages
(Home Assistant or Matter Server restart) are not measured.

**Thread storms** — a storm starts when, over 15 minutes, there are more than
3 partition splits, more than 3 OMR prefixes at the same time, or more than
15 nodes becoming unavailable. It ends after 15 quiet minutes. During a storm,
pings are three times further apart and the sweep is skipped.

## Names and parents

**Rename nodes** writes into each Matter node the name given to its device in
Home Assistant (NodeLabel, cut to 32 bytes). Every 5 minutes the names are
compared, without writing anything. Tools that read Matter directly then show
the same names as Home Assistant; other ecosystems keep their own names.

**Find better parents** reads the parent link of every available end device
and asks those with a weak link (link quality 1 or 0) to connect again to
their Thread network. The node attaches again and chooses a parent among the
routers it hears; it does not reboot and its configuration is unchanged.

- Thread chooses the parent: the new link is usually better, sometimes the
  same, and it can be weaker. Nodes with a good link are not touched.
- A router has no parent and is not touched.
- The result of a sleepy node is followed for 5 minutes.
- The search is skipped during a Thread storm or right after a global outage.
- A node that does not accept the command is reported as `unsupported` and
  left alone.

## Supervisor access

The app asks for the Supervisor role `manager`, needed to read the Supervisor
log; Home Assistant then shows a security rating of 4. It reads the restarts
of the Matter Server and of Home Assistant, the name, version and log level of
the Matter Server app, and the log of the Matter Server, counted per node
without keeping its text. It does not start, stop, update or configure another
app, nor read its options.

## FAQ and troubleshooting

**No entities appear.**
Check that the MQTT integration is set up with the Mosquitto broker, and look at
the app log for `Connected to MQTT`.

**"Matter Server unreachable".**
The Matter Server app must be running. If it runs elsewhere, set
`matter_server_url`.

**Many "unavailable" events after a Home Assistant restart.**
That is a global outage: pings are paused for 5 minutes and these outages are
not counted in the per-node statistics.

**Does pinging drain batteries?**
Recovery pings only target unavailable nodes; the periodic sweep does not ping
battery-powered nodes.

**Can I turn off a feature?**
Yes: the **Automatic recovery** switch, `ping_all_interval: 0` for the sweep,
`advice: false` for the advice. Names are only written, and nodes only asked
to attach again, on a button press or by the automatic recovery.

**A border router shows offline although it works.**
A border router is only reported offline when it stops answering mDNS **and**
no Matter node has heard it over the radio for 3 minutes.

**A border router has a technical name such as "Speaker #92ED".**
Friendly names come from the Google Cast or Apple AirPlay announcement at the
same IP address. Other vendors keep their mDNS name; the entity can be renamed
in Home Assistant.

**Why is the parent of a node "?".**
The node does not publish its RLOC16 and no Matter node lists it as its child:
its parent is then usually a border router, whose tables are not readable.

**"Thread nodes are announced but unreachable".**
Home Assistant has no route to the Thread network. The usual cause is a border
router on another network or VLAN than Home Assistant, or IPv6 routing (router
advertisements) blocked between them.

## Known limitations

- Border router role and partition come from their announcements; if a vendor
  does not publish them, the role shows `?` and only presence is followed.
- Matter over Wi-Fi nodes are recovered and counted, but have no Thread radio
  data.
- During the first 2½ minutes after start, the app stays quiet while it
  discovers the network.
