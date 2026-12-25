# Changelog

All notable changes to Side Door are documented here.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and this project adheres to [Semantic Versioning](https://semver.org/).

## [2.17.0] - 2026-12-25

### Added

- Settings page: an icon of Home Assistant for each folder.
- Settings page: option to show the tabs as icons only on small screens.

### Changed

- The eye and the dashboard link of each app are in the settings page, now open to every account.

## [2.16.0] - 2026-12-24

### Changed

- Settings page: one list for the folders and the apps, put in order with a handle, also inside a folder.

## [2.15.0] - 2026-12-24

### Added

- Settings page: the order of the folders and apps in the row of tabs.

### Fixed

- Settings page on iOS: the list of folders no longer opens again after a choice.

## [2.14.1] - 2026-12-24

### Changed

- Settings page: a Save button applies the changes and goes back to the apps.
- Desktop app without a Back button: the name of an external site is shown before it opens, with a cross to close it.

### Fixed

- The icon of an app that refuses its first page (Plex) is shown.

## [2.14.0] - 2026-12-23

### Added

- Row of tabs: apps can be grouped in folders.
- Settings page in the panel: folders, and icons of the apps.

### Changed

- The rare options are shown with the unused optional options of Home Assistant.

## [2.13.0] - 2026-12-18

### Added

- Each app has its own message channels (BroadcastChannel), as for its storage.

### Fixed

- Saving failed in apps that send their data with a `Request` object.
- An app can no longer log out of Home Assistant or force HTTPS on its address
  (`Clear-Site-Data`, `Strict-Transport-Security`, `Alt-Svc`).
- Paths without quotes, page refreshes, import maps, picture lists, documents,
  subtitles and SVG icons are moved under the path of the app.
- `location = "/page"` stays in the app; a file made by the app opens.
- A page without a `<head>` tag is adapted like any other.
- The address of Home Assistant no longer appears in the errors of the log.

## [2.12.1] - 2026-12-17

### Fixed

- An app made with SvelteKit could load its page again without end (since 2.12.0).
- An app made with Vue Router opens on its own page.

## [2.12.0] - 2026-12-17

### Added

- Row of tabs: a home button goes back to Home Assistant in one click.

### Fixed

- A single-page app could open on a blank page or on its own "404" page
  (Bambuddy, Beszel): its router now reads the address of the app.

## [2.11.1] - 2026-12-13

### Changed

- The app is no longer marked experimental in Home Assistant.

## [2.11.0] - 2026-12-12

### Added

- Setting `device` of an app: `desktop` or `mobile` asks the app for that
  version (`auto` by default).

### Changed

- License changed: proprietary from this version (end user license agreement
  in `LICENSE`, French text prevailing, with an English translation; © 2026
  Pintjes. All rights reserved); versions 2.8.1 to 2.10.6 stay under
  GPL-3.0-or-later. No change in behavior.

## [2.10.6] - 2026-12-11

### Changed

- Option descriptions in one sentence (all options).

## [2.10.5] - 2026-12-11

### Changed

- Option descriptions in one sentence.

## [2.10.4] - 2026-12-10

### Fixed

- A script written on one long line still held every app of Side Door while
  its paths were moved: the time grew with the square of the line (about 1.5 s
  for 1 MB, over a minute for 8 MB). The paths are now moved in a time that
  grows with the length of the line.
## [2.10.3] - 2026-12-10

### Fixed

- A cookie an app set with a path outside its own (`Path=/` with `rewrite`
  off, or with an app under a folder) was sent by the browser to every other
  app of Side Door. Its path is now always moved under the path of the app. A
  cookie kept by the browser before this version stays where it is until it
  expires or is removed.
- A script written on one long line (a minified bundle) was copied again with
  each piece received: several seconds of work during which no app of Side
  Door answered. Each piece is now copied once.
- The configuration form in French has a name and a help for every setting of
  an app.

## [2.10.2] - 2026-12-07

### Fixed

- Cookies named `__Secure-…` (when Home Assistant is opened in plain HTTP) or
  `__Host-…` (always: Side Door moves their path) were refused by the browser,
  so a login could fail (for example a CSRF error). The browser now keeps them
  as `side_door.__Secure-…` or `side_door.__Host-…`, and the app gets them under
  their own names, also when it reads or writes them in JavaScript.

## [2.10.1] - 2026-12-03

### Changed

- Home Assistant shows Side Door with the "Experimental" label while it is in
  beta.
- Home Assistant 2026.12 sends the ingress path in the standard `X-Forwarded-Prefix`
  header, and will stop sending `X-Ingress-Path` in 2027.12. Side Door reads either
  one, and tells the apps it relays the path in `X-Ingress-Path` only, so that an app
  reading either header does not apply the path twice.

## [2.10.0] - 2026-11-30

### Changed

- **The panel is now visible to every Home Assistant account** (Home Assistant
  shows it to all or to the administrators only). What each account reaches is
  decided by Side Door: administrators everything, as before; the others
  nothing, unless an app is shared with them. Needs the Home Assistant
  Supervisor 2026.10.4 or later: without it, everything is refused. After this
  update, turn **Show in sidebar** off then on (or restart Home Assistant) for
  the other accounts to see the panel.
- An app cannot make Side Door answer with another of its places
  (`X-Accel-Redirect` is ignored).
- The mark Side Door puts in its scripts is made with a random key of the
  installation: it says nothing of the configuration.

### Added

- Setting `users` for an app: the user names, besides the administrators, that
  may open it. Their tabs page holds only their apps, without the report. Read
  *Security* in the documentation before sharing.
- A name and a short help for each setting of an app in the configuration form.
- A suggestion of the detection comes with the line to add, ready to copy.
- Documentation: how Home Assistant can tell that an app stopped answering.

## [2.9.1] - 2026-11-30

### Fixed

- Side Door no longer sends the cookie of the Home Assistant ingress
  (`ingress_session`) to the apps with the requests, and an app cannot set a
  cookie of that name with its answers. Their other cookies are unchanged.

## [2.9.0] - 2026-11-30

### Added

- Workers of an app (with `inject_script`): Side Door puts a small script in
  front of the script of a service worker, and of a plain worker (`Worker`,
  `SharedWorker`, from a file or from a `blob:` text). The registration, the
  addresses a worker uses (`fetch`, `importScripts`, lists of files kept for
  offline use, notifications) and the addresses it sees are adapted to the path
  of the app, as in its pages. This covers the common cases, over HTTP and
  HTTPS; the ones left are listed in the documentation. An app whose service
  worker could not be registered before may now install it. To recognise the
  script of a plain worker, Side Door adds `side_door_as` to its address.
- Each app has its own part of the kept files (Cache Storage) and of the
  databases (IndexedDB) of the browser, in its pages and in its workers: an app
  can no longer read or remove the ones of Home Assistant or of another app.
- When a service worker fails or gives nothing, the request goes to the app; a
  page it built without Side Door is replaced by the page of the app.
- After a change of Side Door (update or configuration), the service workers of
  an app and the files they kept are removed once, the next time the app is
  opened.
- Setting `service_worker` for an app (`auto` by default): `off` refuses its
  service workers and removes one already installed.
- A `Content-Security-Policy` that would refuse the script of Side Door (only
  fingerprints, `'strict-dynamic'` or a list of addresses) is completed for that
  script alone.
- The `frame-ancestors` rule is also taken out of a policy written in a
  `<meta>` tag.

### Changed

- An app that kept data in IndexedDB or in Cache Storage through Side Door
  starts empty once after this update: it now looks in its own part. An app
  that works offline downloads its files again after each change of Side Door.
  See the limits in the documentation.

### Fixed

- The `Service-Worker-Allowed` header of an app is kept under the path of the
  app. It was passed on as it was: `/` let the worker of an app cover the pages
  of Home Assistant.
- The nonce given to the script of Side Door is the one the policy sets for
  scripts, not the first one found (which could be the one of the styles).
- A plain worker started with a path (`new Worker('/worker.js')`) is asked
  under the path of the app.
## [2.8.2] - 2026-11-28

### Changed

- Shorter, calmer texts: the description of the app (now marked beta), the
  descriptions of the `apps` and `auto_settings` options (the details are in the
  Documentation tab), the README (no argument said twice, links that do not
  depend on where it is read) and the documentation (outdated note on version
  1.10 removed). No change to how the apps are relayed.

## [2.8.1] - 2026-11-27

### Changed

- License: GPL-3.0-or-later again. Version 2.8.0 was published under a
  proprietary license; 2.8.1 and the following versions are under
  GPL-3.0-or-later, like the versions before 2.8.0.
- The texts say "app", the word Home Assistant now uses, and show what Side Door
  does on its own. No change to how the apps are relayed.

## [2.8.0] - 2026-11-22

### Changed

- License changed: proprietary from this version (end user license agreement in `LICENSE`, French text with an English translation); earlier versions stay under GPL-3.0-or-later. No change to how the apps are relayed.

## [2.7.0] - 2026-11-19

### Added

- With several apps, an information button at the end of the row of tabs
  opens a report: for each app, every setting as it applies with its origin
  (`set`, `default`, `detected`), what the detection found, and its
  suggestions (`hide_proxy`, `headers`, `verify_tls`) with the reason and the
  warning. The button shows how many suggestions there are. It is what the log
  already said, seen at the last start; nothing more is applied.

## [2.6.1] - 2026-11-19

### Changed

- The log now has one line of verdict for each app the detection looked at:
  nothing needed, found (applied or not), refused with the reason, start page
  written in the configuration and not replaced, or not looked at. When the
  request that looks relayed fails, the log says so instead of staying
  silent. How the apps are relayed does not change.

## [2.6.0] - 2026-11-19

### Added

- Automatic detection (option `auto_settings`: `apply` by default, `report`,
  `off`). At each start the add-on looks at each app with a few plain GET
  requests (no cookie, no login, no `headers`) and finds its start page when
  the root of the app redirects to one. It is applied only when every
  redirection stays on the app and sets no cookie, the page is not a login
  (address, password field) and answers normally; a `start` you write is
  never replaced; an app that does not answer keeps the page found last time
  (`/data/detected.json`). The log says what was found (`(detected)`) and why
  nothing was applied.
- The first time the detection runs (no `/data/detected.json` yet), `apply`
  only says what it found and applies nothing; the next start applies it.
- `hide_proxy`, `headers` and `verify_tls` are never set automatically: the
  log suggests them (different answer to a relayed request, 401/403 to a plain
  request, certificate that does not pass).

### Fixed

- A stop asked while the add-on is starting is no longer ignored.

## [2.5.0] - 2026-11-19

### Added

- The log lists, for each app, every setting as it applies and where it comes
  from: `(set)` when written in the configuration, `(default)` when left out
  (names of headers only, never their values).

### Changed

- The descriptions of the configuration and the documentation say that only
  `name` and `url` are needed: a setting left out takes its default. No change
  to how the apps are relayed.

## [2.4.2] - 2026-11-17

### Fixed

- Stopping the add-on took 10 s and left it in error: the stop signal of the
  nginx image (SIGQUIT) was ignored, and the container was killed. It now
  stops at once, cleanly. The CI checks it.

## [2.4.1] - 2026-11-17

### Fixed

- 2.4.0 could leave an answer unfinished when its last piece came empty.

## [2.4.0] - 2026-11-17

### Fixed

- A rewritten answer was held until its end: a stream of data (live values,
  a long list sent bit by bit) stayed blocked. It is now relayed line by line,
  as it comes.
- An answer the app says is not in UTF-8 (`charset=iso-8859-1`…) is relayed as
  it is from its first byte.

## [2.3.0] - 2026-11-17

### Fixed

- `inject_script` now also covers the forms an app creates (`action`,
  `formAction`), the windows it opens (`window.open`) and the HTML it inserts
  as a block (`innerHTML`, `outerHTML`, `insertAdjacentHTML`).
- What an app sends with `fetch` or `XMLHttpRequest` gets its own addresses
  back: an app that edits and saves a page or its settings no longer stores the
  address of Home Assistant in its data.
- The way back from a login on another site refuses an encoded `..`.

## [2.2.0] - 2026-11-17

### Fixed

- A host name that did not resolve when the add-on started (Internet not
  ready yet) stopped the whole add-on. Names are now looked up at each use: such
  an app only has its own tab unavailable, and a name whose addresses change
  is followed.
- A cookie with `Domain=` was refused by the browser (login that loops): the
  domain is dropped. A cookie an app writes in JavaScript stays under the path
  of the app.
- An app that emptied the storage of the browser at log out logged you out of
  Home Assistant and cleared the eye. Each app now has its own part of that
  storage (when `inject_script` is on, the default). What an app kept there
  before is no longer seen: it may ask for a login or its settings once.

## [2.1.0] - 2026-11-17

### Changed

- `inject_script` is on by default: an app built in JavaScript works without
  any setting. Turn it off for an app that behaves badly with it. The
  certificate stays automatic, and `hide_proxy` stays a choice of yours: it
  lets everyone who opens the panel into the app without its login.

## [2.0.0] - 2026-11-17

### Changed

- **Breaking:** `rewrite_paths`, `inject_script` and `hide_proxy` are now
  settings of each app (`rewrite`, `inject_script`, `hide_proxy` in the
  entries of `apps`), no longer options of the whole add-on. An app that
  needed one of them must have it set again after the update.

### Added

- The certificate of an `https://` app is checked when the app is given by a
  name, not when it is given by an IP address. `verify_tls` (`auto`, `on`,
  `off`) decides for an app.

### Documentation

- Security: every app shown by Side Door can act on Home Assistant as you; only
  open apps you trust.

## [1.10.1] - 2026-11-17

### Fixed

- An answer the app compressed although nobody asked for it was damaged: it
  is relayed as it is.
- A page that is not in UTF-8 (ISO-8859-1, Windows-1252…) lost its accented
  letters: it is relayed as it is.
- A piece of an answer (a download that resumes) is no longer rewritten.
- The log no longer shows the user name and password of a refused address
  written `http://user:password@host/`.

### Changed

- Tests are part of the repository and of the CI: what the add-on writes from
  the options, and the add-on at work in front of a test app.

## [1.10.0] - 2026-11-16

### Added

- `&only=1` after `?app=` opens the app alone, without the row of tabs, on
  every device. The link icon offers both paths, each with a Copy button.

## [1.9.1] - 2026-11-16

### Fixed

- The link icon gives the `/app/<add-on>?app=<app>` path when Home Assistant
  has it: it keeps working when the add-on is not shown in the sidebar, while
  the sidebar address goes away with the sidebar entry.

## [1.9.0] - 2026-11-16

### Added

- Next to the eye of each tab, a link icon copies the path a dashboard button
  needs to open that app (`/app/<add-on>?app=<app>`). When the browser does
  not allow copying, the path is shown, selected, ready to be copied.

## [1.8.0] - 2026-11-16

### Added

- An eye at the end of the row of tabs: click it, then click the apps to hide
  or show (struck through, with a crossed eye, when hidden). A hidden app has
  no tab and is not loaded. The choice is kept by the browser; an app opened by
  a dashboard button still opens.

## [1.7.0] - 2026-11-16

### Added

- An app of the list can be `hidden`: it keeps its entry, but has no tab and
  is not relayed. The other apps do not move.

## [1.6.2] - 2026-11-15

### Fixed

- The log no longer shows the parameters of the addresses (what follows `?`):
  the error messages of nginx wrote whole addresses, tokens of the apps
  included.
- An app given by a host name is reached at its IPv4 addresses: without an
  IPv6 route, each request first failed on an IPv6 address.

## [1.6.1] - 2026-11-15

### Fixed

- The translations of version 1.6.0 could not be read.

## [1.6.0] - 2026-11-15

### Added

- An app of the list can have `headers`, sent with every request: for an app
  behind a gate that lets a token in (a service token of an access proxy).
- The rule of a page that says who may show it (`frame-ancestors` of its
  Content-Security-Policy) is removed, like `X-Frame-Options`.
- `inject_script`: the injected script carries the pass (`nonce`) of a
  page that only runs the scripts it knows.

## [1.5.1] - 2026-11-15

### Added

- An app of the list can have a `start` page: the page its tab opens on,
  when it is not the root of the app.

## [1.5.0] - 2026-11-15

### Added

- Option `hide_proxy`, for apps that ask for a login through Side Door but
  not on the local network: the app is no longer told that the request was
  relayed.

### Fixed

- `inject_script`: back from a login on another site, Home Assistant
  answered `401: Unauthorized`. The browser now comes back to the panel,
  which opens the app on the right page.

## [1.4.4] - 2026-11-15

### Added

- `inject_script`: an app that sends the browser to another site to log in
  (an account service) now opens that site in the whole window, since such
  pages refuse to be shown inside the panel, and gives it the right address
  to come back to. Back on the app, a button leads to Home Assistant.

## [1.4.3] - 2026-11-15

### Fixed

- Scripts loaded by other scripts (JavaScript modules: `import … from "/…"`,
  `import("/…")`) are rewritten too.

## [1.4.2] - 2026-11-15

### Fixed

- An app that checks the fingerprint of its scripts (Subresource Integrity)
  refused the rewritten ones and stayed blank: that check is dropped for the
  pages and scripts the add-on rewrites.

## [1.4.1] - 2026-11-15

### Fixed

- After an update or a change of the configuration, the browser could keep
  using pages and scripts rewritten the old way (an app fixed by the update
  stayed broken). What the browser keeps is now tied to the version and the
  configuration.

## [1.4.0] - 2026-11-15

### Changed

- The answers of the apps are rewritten by a script of the add-on instead of
  nginx text filters. Upper and lower case are now told apart.

### Fixed

- An app stayed blank when one of its scripts had a name ending like a
  rewritten text (`resolveUrl("/…")`, `baseHref="/…"`): the name was put in
  lower case.
- An address without scheme (`href="//example.com/x"`) is left as it is.
- Between two pages of an app, the tab no longer flashes white: it keeps the
  background colour of the app.

## [1.3.8] - 2026-11-15

### Fixed

- The full addresses of an app stay full addresses once rewritten: an app
  that expected one no longer stops on a bare path.

## [1.3.7] - 2026-11-15

### Fixed

- Answers of a GraphQL API (`application/graphql-response+json`) are
  rewritten like the other JSON answers.

## [1.3.6] - 2026-11-15

### Fixed

- Pictures missing in an app that writes its own full address in its answers
  (`http://192.168.1.10:9999/picture`): these addresses are rewritten too.

## [1.3.5] - 2026-11-15

### Fixed

- Plain HTTP: a cookie marked `Partitioned` was still refused by the
  browser, and the login kept looping. That mark is removed too.

## [1.3.4] - 2026-11-15

### Added

- The log tells when an app sets a cookie: its name and its marks, never its
  value. It is what explains a login that loops.

## [1.3.3] - 2026-11-15

### Fixed

- Logging in to an app looped when Home Assistant was opened in plain HTTP
  and the app reserved its cookies to HTTPS: in that case the cookies lose
  that mark.

## [1.3.2] - 2026-11-15

### Fixed

- A tab stayed blank after the address of its app had been corrected: the
  browser kept following the permanent redirection the first address had
  answered. Such redirections are no longer kept, and the apps of the tabs
  moved to a new path (you log in to them once more).

## [1.3.1] - 2026-11-15

### Fixed

- `inject_script`: an app that looks at the page around it no longer takes
  the panel for its own shell.
- `inject_script`: the browser no longer keeps the pages and scripts of the
  app, so turning the option on takes effect without emptying its cache.

## [1.3.0] - 2026-11-15

### Added

- Experimental option `inject_script`, for apps that build their addresses
  in JavaScript: a script loaded before the app moves its requests, its
  navigation and its redirections under the ingress path.

## [1.2.0] - 2026-11-15

### Added

- A dashboard button can open a given app: add `?app=<name>` to the address
  of the panel.

## [1.1.0] - 2026-11-15

### Added

- Several apps in the same panel: each app has the name you choose, shown on
  a tab. An app keeps its page when you switch tabs.

## [1.0.1] - 2026-11-15

### Fixed

- A redirection of the app (to its login page, for example) ended in
  "502: Bad Gateway": the rewritten address was made absolute.

## [1.0.0] - 2026-11-15

### Added

- A web app of the local network shown in a sidebar panel, through the Home
  Assistant ingress.
- Paths, redirections and cookies rewritten for the ingress path.
- WebSockets relayed.
- A page that says so when the address is missing or the app does not answer.
