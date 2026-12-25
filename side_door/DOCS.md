# Side Door

Side Door is a Home Assistant app that opens web apps of your local network in
the Home Assistant sidebar, through the Home Assistant ingress. A name and an
address are enough for most apps.

## Contents

- [How it works](#how-it-works)
- [Installation](#installation)
- [Configuration](#configuration)
- [Several apps](#several-apps)
- [Compatibility](#compatibility)
- [Security](#security)
- [FAQ and troubleshooting](#faq-and-troubleshooting)

## How it works

```text
 Browser ── HTTPS ──▶ Home Assistant (login) ── ingress ──▶ Side Door (nginx)
                                                                │  HTTP or HTTPS, local network
                                                                ▼
                                                        your app (target_url)
```

The app is shown in a sidebar panel. The browser only talks to Home Assistant:

- an app served in plain HTTP works inside a Home Assistant opened in HTTPS;
- the app is reachable wherever Home Assistant is (Nabu Casa, your own
  tunnel), behind the Home Assistant login;
- Side Door publishes no port. WebSockets are relayed.

## Installation

1. Add the repository `https://github.com/Pintjes/ha-addons` in
   **Settings → Apps → Install app → ⋮ → Repositories**.
2. Install **Side Door**.
3. In the **Configuration** tab, set the address of the app, then start
   Side Door.
4. Turn on **Show in sidebar**.

Home Assistant must be able to reach the address: check the firewall of the
computer that runs the app, and the rules between your networks (VLANs).

## Configuration

| Option | Default | Description |
|---|---|---|
| `target_url` | empty | For a single app: the address Home Assistant uses to reach it, for example `http://192.168.1.10:8000`. A path is accepted (`http://192.168.1.10/app/`). |
| `apps` | empty | A list of apps, each with a `name`, a `url` and its own settings. When filled, `target_url` is ignored. |
| `rewrite_prefixes` | empty | Advanced: more texts after which a path is rewritten. |
| `auto_settings` | `apply` | Automatic detection of the start page: `apply`, `report` (only said in the Log tab) or `off` (no request). |
| `max_body_mb` | `100` | Largest upload, in MB. |
| `timeout` | `120` | Seconds to wait for an answer of the app. A WebSocket with no traffic for that long is closed. |

Home Assistant first shows `apps` alone. The other options appear with **Show
unused optional configuration options**.

The panel title and icon are fixed. An app set with `target_url` takes the
default settings.

## Several apps

```yaml
apps:
  - name: Accounting
    url: http://192.168.1.10:8000
  - name: Printer
    url: http://192.168.1.20
```

With two apps or more, the panel shows a row of tabs with these names. An app
is loaded the first time its tab is opened and keeps its page when you switch
tabs; the panel opens on the tab used last. With a single entry, the app fills
the panel. The sidebar keeps one entry, named Side Door. Moving from one app to
several (or back) changes the path of the apps: you log in to them once more.

### Folders and icons

The gear at the end of the row of tabs opens the settings. Folders, order and
display are for administrators only.

- **Folders:** add a folder, then choose the folder of each app. A folder takes
  one place in the row and opens a list of its apps. An app without a folder
  stays in the row. Deleting a folder puts its apps back in the row. The icon
  of a folder is chosen among those of Home Assistant.
- **Order of the tabs:** the handle in front of a folder or an app moves it in
  the row, into a folder or out of it.
- **App icons:** shows the icon of each app in front of its name. Off by
  default.
- **Icons only on small screens:** on a phone, the tabs are shown without
  their name. An app without an icon shows its first letter. Off by default.

**Save** applies the changes, without a restart. The other accounts see them
the next time they open the panel. An app that is renamed leaves its folder.

### Settings of an app

Only `name` and `url` are needed. The **Log** tab lists, for each app, every
setting as it applies and its origin: `(set)`, `(default)` or `(detected)`.

| Setting | Default | Description |
|---|---|---|
| `start` | empty | The page the tab opens on, when the interface is not at the root of the app: `web/index.html` for Plex. |
| `rewrite` | on | Rewrites the paths of the app. Turn off for an app that already handles the `X-Ingress-Path` header. |
| `inject_script` | on | Needed by an app that builds its addresses in JavaScript. Turn off for an app that behaves badly with it. |
| `hide_proxy` | off | For an app that asks for a login through Side Door but not on the local network. |
| `service_worker` | `auto` | `off` refuses the service workers of the app and removes one already installed. |
| `device` | `auto` | `desktop` or `mobile` asks the app for that version, when the other one does not work through Side Door. |
| `verify_tls` | `auto` | The certificate of an `https://` app (see [Security](#security)). |
| `headers` | empty | Headers sent with every request, written `Name: value` and separated by ` \| `. |
| `hidden` | off | The app is put aside for every browser: no tab, not loaded, its settings kept. |
| `users` | empty | The accounts, besides the administrators, that may open the app. |

In the form of Home Assistant, a switch that is left out shows **off**, even
for `rewrite` and `inject_script`, which are then **on**. Switching one on then
off writes `false`; to go back to the default, delete its line in YAML.

`headers` is for an app behind a gate that lets a token in, such as a service
token of Cloudflare Access. Everyone who may open that app then goes through
the gate without logging in there.

```yaml
  - name: Remote app
    url: https://app.example.com
    headers: "CF-Access-Client-Id: <id> | CF-Access-Client-Secret: <secret>"
```

To hide an app in one browser only, click its eye in the settings, then Save.
A hidden app has no tab and is not loaded, but still opens from a dashboard
link.

### Share an app with an account that is not an administrator

By default only the administrators open the apps. To share one, write in
`users` the **user names** of Home Assistant (the name used to log in, found in
**Settings → People → Users**), separated by commas.

```yaml
  - name: Printer
    url: http://192.168.1.20
    users: "alice, bob"
```

- The panel is visible to every account; an account nothing is shared with
  sees a page that says so, and only ever sees the names of its own apps.
- **What is given is the whole server behind the address**: everything that
  address serves, other applications on the same server and port included.
- The app keeps its own login. With `hide_proxy` or `headers`, the accounts
  you write get through as you do.
- Needs Supervisor 2026.10.4 or later. When the Supervisor does not say who is
  looking, everything is refused, to administrators too.
- A change takes effect when Side Door restarts. After an update from 2.9 or
  earlier, turn **Show in sidebar** off then on for the other accounts to see
  the panel.
- Read [Security](#security) before sharing.

### Automatic detection

At each start, Side Door looks at every app with at most 5 plain `GET`
requests (no cookie, no login, none of your `headers`, 5 seconds at most).

- **`start`** is applied when the root of the app redirects to a page of the
  app that is not a login page. A `start` you write is never replaced.
- **`hide_proxy`**, **`headers`** and **`verify_tls`** are never set
  automatically. The Log tab suggests them, with the line to add.
- With several apps, the information button at the end of the row of tabs
  opens the same report as the Log tab.
- `auto_settings: report` applies nothing; `off` sends no request. The first
  time the detection runs, `apply` only reports: restart Side Door to apply.

Not detected: a login page drawn entirely in JavaScript, and a redirection
made in JavaScript. Write `start` yourself in these cases.

### Open a given app from a dashboard

Open the settings with the gear, then click the link icon of the app. Two
paths are offered, each with a Copy button: the app with the row of tabs, or
the app alone (ending with `&only=1`). On a button card, choose the action
*Navigate* and paste the path.

```yaml
type: button
name: Printer
tap_action:
  action: navigate
  navigation_path: /app/<slug of Side Door>?app=Printer
```

The slug is in the address bar when the panel is open (for example
`4f047962_side_door`). The `/app/…` path works whether or not Side Door is
shown in the sidebar.

## Compatibility

Behind the ingress, an app is not at `/` but under a path such as
`/api/hassio_ingress/<token>/`. Side Door adapts the app to that path.

- **Paths (`rewrite`).** Redirections, cookies and the paths starting with `/`
  in HTML, CSS, JavaScript and JSON answers are rewritten, as are the full
  addresses of the app itself. The `Host`, `Origin` and `Referer` headers the
  app expects are sent. A path that always follows the same text and is not
  rewritten: add that text to `rewrite_prefixes` (for example `data-url="`).
- **Addresses built in JavaScript (`inject_script`).** A small script loaded
  before the app moves its requests (`fetch`, `XMLHttpRequest`, WebSocket),
  its navigation and the addresses it creates under the ingress path.
- **Browser storage.** Each app has its own part of `localStorage`,
  `sessionStorage`, Cache Storage and IndexedDB. An app that empties it does
  not log you out of Home Assistant. Renaming an app starts it empty.
- **Workers.** Service workers and plain workers of an app are kept under its
  own path. After an update or a change of configuration of Side Door, the
  service workers of an app are removed and its page is loaded again once.
  `service_worker: off` refuses them.
- **Frames and Content-Security-Policy.** `X-Frame-Options` and the
  `frame-ancestors` rule are removed, since the app is shown inside the panel.
  The rest of the policy of the app is kept.
- **Login on another site.** The site opens in the whole window, then the
  browser comes back to the app. This needs two apps or more.
- **Local network only (`hide_proxy`).** Some apps (Plex) ask for a login as
  soon as a request was relayed. With `hide_proxy`, the app sees a request
  coming from Home Assistant itself, whose address must be allowed without
  login in the app. Everyone who may open that app then enters it without a
  login.

Limits:

- an answer that is compressed, partial or not in UTF-8 is relayed as it is;
- a single-page app with its own router may need a base path setting on its
  side;
- a script that passes `location` on as a whole, without `window.` in front, is
  not caught;
- a script written inside the page and allowed by its fingerprint
  (`sha256-…`) is refused by the browser when Side Door rewrites it;
- an app opened with `hide_proxy` works without an account and may hide what
  depends on one: log in to the app once inside Side Door.

## Security

**Only open apps you trust.** An app shown by Side Door runs at the address of
Home Assistant. Its JavaScript, and every script it loads from elsewhere, can
read what Home Assistant keeps in the browser, your login included, and act on
Home Assistant as you. It can read the other apps of the panel too. No setting
can prevent it while the app goes through the ingress: keep Side Door for apps
of your own network that you trust, never for a public website.

- Only the Home Assistant ingress (172.30.32.2) is accepted; no port is
  published.
- The cookie of the ingress (`ingress_session`) is not sent to the apps, and an
  app cannot set a cookie of that name. This is no barrier against the
  JavaScript of an app. Every other cookie of the request goes to the app; a
  `Cookie` written in `headers` replaces them all.
- Every Home Assistant account sees the panel. Every administrator reaches
  every app, another account only the apps with its name in `users`, from
  wherever Home Assistant is reachable. Keep the login of the app itself.
- **Sharing an app:** whoever can put a script into that app (a flaw in it, or
  a page its users can write) runs it with the rights of whoever opens the app
  in Side Door, **an administrator included**. On a browser used by several
  accounts, what an app kept in it stays there.
- When Home Assistant is opened in plain HTTP, the cookies an app reserves to
  HTTPS lose that mark and travel unencrypted between the browser and Home
  Assistant, like the rest of that session.
- The certificate of an `https://` app is checked when the app is given by a
  name and not when it is given by an IP address. Set `verify_tls` to `on` or
  `off` to decide. Keep it checked for an app reached over the Internet, above
  all when it receives `headers`.

## FAQ and troubleshooting

**"Not shared with your account"** — the account is not an administrator and
its user name is in no `users`. For an administrator: update the Supervisor
(2026.10.4 or later) and restart it.

**"No target yet"** — no address is set, or none is valid. The reason is in
the **Log** tab.

**"The app does not answer"** — Home Assistant cannot reach the address:
computer off, app stopped, firewall, or a rule between two networks. For an
app given by a name, the name may not resolve, or its certificate may not be
valid (`certificate verify failed` in the Log tab): set `verify_tls: off` for
that app if you trust the network in between.

**The page shows without style, or links leave the panel** — a path is not
rewritten. Look at the address that fails in the browser developer tools and
add the text that precedes it to `rewrite_prefixes`.

**Know when an app stops answering** — Side Door creates no sensor. Home
Assistant can watch the app itself, on its address of the local network, with
the **Ping** integration (machine on) or a `rest` sensor (app answering):

```yaml
rest:
  - resource: http://192.168.1.10:8000/
    scan_interval: 60
    timeout: 5
    binary_sensor:
      - name: Accounting answers
        unique_id: accounting_answers
        device_class: connectivity
        value_template: "{{ 'on' }}"
```

The sensor is `on` as soon as the app sends any HTTP answer and `unavailable`
when it sends none.
