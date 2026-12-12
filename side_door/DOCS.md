# Side Door

Side Door is a Home Assistant app that opens web apps of your local network in
the Home Assistant sidebar, through the Home Assistant ingress. In the usual case you
write no rewrite rule: a name and an address are enough (see the limits in
*What is rewritten*).

## Contents

- [How it works](#how-it-works)
- [Installation](#installation)
- [Configuration](#configuration)
- [Several apps](#several-apps)
- [What is rewritten](#what-is-rewritten)
- [Security](#security)
- [FAQ and troubleshooting](#faq-and-troubleshooting)

## How it works

```text
 Browser ── HTTPS ──▶ Home Assistant (login) ── ingress ──▶ Side Door (nginx)
                                                                │  HTTP or HTTPS, local network
                                                                ▼
                                                        your app (target_url)
```

The app is shown in a sidebar panel. Your browser only talks to Home
Assistant, so:

- an app served in plain HTTP works inside a Home Assistant opened in HTTPS
  (no mixed content);
- the app is reachable wherever Home Assistant is (Nabu Casa, your own
  tunnel), behind the Home Assistant login;
- Side Door publishes no port.

WebSockets are relayed.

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
| `apps` | empty | A list of apps, each with a `name`, a `url` and its own settings (see below). When filled, `target_url` is ignored. |
| `rewrite_prefixes` | empty | Advanced: more texts after which a path is rewritten. |
| `auto_settings` | `apply` | Automatic detection of the start page (see below): `apply`, `report` (only said in the Log tab) or `off` (no request). |
| `max_body_mb` | `100` | Largest upload, in MB. |
| `timeout` | `120` | Seconds to wait for an answer of the app. A WebSocket with no traffic for that long is closed. |

The panel title and icon are fixed (a Home Assistant limit: they are not
options). Administrators open every app; the other accounts only the apps
shared with them (see *Share an app with an account that is not an
administrator*).

## Several apps

Fill `apps` with one entry per app:

```yaml
apps:
  - name: Accounting
    url: http://192.168.1.10:8000
  - name: Printer
    url: http://192.168.1.20
```

### Settings of an app

Only `name` and `url` are needed. A setting you leave out takes its default
(the table below), which is what most apps need: do not add a setting just
because the form shows it. The **Log** tab says, for each app, every setting as
it applies and where it comes from: `(set)` when it is written in the
configuration, `(default)` when it is left out.

In the form of Home Assistant, a switch that is left out shows **off**, even for
`rewrite` and `inject_script`, which are then **on**. Saving without touching
them writes nothing. Switching one on then off writes `false`, which turns the
setting off; the form cannot remove it: delete its line when editing in YAML.

Each entry can also have, only when the app needs it:

| Setting | Default | Description |
|---|---|---|
| `start` | empty | The page the tab opens on, when the interface is not at the root of the app: `web/index.html` for Plex. |
| `rewrite` | on | Rewrites the paths of the app (see below). Turn off for an app that already handles the `X-Ingress-Path` header. |
| `inject_script` | on | Needed by an app that builds its addresses in JavaScript (see below). Turn off for an app that behaves badly with it. |
| `hide_proxy` | off | For an app that asks for a login through Side Door but not on the local network (see below). |
| `service_worker` | `auto` | `off` refuses the service workers of the app and removes one already installed (see *Workers and what an app keeps in the browser*). |
| `verify_tls` | `auto` | The certificate of an `https://` app (see *Security*). |
| `view_mode` | `auto` | Send a desktop or mobile browser profile to this site, or leave browser detection unchanged with `auto`; an explicit `User-Agent` header takes precedence for proxied requests. |
| `headers` | empty | Headers sent with every request (see below). |
| `hidden` | off | The app is put aside (see below). |
| `users` | empty | The accounts, besides the administrators, that may open the app (see below). |

### Share an app with an account that is not an administrator

By default only the administrators open the apps. To share one, write in
`users` the **user names** of Home Assistant (the name used to log in, not the
display name; an administrator finds it in **Settings → People → Users**),
separated by commas. Upper and lower case do not matter.

```yaml
apps:
  - name: Printer
    url: http://192.168.1.20
    users: "alice, bob"
```

- The panel of Side Door is **visible to every account**: Home Assistant shows
  or hides it for all of them at once, not app by app. An account nothing is
  shared with sees a page that says so. Each user can hide the entry from their
  own sidebar.
- **After updating from 2.9 or earlier**, an account that is not an
  administrator may still not see the panel: an update does not make Home
  Assistant register it again. In the **Info** tab of Side Door, turn **Show in
  sidebar** off, then on again (or restart Home Assistant), and have the other
  account reload its page.
- Side Door decides on each request, from what the Home Assistant Supervisor
  says about the account (Supervisor 2026.10.4 or later). When the Supervisor
  says nothing, everything is refused, to administrators too.
- The tabs page of such an account holds only its apps: no other name or
  address, and no report. With a single entry in the configuration, the app
  itself is shared or refused.
- An account without a user name cannot be given an app.
- **What is given is the whole server behind the address**, not only the page:
  everything that address serves, other applications on the same server and
  port included. Use `users` only for an app whose server holds nothing else
  you want to keep from that account.
- The app keeps its own login. With `hide_proxy` or `headers`, the accounts
  you write get through as you do: an app that lets Home Assistant in without a
  login lets them in without one. The Log tab says it.
- Read *Security* below before sharing.
- A change takes effect when Side Door restarts. What a browser already kept of
  an app is not erased by removing the account. A change of the rights of an
  account in Home Assistant may need a restart of the Supervisor to be seen (not
  verified).

### Automatic detection

At each start (and each restart), Side Door looks at every app with a few
plain `GET` requests: no cookie, no login, none of your `headers`. It sends at
most 5 requests per app, waits 5 seconds at most, and writes what it learnt in
`/data/detected.json` (inside Side Door).

- **`start`** is found, and used, when the root of the app redirects to a page
  of the app. It is only applied when every redirection stays on the app and
  sets no cookie, the page answers normally, its address has nothing of a login
  (`login`, `signin`, `auth`, `sso`, `oauth`, `session`, `account`) and the
  page has no password field. Otherwise nothing is applied and the Log tab says
  why. A `start` you write is never replaced. If the app does not answer at
  start, the page found last time is kept. In the log, `(detected)` marks it.
- **`hide_proxy`**, **`headers`** and **`verify_tls`** are never set
  automatically; the Log tab only suggests them: when the app answers
  differently to a request that looks relayed (`hide_proxy`: it would open the
  app without login to whoever may open it in Side Door), when it answers 401
  or 403 to a plain request (`headers`), or when its certificate does not pass
  (`verify_tls`). A suggestion comes with the line to add to the entry of the
  app, ready to copy; you add it yourself, if you want it.
- The Log tab has one line for each app that was looked at, whatever the
  result (`no start page needed`, `found`, `no start page applied (reason)`,
  `written in the configuration, not replaced`, `not looked at`).
- With several apps (a row of tabs), the information button at the end of the
  row opens a report with the same content as the log, as of the last start:
  for each app, every setting with its origin (`set`, `default`, `detected`),
  the verdict of the detection and the suggestions with their reason and
  warning. The button shows the number of suggestions. With a single app there
  is no row, so no report: the Log tab is the place.
- With `auto_settings: report` the Log tab says what was found and nothing is
  applied; with `off` no request is sent.
- The very first time the detection runs (no `/data/detected.json` yet, for
  example right after updating to this version), `apply` only says what it
  found and applies nothing: read the Log tab, then restart Side Door to
  apply it.

What detection cannot do:

- An app that shows its login without redirecting, and without a password
  field in the first 256 KB of the page (an app that draws everything in
  JavaScript), is not seen as a login: a `start` could then be wrong. Write
  `start` yourself, or set `auto_settings: off`.
- A redirection made in JavaScript, not by the server, is not followed.
- Why Plex needs `start: web/index.html` is not established: detection finds
  it only if the root of Plex redirects to it. If the Log tab does not say so,
  keep writing it.
- An app that counts every request sees 1 to 5 more at each start.

A target set with `target_url` takes the default settings.

An entry can have `headers`, sent to the app with every request. They are
written `Name: value` and separated by ` | `. This is for an app behind a
gate that lets a token in, such as a service token of Cloudflare Access:

```yaml
  - name: Remote app
    url: https://app.example.com
    headers: "CF-Access-Client-Id: <id> | CF-Access-Client-Secret: <secret>"
```

The gate then lets Side Door in on its own: everyone who may open that app
goes through it without logging in there.

To hide apps in one browser only, click the eye at the end of the row of
tabs, then click the apps to hide or show: a hidden app is struck through,
with a crossed eye. Click the eye again to finish. A hidden app has no tab and
is not loaded, but Side Door still relays it: an app opened by a dashboard
button (`?app=`) still opens. The choice is kept by the browser.

An entry can also be `hidden` in the configuration, for every browser: the
app is put aside without losing its settings.
It has no tab, is not loaded, and its address under the panel answers
"not found". The other apps keep their place.

With two apps or more, the panel shows a row of tabs with the names you
chose. An app is loaded the first time its tab is opened and keeps its page
when you switch tabs. The panel opens on the tab you used last.

With a single entry, the app fills the panel, without tabs.

### Open a given app from a dashboard

The simplest: click the eye at the end of the row of tabs, then the link icon
next to the app. It offers two paths, each with a Copy button: one opens the
panel on that app with the row of tabs, the other (ending with `&only=1`)
opens the app alone, without the row. On the button card, choose the action
*Navigate* and paste the path.

The path is the address of the panel followed by `?app=` and the name of
the app. On a button card:

```yaml
type: button
name: Printer
tap_action:
  action: navigate
  navigation_path: /app/<slug of Side Door>?app=Printer
```

The slug is in the address bar when the panel is open (for example
`4f047962_side_door`). The `/app/…` path works whether or not Side Door is
shown in the sidebar; the sidebar address (`/4f047962_side_door`) only works
while it is. Upper and lower case do not matter.

The sidebar keeps one entry, named Side Door: Home Assistant gives one panel
to each of its apps and takes its title from that app itself. The names you choose
are the ones on the tabs.

Moving from one app to several (or back) changes the path of the apps: you
log in to them once more.

## What is rewritten

Behind the ingress, the app is not at `/` but under a path such as
`/api/hassio_ingress/<token>/`. Most apps write links starting with `/`
(`/static/style.css`, `/login`), which would leave the ingress. With
`rewrite` on (the default), Side Door:

- rewrites redirections (`Location`) and the path of cookies, and drops the
  `Domain` of cookies (it names the app, not Home Assistant: the browser
  would refuse them). A cookie named `__Host-…` is kept by the browser only
  at the path `/`: the browser gets it as `side_door.__Host-…`, and the app
  under its own name;
- rewrites, in HTML, CSS, JavaScript and JSON answers, a path starting with
  `/` found right after `href="`, `src="`, `action="`, `poster="`,
  `srcset="`, `url(`, `fetch("`, `;url=`, and the `import` of JavaScript
  modules (single quotes too);
- rewrites the full addresses of the app itself (`http://192.168.1.10:8000/…`)
  found in these answers;
- sends the `Host`, `Origin` and `Referer` headers the app expects, so that
  its cross-site request checks (CSRF) keep working;
- removes `X-Frame-Options` and the `frame-ancestors` rule of the
  Content-Security-Policy, since the app is shown inside the panel (see
  *Content-Security-Policy* below);
- drops the fingerprint check of scripts (Subresource Integrity): a rewritten
  script no longer has the fingerprint the app expects.

Side Door takes the ingress path from the `X-Forwarded-Prefix` header that Home Assistant
2026.12 and later sends, or else from `X-Ingress-Path` (deprecated, removed in
Home Assistant 2027.12). The app is told the path in `X-Ingress-Path` only, never
in both headers: an app that reads either one would apply the path twice.

A rewritten answer is relayed line by line, as it comes: a stream of data
reaches the browser without waiting for its end. An answer the app says is in
another encoding than UTF-8 is relayed as it is.

Limits of the rewriting:

- a path built in JavaScript at run time is not seen. If it always follows the
  same text, add that text to `rewrite_prefixes` (for example `data-url="`);
- a single-page app with its own router may need a base path setting on its
  side instead.

### Apps that build their addresses in JavaScript

Some apps send an almost empty page and a program that builds every address
in the browser. Nothing can be rewritten in what Side Door relays, and the
app stays blank or leaves the panel. With `inject_script` on (the default), Side Door:

- loads a small script before the app. It moves under the ingress path the
  requests of the app (`fetch`, `XMLHttpRequest`, WebSocket), its internal
  navigation, the addresses it puts on the elements it creates (forms
  included), the HTML it inserts, the windows it opens and the cookies it writes
  itself;
- puts the addresses back as the app wrote them in what the app sends
  (`fetch`, `XMLHttpRequest`): a page or settings it edits and saves never keep
  the address of Home Assistant;
- gives the app its own part of what the browser keeps (`localStorage`,
  `sessionStorage`, the kept files of Cache Storage, the IndexedDB databases):
  it only sees what it wrote, and an app that empties it at log out no longer
  logs you out of Home Assistant, nor empties what another app keeps;
- replaces `window.location` and `document.location` in the scripts of the
  app by an object that shows the app an address without the ingress path, and
  keeps its redirections inside the panel.

When the app sends the browser to another site to log in, that site opens in
the whole window (login pages refuse to be shown inside another page). Once
logged in, the browser comes back to the Side Door panel, which opens the app
on the page it expects. This needs the app to be a tab (two apps or more).

It is on by default: an app that does not need it is not disturbed by it. A
form sent by the browser itself, without JavaScript, is not put back. It
cannot work with every app: a script that reads
`location` without `window.` in front is not caught. Turn it off for an app
that behaves badly with it.

### Workers and what an app keeps in the browser

With `inject_script` on (the default), Side Door also adapts, in the common
cases, the workers of an app: its service workers (a browser offers them only
when Home Assistant is opened over HTTPS, or on the computer itself) and the
plain workers its pages start (`Worker`, `SharedWorker`), over HTTP too. See
the limits below.

- **Registration.** The script and the `scope` an app asks for are moved under
  the path of the app: `register('/sw.js', { scope: '/' })` registers the
  worker of the app, for the app only. The app only sees its own workers: an
  app that removes "all" workers does not remove the one of Home Assistant or
  of another app.
- **Inside a worker.** Side Door puts a small script in front of the script of
  a worker. As in a page, it moves the addresses the worker uses (`fetch`,
  `importScripts`, lists of files to keep for offline use, notifications,
  windows it opens) and shows the worker addresses without the path of Home
  Assistant, so that its own tests of paths keep working.
- **Kept files and databases.** Each app has its own part of Cache Storage and
  of IndexedDB, the same in its pages and in its workers. An app that removes
  "all" caches or databases only removes its own.
- **When a service worker goes wrong.** If it fails or gives no answer, the
  request goes to the app. If it answers a page with HTML it built itself, the
  page of the app is preferred; without network, the script of Side Door is at
  least added to that HTML.
- **After a change of Side Door** (an update, or a change of its
  configuration), the service workers of an app and the files it kept are
  removed the next time the app is opened in a browser, and the page is loaded
  again once: what they kept was rewritten for the old version.

Side Door also keeps the `Service-Worker-Allowed` header under the path of the
app, whatever the settings: `/` becomes the path of the app, and a value that
leads elsewhere is dropped. Following this header, the browser does not let the
worker of an app cover the pages of Home Assistant.

To do without the service workers of an app, set `service_worker: off` for it:
a registration is refused, and a worker already installed is removed the next
time the app is opened (or the next time the browser looks for its update).
The plain workers of the app still run.

What you will notice:

- After the update to this version, an app that kept data in IndexedDB or in
  Cache Storage through Side Door starts empty once: it now looks in its own
  part. What it kept before is not deleted, but no longer seen.
- After each change of Side Door, an app that works offline downloads its
  files again. Its databases and its storage are left alone.
- The name of the part of an app comes from its name in the configuration:
  renaming an app, or moving from one app to several, starts it empty too.

Limits:

- Side Door knows a script is the one of a **service worker** from what the
  browser says with the request (`Sec-Fetch-Dest`, or `Service-Worker: script`).
- For a **plain worker** it does not rely on that: over plain HTTP the browser
  says nothing, and the service worker of Home Assistant, which asks for the
  script again, makes it say something else. Side Door adds a mark to the
  address of the worker (`side_door_as=worker`, or `module`). The worker does
  not see it; the app receives it with the request and can ignore it. A module
  worker asks for its script a second time (`side_door_as=boot`): Side Door
  answers it with its own script, which the worker imports first.
- Some workers cannot be adapted. Such a worker does **not see the same
  databases and kept files as its page**, which has its own part:
  - a script the app sends compressed although not asked to, or not in UTF-8;
  - a `blob:` address made somewhere else than in the page or the worker that
    starts it (another frame, a message from a worker);
  - an address given as another kind of object than a text or a `URL` (as
    with "Trusted Types");
  - for a module worker made from a `blob:` address, what it imports runs
    before Side Door.

  For an app that needs one of them, set `inject_script: false`: its pages are
  then not separated either (nor adapted).
- A `data:` worker is left as it is: the browser gives it no access to the data
  of its page, with or without Side Door.
- A service worker that answers something else on purpose (a page it built
  that is not HTML, another file than the one asked) cannot be told from one
  that works: Side Door relays what it gives. `service_worker: off` is the way
  out.
- A worker made from a text of the page (`blob:`) is started from a copy of
  that text with the script of Side Door in front: a first line `'use strict'`
  then no longer applies to the whole text.
- Push messages need the push service of the browser: they were only tested
  with a message made up in the developer tools.
- A service worker stays in the browser while the app is not opened again: it
  is removed by `service_worker: off`, or with the developer tools of the
  browser (*Application* → *Service workers* → *Unregister*).
### Content-Security-Policy

Side Door keeps the policy of an app, except for the rule that says who may show
it (`frame-ancestors`), taken out of the header and of the
`<meta http-equiv="Content-Security-Policy">` tag (where the browser ignores
it anyway; a tag written with `&…;` codes is left as it is).

The script of Side Door is loaded from the address of Home Assistant:

- a policy that allows `'self'` lets it load as it is;
- a policy with a nonce for its scripts: the script gets that nonce;
- a policy in a header that would refuse the script is completed for it alone,
  in the pages that get it: with the address of that one file, or, when the
  policy relies on fingerprints (`sha256-…`) or `'strict-dynamic'`, with a
  nonce made for this answer only. Such a page is then fetched in full at each
  visit;
- a policy written in the page (`<meta>`) only applies to what follows it: the
  script comes first and is not held by it;
- a policy with no script at all (`script-src 'none'`) is left as it is. So is
  a policy that allows `'unsafe-inline'` without a nonce or a fingerprint, when
  Home Assistant does not say its own address: adding a nonce would switch
  `'unsafe-inline'` off.

Limits: a script written **inside the page** and allowed by its fingerprint is
refused by the browser if Side Door rewrites something in it (a path, or
`window.location`), since its fingerprint changes. A policy that names the full
address of the app (`connect-src http://192.168.1.10:8000`) is not rewritten in
a header. In such a case the app may only partly work.

### Apps that only trust the local network

Some apps let the local network in without a login, and ask for one as soon
as a request was relayed (they look at the `X-Forwarded-For` header). Plex
does. With `hide_proxy` on, Side Door no longer says the request was
relayed: the app sees a request coming from Home Assistant itself. Set it
only on the apps that need it. The
address of Home Assistant must then be one the app lets in without a login
(in Plex: Settings → Network → *List of IP addresses and networks that are
allowed without auth*).

Everyone who may open that app then enters it without a login: only use it
when that is what you want.

An app opened this way works without an account, and may hide what depends
on one (in Plex, the menu of the three dots on a poster does not open). To
get it back, log in to the app once inside Side Door. Since the app has its
own part of the storage of the browser, a login made in a normal tab is not
seen here, and this login stays in Side Door.

## Security

**Only open apps you trust.** An app shown by Side Door runs at the address of
Home Assistant. Its JavaScript, and every script it loads from elsewhere, can
read what Home Assistant keeps in the browser, your login included, and act on
Home Assistant as you. It can read the other apps of the panel too. No setting
can prevent it while the app goes through the ingress: keep Side Door for apps
of your own network that you trust, never for a public website.

- Only the Home Assistant ingress (172.30.32.2) is accepted; no port is
  published.
- Side Door does not send the cookie of the ingress (`ingress_session`) to the
  apps with the requests, and an app cannot set a cookie of that name with its
  answers. This keeps it out of what the server of an app, or someone listening
  between Side Door and the app, gets with each request. It is no barrier
  against the JavaScript of an app, which can still read it (see above). Every
  other cookie of the request goes to the app, as with any web server at that
  address (for example one set by a gateway in front of Home Assistant on the
  same address). A `Cookie` written in `headers` replaces them all.
- Every Home Assistant account sees the panel; what it reaches is decided by
  Side Door. Every administrator reaches every app, another account only the
  apps with its name in `users` (none by default), from wherever Home Assistant
  is reachable. The login of the app itself still applies: keep it.
- **Sharing an app:** whoever can put a script into that app (a flaw in it, or
  a page its users can write) runs it with the rights of whoever opens the app
  in Side Door, **an administrator included**. Do not share an app in which the
  accounts you give it to, or others, could do that, unless you trust them as
  you trust an administrator. On a browser used by several accounts, what an app
  kept in it stays there.
- When Home Assistant is opened in plain HTTP (`http://` on the local
  network), the cookies an app reserves to HTTPS lose that mark, otherwise
  nobody could log in to it, and one named `__Secure-…` is renamed as above
  (`side_door.__Secure-…`). They then travel unencrypted between the browser
  and Home Assistant, like the rest of that session. Over HTTPS these cookies
  keep that mark.
- The certificate of an `https://` app is checked when the app is given by a
  name (`https://app.example.com`) and not when it is given by an IP address
  (`https://192.168.1.1`), since devices of a local network often sign their
  own certificate. Set `verify_tls` to `on` or `off` to decide. Keep it
  checked for an app reached over the Internet, above all when it receives
  `headers`: they would otherwise go to whoever stands in the way.

## FAQ and troubleshooting

**Know when an app stops answering** — Side Door creates no sensor (it has no
access to the Home Assistant API). Home Assistant can watch the app itself, on
the address of your local network. This does not go through Side Door.

- To know that the machine is on: **Settings → Devices & services → Add
  integration → Ping**. It does not see an app that stopped on a running
  machine.
- To know that the app answers, add to `configuration.yaml` (`verify_ssl:
  false` only for a self-signed certificate):

```yaml
rest:
  - resource: http://192.168.1.10:8000/
    scan_interval: 60
    timeout: 5
    verify_ssl: true
    binary_sensor:
      - name: Accounting answers
        unique_id: accounting_answers
        device_class: connectivity
        value_template: "{{ 'on' }}"
```

The sensor is `on` as soon as the app sends any HTTP answer, a login page or an
error included, and `unavailable` when it sends none (it is never `off`). An
automation can then warn you:

```yaml
alias: Accounting does not answer
triggers:
  - trigger: state
    entity_id: binary_sensor.accounting_answers
    not_to: "on"
    for:
      minutes: 5
actions:
  - action: notify.notify
    data:
      message: Accounting has not answered for 5 minutes
```

**"Not shared with your account"** — the account is not an administrator and
its user name is in no `users`. An administrator who sees it: the Supervisor
did not say who is looking; update it (2026.10.4 or later) and restart it.

**"No target yet"** — no address is set, or none is valid. The reason is in
the **Log** tab.

**"The app does not answer"** — Home Assistant cannot reach the address:
computer off, app stopped, firewall, or a rule between two networks.

**The page shows without style, or links leave the panel** — a path is not
rewritten. Look at the address that fails in the browser developer tools and
add the text that precedes it to `rewrite_prefixes`.

**"The app does not answer" for an `https://` app given by a name** — its
certificate may not be valid (self-signed, expired, another name). The Log tab
says `certificate verify failed`. Set `verify_tls: off` for that app if you
trust the network in between.

**"The app does not answer" for an app given by a name** — the name may not
resolve (Internet not ready, typing error). It is looked up again at each
visit: the other apps are not affected.
