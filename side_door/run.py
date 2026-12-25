#!/usr/bin/env python3
# © 2026 Pintjes. All rights reserved. See LICENSE.
"""Side Door: starts nginx in front of web apps of the local network.

Reads the add-on options, writes the nginx configuration and replaces itself
with nginx. Only the Home Assistant ingress can reach the proxy: no port is
published, Home Assistant does the authentication.

One app is shown alone in the panel. Several apps are shown under a row of
tabs, each app under its own path (/app/<id>/).

nginx relays the requests; njs/side_door.js changes the answers (addresses of
the app moved under the ingress path, cookies in plain HTTP).
"""
import concurrent.futures
import hashlib
import hmac
import html
import http.client
import http.server
import ipaddress
import json
import os
import re
import signal
import socketserver
import ssl
import subprocess
import sys
import threading
import time
from urllib.parse import urljoin, urlsplit

OPTIONS = "/data/options.json"
DETECTED = "/data/detected.json"
MARK_KEY = "/data/mark_key"
# Folders of the row of tabs and icons (see clean_tabs)
TABS = "/data/tabs.json"
TABS_SOCKET = "/tmp/side_door_tabs.sock"
CONF = "/tmp/side_door.conf"
SHELL_DIR = "/tmp/side_door_web"
NJS_SOURCE = "/njs/side_door.js"
NJS = "/tmp/side_door.js"
PORT = 8792
WEB = "/web"
# web/shim.js with the mark of this start (see main)
GENERATED = "/tmp/side_door_scripts"

# What comes right before a root-relative path in a page. The path that
# follows is moved under the ingress path.
PREFIXES = [
    'href="', "href='", 'src="', "src='", 'action="', "action='",
    'poster="', "poster='",
    'srcset="', "srcset='", "url(", 'url("', "url('",
    'fetch("', "fetch('", ";url=",
    # Scripts that load other scripts (JavaScript modules)
    'from"', "from'", 'from "', "from '", 'import"', "import'", 'import "', "import '", 'import("', "import('", "import(`",
]

HEAD = """\
load_module modules/ngx_http_js_module.so;
daemon off;
worker_processes 1;
pid /tmp/nginx.pid;
error_log /dev/stderr warn;

events {
    worker_connections 256;
}

http {
    include /etc/nginx/mime.types;
    default_type application/octet-stream;
    # The log only tells when an app sets a cookie: its name and its marks,
    # never its value. It is what explains a login that loops.
    map $upstream_http_set_cookie $sd_cookie {
        default '';
        "~*^(?<sd_cookie_name>[^=;]+)=[^;]*(?<sd_cookie_marks>(?:; *(?:path|domain|max-age|samesite|priority)=[^;,]*|; *expires=[a-z]{3}, [0-9a-z :-]*|; *(?:secure|httponly|partitioned))*)" "$sd_cookie_name$sd_cookie_marks";
    }
    log_format side_door '[side_door] $request_method $uri -> $status, cookie set: $sd_cookie (Home Assistant opened in $http_x_forwarded_proto)';
    access_log /dev/stdout side_door if=$sd_cookie;
    server_tokens off;
    client_body_temp_path /tmp/nginx_body;
    proxy_temp_path /tmp/nginx_proxy;
    js_import sd from %(njs)s;
    # The cookies an app gets: those of the browser, without the one of Home
    # Assistant (see njs/side_door.js)
    js_set $sd_app_cookie sd.appCookies;
    # Who may reach an app, and which tabs page an account gets
    js_set $sd_allowed sd.allowed;
    js_set $sd_tabs sd.tabsPage;

    map $http_upgrade $connection_upgrade {
        default upgrade;
        ''      close;
    }
    # The browser asks "has it changed?" with the ETag it kept. Only an ETag
    # of this version and configuration is passed on to the app (see MARK in
    # njs/side_door.js); otherwise the app answers in full.
    map $http_if_none_match $sd_if_none_match {
        default '';
        "~^(?:W/)?\\"%(mark)s-(?<sd_etag>[^\\"]*)\\"$" "\\"$sd_etag\\"";
    }
    # The path of Home Assistant ingress for this request: the standard header of
    # Home Assistant 2026.12 or later, else the older one (removed in 2027.12)
    map $http_x_forwarded_prefix $sd_prefix {
        default $http_x_forwarded_prefix;
        ''      $http_x_ingress_path;
    }
    # 1 when the browser reaches Home Assistant in plain HTTP
    map $http_x_forwarded_proto $sd_plain {
        default  0;
        http     1;
    }
    # The address of Home Assistant as the browser uses it (empty if unknown)
    map "$http_x_forwarded_proto:$http_x_forwarded_host" $sd_public {
        default '';
        "~^(?<sd_public_proto>https?):(?<sd_public_host>[^/ ]+)$" "$sd_public_proto://$sd_public_host";
    }
%(maps)s
    server {
        listen %(port)d;
        # Home Assistant ingress only
        allow 172.30.32.2;
        allow 127.0.0.1;
        deny all;
        root %(web)s;
        # A rewritten redirection stays a path: the browser keeps the address
        # it used to reach Home Assistant
        absolute_redirect off;
"""

NOT_SET = """\
        location / {
            default_type text/html;
            try_files /not_configured.html =404;
        }
    }
}
"""

SERVER = """\
        client_max_body_size %(max_body_mb)dm;
        error_page 502 503 504 /side_door_unreachable.html;
        # Refused by Side Door (an app that answers 403 itself is relayed as it is)
        error_page 403 /side_door_denied.html;

        location = /side_door_denied.html {
            internal;
            add_header Cache-Control no-store;
            try_files /denied.html =404;
        }

        location = /side_door_unreachable.html {
            internal;
            try_files /unreachable.html =502;
        }

        # The scripts of the option inject_script: the one of the pages (the
        # copy that holds the mark, see main) and the one of the workers
        location = /side_door_shim.js {
            root %(generated)s;
            add_header Cache-Control no-cache;
            try_files /shim.js =404;
        }
        location = /side_door_worker.js {
            add_header Cache-Control no-cache;
            try_files /worker.js =404;
        }
"""

SHELL_LOCATION = """\

        location = / {
            root %(shell_dir)s;
            add_header Cache-Control no-store;
            if ($sd_tabs = "") {
                return 403;
            }
            try_files /$sd_tabs =404;
        }
"""

# The settings of the row of tabs, saved by run.py (see serve_tabs). No app has
# the number 0: only the administrators are let in
TABS_LOCATION = """\

        location = /side_door_tabs {
            set $sd_app 0;
            if ($sd_allowed != "1") {
                return 403;
            }
            client_max_body_size 256k;
            proxy_ignore_headers X-Accel-Redirect;
            proxy_set_header Cookie "";
            proxy_pass http://unix:%(socket)s:/;
        }
"""

APP_LOCATION = """\

        location %(path)s {
            # Which app of njs/side_door.js this is
            set $sd_app %(n)d;
            # First of all: who may reach it
            if ($sd_allowed != "1") {
                return 403;
            }
            proxy_pass %(target)s;
            proxy_http_version 1.1;
            proxy_set_header Host %(host)s;
            # One header only tells the app the ingress path: with both, an app that
            # reads either would apply it twice
            proxy_set_header X-Forwarded-Prefix "";
            proxy_set_header X-Ingress-Path $sd_prefix;
            proxy_set_header Upgrade $http_upgrade;
            proxy_set_header Connection $connection_upgrade;
            # The target sees requests coming from its own address
            proxy_set_header Origin $sd_origin_%(n)d;
            proxy_set_header Referer $sd_referer_%(n)d;
%(forwarded)s            # Answers must come uncompressed to be rewritten
            proxy_set_header Accept-Encoding "";
            proxy_set_header If-None-Match $sd_if_none_match;
            proxy_set_header If-Modified-Since "";
            # An app may not make nginx answer with another of its places
            # (an app it is not shared with)
            proxy_ignore_headers X-Accel-Redirect;
            proxy_ssl_server_name on;
            proxy_connect_timeout 10s;
            proxy_read_timeout %(timeout)ds;
            proxy_send_timeout %(timeout)ds;
            proxy_buffering off;
            # The page is shown inside the Home Assistant panel
            proxy_hide_header X-Frame-Options;
            # These speak for a whole address, the one of Home Assistant here:
            # they would empty its storage (and log out), force HTTPS on it and
            # its subdomains, or move it to another server
            proxy_hide_header Clear-Site-Data;
            proxy_hide_header Strict-Transport-Security;
            proxy_hide_header Alt-Svc;
            js_header_filter sd.headers;
            js_body_filter sd.body buffer_type=buffer;
%(rewrite)s        }
"""

# An app asked without the "/" at the end. Left to nginx, it would redirect
# before asking who is looking, and so tell which apps exist
SLASH_LOCATION = """\

        location = /app/%(id)s {
            set $sd_app %(n)d;
            if ($sd_allowed != "1") {
                return 403;
            }
            return 301 $sd_prefix/app/%(id)s/$is_args$args;
        }
"""

# Any other address under "/app/": "not found" for an administrator, refused
# like an app of someone else for the others
NO_APP_LOCATION = """\

        location /app/ {
            set $sd_app 0;
            if ($sd_allowed != "1") {
                return 403;
            }
            return 404;
        }
"""

# A single app with a start page: the panel opens on that page
START_LOCATION = """\

        location = / {
            set $sd_app %(n)d;
            if ($sd_allowed != "1") {
                return 403;
            }
            return 302 $sd_prefix/%(start)s;
        }
"""

# What the app is told about the browser behind Home Assistant
FORWARDED = """\
            proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
"""
# Option hide_proxy: nothing. Some apps treat a relayed request as coming from
# outside and ask for a login they do not ask on the local network.
NOT_FORWARDED = """\
            proxy_set_header X-Forwarded-For "";
            proxy_set_header X-Forwarded-Host "";
            proxy_set_header X-Forwarded-Proto "";
            proxy_set_header X-Real-IP "";
            proxy_set_header Forwarded "";
            proxy_set_header Via "";
"""

MAPS = """\
    map $http_origin $sd_origin_%(n)d {
        ''      '';
        default %(origin)s;
    }
    map $http_referer $sd_referer_%(n)d {
        ''      '';
        default %(origin)s/;
    }
"""

SHELL = """\
<!doctype html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Side Door</title>
<style>
  html, body { height: 100%%; margin: 0; }
  body { display: flex; flex-direction: column; font-family: system-ui, sans-serif;
         background: #f4f6f8; color: #1c2733; }
  nav { display: flex; gap: .25rem; padding: 0 .5rem; overflow-x: auto; flex: none;
        background: #fff; border-bottom: 1px solid #d5dbe1; }
  nav button { font: inherit; color: inherit; background: none; border: 0; border-bottom: 3px solid transparent;
               padding: .6rem .9rem .45rem; cursor: pointer; white-space: nowrap; opacity: .7; }
  nav button:hover { opacity: 1; }
  nav button.on { opacity: 1; font-weight: 600; color: #1f6feb; border-bottom-color: #1f6feb; }
  nav button[hidden] { display: none; }
  nav .tabs { display: flex; gap: .25rem; flex: 1; }
  nav svg { width: 18px; height: 18px; fill: currentColor; vertical-align: -3px; }
  nav button.home { padding: .5rem .6rem; }
  nav button.info { padding: .5rem .6rem; }
  nav button.info.on { border-bottom-color: transparent; color: #1f6feb; }
  nav .badge { margin-left: .25rem; padding: 0 .4rem; border-radius: 9px; font-size: .75rem; background: #d29922;
               color: #fff; vertical-align: 2px; }
  main[hidden], #report[hidden], #settings[hidden] { display: none; }
  #report, #settings { flex: 1; overflow: auto; padding: .5rem 1rem 1.5rem; }
  #report h2 { margin: .6rem 0 .4rem; font-size: 1.15rem; }
  #report h3 { margin: 0 0 .5rem; font-size: 1rem; }
  #report p { margin: .4rem 0; max-width: 60rem; }
  #report .muted { opacity: .75; font-size: .85rem; }
  #report code { user-select: all; display: inline-block; margin-top: .2rem; }
  #report .app { max-width: 60rem; margin: .8rem 0; padding: .7rem 1rem; border-radius: 8px;
                 background: #fff; border: 1px solid #d5dbe1; }
  #report table { border-collapse: collapse; font-size: .9rem; }
  #report td { padding: .1rem 1.2rem .1rem 0; vertical-align: top; }
  #report td:first-child { min-width: 8rem; }
  #report .tip { margin: .6rem 0 .2rem; padding: .5rem .7rem; border-left: 3px solid #d29922;
                 background: rgba(210, 153, 34, .12); }
  nav button.cog { padding: .5rem .6rem; }
  nav button.cog.on { border-bottom-color: transparent; color: #1f6feb; }
  nav .folder svg:first-child { margin-right: .35rem; }
  nav .folder svg:last-child { margin-left: .1rem; }
  .logo { width: 18px; height: 18px; margin-right: .45rem; vertical-align: -4px; object-fit: contain; }
  nav .letter { display: none; width: 20px; height: 20px; border-radius: 5px; background: rgba(31, 111, 235, .16);
                font-size: .8rem; font-weight: 600; line-height: 20px; text-align: center; }
  body.plain nav .logo, body.plain .menu .logo { display: none; }
  @media (max-width: 600px) {
    body.short nav .word { display: none; }
    body.short nav .letter { display: inline-block; }
    body.short nav .logo { display: inline-block; width: 20px; height: 20px; margin-right: 0; }
    body.short nav .folder svg:first-child { width: 20px; height: 20px; margin-right: 0; }
    body.short nav { gap: 0; padding: 0 .2rem; }
    body.short nav .tabs { gap: 0; }
    body.short nav button { padding-left: .55rem; padding-right: .55rem; }
    body.short .menu .logo { display: inline-block; }
  }
  .shade { position: fixed; inset: 0; z-index: 7; }
  .menu { position: fixed; z-index: 8; min-width: 11rem; max-width: calc(100vw - 1rem); box-sizing: border-box;
          overflow: auto; padding: .35rem; border-radius: 12px; background: #fff; border: 1px solid #d5dbe1;
          box-shadow: 0 4px 16px rgba(0, 0, 0, .25); }
  .menu button { display: block; width: 100%%; font: inherit; color: inherit; background: none; border: 0;
                 border-radius: 8px; padding: .6rem .8rem; text-align: left; cursor: pointer; }
  .menu button:hover, .menu button:focus-visible { background: rgba(31, 111, 235, .12); }
  .menu button.on { font-weight: 600; color: #1f6feb; }
  .pick { left: 50%%; top: 8%%; transform: translateX(-50%%); width: min(23rem, calc(100vw - 1rem)); max-height: 70vh; padding: .8rem; }
  .pick input { width: 100%%; box-sizing: border-box; font: inherit; color: inherit; background: #f4f6f8;
                border: 1px solid #b4bec8; border-radius: 6px; padding: .45rem .6rem; }
  .pick .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(44px, 1fr)); gap: .2rem; margin-top: .6rem; }
  .pick .grid button { width: auto; height: 44px; padding: 0; text-align: center; }
  .pick svg { width: 24px; height: 24px; fill: currentColor; vertical-align: middle; }
  .pick p { margin: .8rem 0 .2rem; text-align: center; }
  #settings button.mark { border-color: #b4bec8; }
  #settings h2 { margin: 1rem 0 .4rem; font-size: 1rem; }
  #settings .card { max-width: 44rem; padding: .2rem 1rem .8rem; border-radius: 12px; background: #fff;
                    border: 1px solid #d5dbe1; }
  #settings .line { display: flex; flex-wrap: wrap; align-items: center; gap: .6rem; padding: .55rem 0; border-bottom: 1px solid #d5dbe1; }
  #settings .card > .line:last-child { border-bottom: 0; }
  #settings .grow { flex: 1; min-width: 0; overflow-wrap: anywhere; }
  #settings small { display: block; opacity: .75; }
  #settings svg { width: 20px; height: 20px; fill: currentColor; vertical-align: -5px; flex: none; }
  #settings .logo { margin-right: 0; flex: none; }
  #settings .list .line { position: relative; padding-left: 0; }
  #settings .list .line.in { padding-left: 2.4rem; }
  #settings .list .off .grow { opacity: .5; text-decoration: line-through; }
  #settings .list .off .logo, #settings .list .off > svg { opacity: .5; }
  #settings .links { order: 10; flex: 1 0 100%%; box-sizing: border-box; padding: .5rem .7rem; border-radius: 8px;
                     background: rgba(31, 111, 235, .08); font-size: .9rem; }
  #settings .links div { display: flex; align-items: center; gap: .5rem; margin-top: .4rem; }
  #settings .links span { flex: none; width: 8rem; }
  #settings .links input { flex: 1; }
  #settings .list .held { background: rgba(31, 111, 235, .14); }
  #settings .before::before, #settings .after::after { content: ""; position: absolute; left: 0; right: 0; height: 2px;
                     background: #1f6feb; }
  #settings .in.before::before, #settings .in.after::after, #settings .into.after::after { left: 2.4rem; }
  #settings .before::before { top: -1px; }
  #settings .after::after { bottom: -1px; }
  #settings button.grip { flex: none; cursor: grab; touch-action: none; user-select: none; -webkit-user-select: none; opacity: .75; }
  #settings .held .grip { cursor: grabbing; }
  #settings input[type=text], #settings select { font: inherit; color: inherit; background: #f4f6f8; min-width: 0;
                     border: 1px solid #b4bec8; border-radius: 6px; padding: .45rem .6rem; }
  #settings select { width: 13rem; max-width: 45%%; }
  #settings input[type=checkbox] { width: 1.3rem; height: 1.3rem; flex: none; }
  #settings button { font: inherit; color: inherit; background: none; border: 1px solid transparent; border-radius: 6px;
                     padding: .4rem .5rem; cursor: pointer; }
  #settings button:hover { background: rgba(31, 111, 235, .12); }
  #settings button.add { border-color: #b4bec8; padding: .45rem .9rem; }
  #settings .new { display: flex; gap: .6rem; margin-top: .8rem; }
  #settings .error { min-height: 1.2rem; margin: .4rem 0 0; font-size: .9rem; color: #c62f2f; }
  #settings .end { position: sticky; bottom: -1.5rem; display: flex; align-items: center; justify-content: flex-end; gap: 1rem;
                   max-width: 46rem; box-sizing: border-box; padding: .8rem 0; background: #f4f6f8; }
  #settings .end .error { margin: 0; }
  @media (max-width: 480px) {
    #settings .card { padding-left: .5rem; padding-right: .5rem; }
    #settings .list .line { gap: .4rem; }
    #settings .list .line.in { padding-left: 1.2rem; }
    #settings .in.before::before, #settings .in.after::after, #settings .into.after::after { left: 1.2rem; }
    #settings select { order: 9; width: auto; max-width: none; flex: 1 0 calc(100%% - 2.5rem); margin-left: 2.5rem; }
    #settings .links div { flex-wrap: wrap; }
    #settings .links span { width: 100%%; }
  }
  #settings button.save { padding: .5rem 1.3rem; background: #1f6feb; color: #fff; font-weight: 600; }
  #settings button.save:hover { background: #1a5fcc; }
  #settings button.save:disabled { opacity: .6; cursor: default; }
  main { flex: 1; position: relative; }
  iframe { position: absolute; inset: 0; width: 100%%; height: 100%%; border: 0; background: #fff; }
  iframe[hidden] { display: none; }
  .none { padding: 2rem; text-align: center; opacity: .8; }
  .outside { position: absolute; inset: 0; display: flex; flex-direction: column; align-items: center; justify-content: center;
             gap: .3rem; padding: 3rem 1rem; box-sizing: border-box; text-align: center; background: #f4f6f8; }
  .outside[hidden] { display: none; }
  .outside span { opacity: .75; overflow-wrap: anywhere; }
  .outside button { font: inherit; cursor: pointer; border: 0; border-radius: 6px; }
  .outside .open { margin-top: 1rem; padding: .5rem 1.3rem; background: #1f6feb; color: #fff; font-weight: 600; }
  .outside .open:hover { background: #1a5fcc; }
  .outside .close { position: absolute; top: .6rem; right: .6rem; padding: .5rem; line-height: 0; background: none;
                    color: inherit; opacity: .7; }
  .outside .close:hover, .outside .close:focus-visible { opacity: 1; background: rgba(31, 111, 235, .12); }
  .outside svg { width: 20px; height: 20px; fill: currentColor; }
  @media (prefers-color-scheme: dark) {
    body, .outside { background: #111a22; color: #e3e8ee; }
    nav { background: #1c2733; border-bottom-color: #2b3947; }
    nav button.on { color: #6ea8ff; border-bottom-color: #6ea8ff; }
    #report .app, #settings .card, .menu { background: #1c2733; border-color: #2b3947; }
    .menu button.on { color: #6ea8ff; }
    #settings .line { border-color: #2b3947; }
    #settings input[type=text], #settings select { background: #111a22; border-color: #44566a; }
    #settings button.add, #settings button.mark { border-color: #44566a; }
    .pick input { background: #111a22; border-color: #44566a; }
    #settings .error { color: #ff8a8a; }
    #settings .end { background: #111a22; }
    #settings { color-scheme: dark; }
  }
</style>
</head>
<body>
<nav><button type="button" class="home"
  title="Back to Home Assistant / Retour à Home Assistant"></button><div class="tabs">%(tabs)s</div><button type="button" class="info"%(noinfo)s
  title="Detected settings / Réglages détectés">%(badge)s</button><button type="button" class="cog"></button></nav>
<main></main>
<section id="report" hidden>
%(report)s
</section>
<section id="settings" hidden></section>
<script>
  // One frame per app, created the first time its tab is opened: an app keeps
  // its page when you come back to it.
  const tabs = [...document.querySelectorAll("nav .tabs button")];
  const main = document.querySelector("main");
  const frames = {};
  tabs.forEach((t) => { t.dataset.name = t.textContent.trim(); });
  // Folders and icons, set by an administrator for everyone:
  // { icons, small: icons alone on a small screen, folders: [name],
  //   marks: { <name of a folder>: <drawing of its icon> },
  //   apps: { <id>: <name of its folder> }, order: ["folder:<name>" or "app:<id>"] }
  let settings = %(settings)s;
  function folderIn(from, id) { return Object.hasOwn(from.apps, id) ? from.apps[id] : ""; }
  function folderOf(id) { return folderIn(settings, id); }
  function markOf(from, name) { return Object.hasOwn(from.marks, name) ? from.marks[name] : FOLDER; }
  // The folders and the apps in their order, each folder followed by its apps.
  // What has no place yet comes last, the folders first
  function lines(from) {
    const rank = (key) => from.order.includes(key) ? from.order.indexOf(key) : from.order.length;
    const sorted = (keys) => keys.sort((a, b) => rank(a) - rank(b));
    const inside = (name) => sorted(tabs.filter((t) => folderIn(from, t.dataset.app) === name).map((t) => "app:" + t.dataset.app));
    return sorted(from.folders.map((name) => "folder:" + name).concat(inside("")))
      .flatMap((key) => key.startsWith("folder:") ? [key].concat(inside(key.slice(7))) : [key]);
  }
  // The language of Home Assistant, else the one of the browser
  function french() {
    let language = navigator.language;
    try { language = window.parent.document.querySelector("home-assistant").hass.language || language; } catch (error) { /* not the same site */ }
    return /^fr/i.test(language || "");
  }
  function say(en, fr) { return french() ? fr : en; }
  function find(key) {
    key = (key || "").trim().toLowerCase();
    return tabs.find((t) => t.dataset.app === key || t.dataset.name.toLowerCase() === key);
  }
  // Apps hidden with the eye: a choice of this browser, kept in it
  const EYE = "M12,9A3,3 0 0,0 9,12A3,3 0 0,0 12,15A3,3 0 0,0 15,12A3,3 0 0,0 12,9M12,17A5,5 0 0,1 7,12A5,5 0 0,1 "
    + "12,7A5,5 0 0,1 17,12A5,5 0 0,1 12,17M12,4.5C7,4.5 2.73,7.61 1,12C2.73,16.39 7,19.5 12,19.5C17,19.5 21.27,16.39 "
    + "23,12C21.27,7.61 17,4.5 12,4.5Z";
  const EYE_OFF = "M11.83,9L15,12.16C15,12.11 15,12.05 15,12A3,3 0 0,0 12,9C11.94,9 11.89,9 11.83,9M7.53,9.8L9.08,11.35"
    + "C9.03,11.56 9,11.77 9,12A3,3 0 0,0 12,15C12.22,15 12.44,14.97 12.65,14.92L14.2,16.47C13.53,16.8 12.79,17 12,17"
    + "A5,5 0 0,1 7,12C7,11.21 7.2,10.47 7.53,9.8M2,4.27L4.28,6.55L4.73,7C3.08,8.3 1.78,10 1,12C2.73,16.39 7,19.5 12,19.5"
    + "C13.55,19.5 15.03,19.2 16.38,18.66L16.81,19.08L19.73,22L21,20.73L3.27,3M12,7A5,5 0 0,1 17,12C17,12.64 16.87,13.26 "
    + "16.64,13.82L19.57,16.75C21.07,15.5 22.27,13.86 23,12C21.27,7.61 17,4.5 12,4.5C10.6,4.5 9.26,4.75 8,5.2L10.17,7.35"
    + "C10.74,7.13 11.35,7 12,7Z";
  const LINK = "M10.59,13.41C11,13.8 11,14.44 10.59,14.83C10.2,15.22 9.56,15.22 9.17,14.83C7.22,12.88 7.22,9.71 "
    + "9.17,7.76L12.71,4.22C14.66,2.27 17.83,2.27 19.78,4.22C21.73,6.17 21.73,9.34 19.78,11.29L18.29,12.78C18.3,11.96 "
    + "18.17,11.14 17.89,10.36L18.36,9.88C19.54,8.71 19.54,6.81 18.36,5.64C17.19,4.46 15.29,4.46 14.12,5.64L10.59,9.17"
    + "C9.41,10.34 9.41,12.24 10.59,13.41M13.41,9.17C13.8,8.78 14.44,8.78 14.83,9.17C16.78,11.12 16.78,14.29 14.83,16.24"
    + "L11.29,19.78C9.34,21.73 6.17,21.73 4.22,19.78C2.27,17.83 2.27,14.66 4.22,12.71L5.71,11.22C5.7,12.04 5.83,12.86 "
    + "6.11,13.65L5.64,14.12C4.46,15.29 4.46,17.19 5.64,18.36C6.81,19.54 8.71,19.54 9.88,18.36L13.41,14.83C14.59,13.66 "
    + "14.59,11.76 13.41,10.59C13,10.2 13,9.56 13.41,9.17Z";
  // The path a dashboard button needs to open an app ("Navigate" action):
  // the address of this panel in Home Assistant, then "?app=" and the app.
  // When Home Assistant has the "/app/<add-on>" page, that address is given:
  // it works whether or not the add-on is shown in the sidebar, while the
  // sidebar address ("/<add-on>") disappears with the sidebar entry.
  function linkOf(id) {
    let panel = "/";
    try {
      panel = window.parent.location.pathname.replace(/[/]+$/, "");
      const ha = window.parent.document.querySelector("home-assistant");
      const addon = panel.split("/").pop();
      if (ha && ha.hass && ha.hass.panels && ha.hass.panels.app && addon) panel = "/app/" + addon;
    } catch (error) { /* not the same site */ }
    return panel + "?app=" + id;
  }
  // Copied when the browser lets it (on plain HTTP it may not): the field
  // stays selected, ready to be copied by hand
  function copyField(field, button) {
    field.focus();
    field.select();
    let copied = false;
    try { copied = document.execCommand("copy"); } catch (error) { /* not allowed */ }
    button.textContent = copied ? say("Copied", "Copié") : "Ctrl+C";
  }
  // The two links of an app: with the row of tabs, or the app alone
  function linksOf(id) {
    const box = part("div", "links", say("Link for a dashboard button", "Lien pour un bouton de tableau de bord"));
    const base = linkOf(id);
    [[say("With the tabs", "Avec les onglets"), base], [say("Alone", "Seule"), base + "&only=1"]].forEach(([label, link], n) => {
      const row = part("div");
      const field = part("input");
      field.type = "text";
      field.readOnly = true;
      field.value = link;
      field.dataset.key = "link" + n;
      field.setAttribute("aria-label", label);
      field.addEventListener("focus", () => field.select());
      const button = part("button", "add", say("Copy", "Copier"));
      button.type = "button";
      button.dataset.key = "copy" + n;
      button.addEventListener("click", () => copyField(field, button));
      row.append(part("span", "", label), field, button);
      box.append(row);
    });
    return box;
  }
  function icon(path) {
    return '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="' + path + '"/></svg>';
  }
  // Back to Home Assistant in one click: its home page, the one of the account
  // first (as Home Assistant itself chooses it), without loading it again
  const HOME = "M10,20V14H14V20H19V12H22L12,3L2,12H5V20H10Z";
  const home = document.querySelector("nav button.home");
  home.innerHTML = icon(HOME);
  function leave(ha) {
    try {
      const hass = ha.document.querySelector("home-assistant").hass;
      let old = null;
      try { old = JSON.parse(ha.localStorage.getItem("defaultPanel")); } catch (error) { /* none */ }
      const page = [(hass.userData || {}).default_panel, (hass.systemData || {}).default_panel, old, "home"]
        .find((panel) => panel && hass.panels[panel]);
      if (page) {
        ha.history.pushState(null, "", "/" + page);
        ha.dispatchEvent(new ha.CustomEvent("location-changed", { detail: { replace: false } }));
        return;
      }
    } catch (error) { /* Home Assistant is not as expected: its address is opened */ }
    ha.location.assign("/");
  }
  home.addEventListener("click", () => leave(window.parent));
  // The settings report: it takes the place of the apps, which stay loaded
  const INFO = "M11,9H13V7H11M12,20C7.59,20 4,16.41 4,12C4,7.59 7.59,4 12,4C16.41,4 20,7.59 20,12C20,16.41 16.41,20 12,20"
    + "M12,2A10,10 0 0,0 2,12A10,10 0 0,0 12,22A10,10 0 0,0 22,12A10,10 0 0,0 12,2M11,17H13V11H11V17Z";
  const info = document.querySelector("nav button.info");
  const report = document.querySelector("#report");
  info.insertAdjacentHTML("afterbegin", icon(INFO));
  const COG = "M12,15.5A3.5,3.5 0 0,1 8.5,12A3.5,3.5 0 0,1 12,8.5A3.5,3.5 0 0,1 15.5,12A3.5,3.5 0 0,1 12,15.5M19.43,12.97"
    + "C19.47,12.65 19.5,12.33 19.5,12C19.5,11.67 19.47,11.34 19.43,11L21.54,9.37C21.73,9.22 21.78,8.95 21.66,8.73L19.66,5.27"
    + "C19.54,5.05 19.27,4.96 19.05,5.05L16.56,6.05C16.04,5.66 15.5,5.32 14.87,5.07L14.5,2.42C14.46,2.18 14.25,2 14,2H10"
    + "C9.75,2 9.54,2.18 9.5,2.42L9.13,5.07C8.5,5.32 7.96,5.66 7.44,6.05L4.95,5.05C4.73,4.96 4.46,5.05 4.34,5.27L2.34,8.73"
    + "C2.21,8.95 2.27,9.22 2.46,9.37L4.57,11C4.53,11.34 4.5,11.67 4.5,12C4.5,12.33 4.53,12.65 4.57,12.97L2.46,14.63"
    + "C2.27,14.78 2.21,15.05 2.34,15.27L4.34,18.73C4.46,18.95 4.73,19.03 4.95,18.95L7.44,17.94C7.96,18.34 8.5,18.68 "
    + "9.13,18.93L9.5,21.58C9.54,21.82 9.75,22 10,22H14C14.25,22 14.46,21.82 14.5,21.58L14.87,18.93C15.5,18.67 16.04,18.34 "
    + "16.56,17.94L19.05,18.95C19.27,19.03 19.54,18.95 19.66,18.73L21.66,15.27C21.78,15.05 21.73,14.78 21.54,14.63L19.43,12.97Z";
  const FOLDER = "M10,4H4C2.89,4 2,4.89 2,6V18A2,2 0 0,0 4,20H20A2,2 0 0,0 22,18V8C22,6.89 21.1,6 20,6H12L10,4Z";
  const DOWN = "M7.41,8.58L12,13.17L16.59,8.58L18,10L12,16L6,10L7.41,8.58Z";
  const PENCIL = "M20.71,7.04C21.1,6.65 21.1,6 20.71,5.63L18.37,3.29C18,2.9 17.35,2.9 16.96,3.29L15.12,5.12L18.87,8.87"
    + "M3,17.25V21H6.75L17.81,9.93L14.06,6.18L3,17.25Z";
  const TRASH = "M19,4H15.5L14.5,3H9.5L8.5,4H5V6H19M6,19A2,2 0 0,0 8,21H16A2,2 0 0,0 18,19V7H6V19Z";
  const CHECK = "M21,7L9,19L3.5,13.5L4.91,12.09L9,16.17L19.59,5.59L21,7Z";
  const cog = document.querySelector("nav button.cog");
  const board = document.querySelector("#settings");
  cog.innerHTML = icon(COG);
  cog.title = say("Settings", "Réglages");
  // The other accounts have the report hidden, and the settings of this browser alone
  const admin = !info.hidden;
  // The report or the settings take the place of the apps, which stay loaded
  function showView(view) {
    report.hidden = view !== report;
    board.hidden = view !== board;
    main.hidden = !!view;
    info.classList.toggle("on", view === report);
    cog.classList.toggle("on", view === board);
    if (view === board) drawSettings();
  }
  info.addEventListener("click", () => showView(report.hidden ? report : null));
  cog.addEventListener("click", () => showView(board.hidden ? board : null));
  let hiddenApps = [];
  try { hiddenApps = JSON.parse(localStorage.getItem("side_door_hidden") || "[]"); } catch (error) { /* none */ }
  let current = null;
  function isHidden(id) { return hiddenApps.includes(id); }
  function saveHidden() {
    try { localStorage.setItem("side_door_hidden", JSON.stringify(hiddenApps)); } catch (error) { /* private window */ }
  }
  // "?app=<name>" in the address of the panel: a dashboard button opens a given app
  function param(name) {
    for (const place of [window.parent, window]) {
      try {
        const value = new URLSearchParams(place.location.search).get(name);
        if (value) return value;
      } catch (error) { /* not the same site */ }
    }
    return null;
  }
  function asked() { return param("app"); }
  // "&only=1" with "?app=": the app alone, without the row of tabs
  function alone() { return !!find(asked()) && /^(1|true|yes)$/i.test(param("only") || ""); }
  function placeRow() {
    document.querySelector("nav").style.display = tabs.length < 2 || alone() ? "none" : "";
  }
  // Icon of an app: the one its page declares, else its favicon.ico. Read by the
  // browser through Side Door, as the account that looks, and kept a week
  const WEEK = 7 * 24 * 3600 * 1000;
  let icons = {};
  try { icons = JSON.parse(localStorage.getItem("side_door_icons") || "{}") || {}; } catch (error) { /* none */ }
  const asking = {};
  function keepIcon(id, src) {
    const old = icons[id] || {};
    icons[id] = { src: src, at: Date.now() };
    // An icon written in the page itself may be too long to be kept
    const kept = {};
    for (const key in icons) if (icons[key].src.length < 20000) kept[key] = icons[key];
    try { localStorage.setItem("side_door_icons", JSON.stringify(kept)); } catch (error) { /* private window */ }
    if (old.src === src) return;
    // An open menu, or a name being written, is left alone
    if (menu) late = true;
    else redraw();
  }
  // Addresses are kept from the path of the app on: nothing outside it is asked
  function iconIn(page, address, id) {
    const home = new URL("app/" + id + "/", location.href);
    let from = address;
    const base = page.querySelector("base[href]");
    try { if (base) from = new URL(base.getAttribute("href"), address).href; } catch (error) { /* not an address */ }
    const found = [...page.querySelectorAll("link[rel][href]")].map((link) => {
      const rel = link.rel.toLowerCase().split(" ");
      const href = link.getAttribute("href");
      const size = parseInt(link.getAttribute("sizes"), 10) || 0;
      let rank = rel.includes("icon") ? (/[.]svg|image[/]svg/i.test(href + link.type) ? 3 : size >= 32 ? 2 : 1) : 0;
      if (!rank && rel.includes("apple-touch-icon")) rank = 1.5;
      let src = "";
      try {
        const full = new URL(href, from);
        if (full.protocol === "data:") src = /^data:image[/]/i.test(href) ? href : "";
        else if (full.origin === home.origin && full.pathname.startsWith(home.pathname)) src = full.href.slice(home.href.length);
      } catch (error) { /* not an address */ }
      return { rank: src ? rank : 0, src: src };
    }).filter((each) => each.rank).sort((a, b) => b.rank - a.rank);
    return found.length ? found[0].src : "favicon.ico";
  }
  async function learnIcon(id) {
    const known = icons[id];
    // No icon found: looked for again at each opening of the panel
    if (asking[id] || (known && known.src && Date.now() - known.at < WEEK)) return;
    asking[id] = true;
    let src = "";
    try {
      const answer = await fetch("app/" + id + "/" + (find(id).dataset.start || ""), { headers: { Accept: "text/html" } });
      // A page refused (a login) may still name its icon, else favicon.ico is tried
      if (answer.status < 500) src = iconIn(new DOMParser().parseFromString(await answer.text(), "text/html"), answer.url, id);
    } catch (error) { /* the app does not answer, or its login is on another site */ }
    keepIcon(id, src);
  }
  function addLogo(to, id) {
    if (!settings.icons && !settings.small) return;
    const src = (icons[id] || {}).src;
    if (!src) return;
    const image = document.createElement("img");
    image.className = "logo";
    image.alt = "";
    // Not an image after all (many apps answer with their page): no icon
    image.addEventListener("error", () => { if ((icons[id] || {}).src === src) keepIcon(id, ""); });
    image.src = /^data:/i.test(src) ? src : "app/" + id + "/" + src;
    to.append(image);
  }
  // A folder of the row: its apps are in a menu under its button
  const row = document.querySelector("nav .tabs");
  let menu = null;
  let late = false;
  function redraw() {
    late = false;
    draw();
    // Nor is a list in use, or a line being moved
    const used = document.activeElement;
    if (!renamed && !drag && !(used && used.tagName === "SELECT" && board.contains(used))) drawSettings();
  }
  function closeMenu() {
    if (!menu) return;
    menu.shade.remove();
    menu.box.remove();
    menu.button.setAttribute("aria-expanded", "false");
    menu = null;
    if (late) redraw();
  }
  function openMenu(button, inside) {
    closeMenu();
    const shade = document.createElement("div");
    shade.className = "shade";
    shade.addEventListener("click", closeMenu);
    const box = document.createElement("div");
    box.className = "menu";
    inside.forEach((tab) => {
      const item = document.createElement("button");
      item.type = "button";
      item.classList.toggle("on", tab.dataset.app === current);
      addLogo(item, tab.dataset.app);
      item.append(tab.dataset.name);
      item.addEventListener("click", () => { closeMenu(); show(tab.dataset.app); });
      box.append(item);
    });
    document.body.append(shade, box);
    const place = button.getBoundingClientRect();
    box.style.top = place.bottom + 4 + "px";
    box.style.maxHeight = "calc(100vh - " + (place.bottom + 12) + "px)";
    box.style.left = Math.max(8, Math.min(place.left, window.innerWidth - box.offsetWidth - 8)) + "px";
    button.setAttribute("aria-expanded", "true");
    menu = { shade: shade, box: box, button: button };
    box.querySelector("button").focus();
  }
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || !menu) return;
    const button = menu.button;
    closeMenu();
    button.focus();
  });
  // The keyboard of a phone changes the size of the page: the choice of an icon stays
  window.addEventListener("resize", () => { if (menu && !menu.stays) closeMenu(); });
  function drawFolders() {
    closeMenu();
    row.querySelectorAll(".folder").forEach((each) => each.remove());
    const buttons = {};
    const all = lines(settings);
    const inOrder = all.map((key) => tabs.find((t) => "app:" + t.dataset.app === key)).filter(Boolean);
    settings.folders.forEach((name) => {
      const inside = inOrder.filter((t) => folderOf(t.dataset.app) === name && (!isHidden(t.dataset.app) || t.dataset.app === current));
      if (!inside.length) return;
      const open = inside.find((t) => t.dataset.app === current);
      const button = document.createElement("button");
      button.type = "button";
      button.className = "folder";
      button.classList.toggle("on", !!open);
      button.setAttribute("aria-expanded", "false");
      button.insertAdjacentHTML("beforeend", icon(markOf(settings, name)));
      const word = document.createElement("span");
      word.className = "word";
      word.append(name + (open ? say(": ", " : ") + open.dataset.name : ""));
      button.setAttribute("aria-label", name + (open ? say(": ", " : ") + open.dataset.name : ""));
      button.append(word);
      button.insertAdjacentHTML("beforeend", icon(DOWN));
      button.addEventListener("click", () => openMenu(button, inside));
      buttons["folder:" + name] = button;
    });
    const wanted = all.map((key) => buttons[key] || inOrder.find((t) => "app:" + t.dataset.app === key)).filter(Boolean);
    // Only what is not at its place is moved: a tab in use keeps the focus
    wanted.forEach((each, n) => { if (row.children[n] !== each) row.insertBefore(each, row.children[n] || null); });
  }
  // The settings page: the changes wait in "draft" (for everyone, administrators)
  // and "draftHidden" (this browser) until Save, which goes back to the apps
  let draft = settings;
  let draftHidden = hiddenApps;
  let linked = "";
  let saving = false;
  let renamed = null;
  let problem = "";
  function change(what) {
    draft = Object.assign({}, draft, what);
    problem = "";
    drawSettings();
  }
  async function save() {
    if (saving) return;
    saving = true;
    problem = "";
    const next = draft, nextHidden = draftHidden;
    drawSettings();
    try {
      if (admin && next !== settings) {
        const answer = await fetch("side_door_tabs", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify(next) });
        if (!answer.ok) throw new Error(answer.status);
        settings = next;
      }
      linked = "";
    } catch (error) {
      problem = say("Settings not saved.", "Réglages non enregistrés.");
    }
    saving = false;
    const stay = problem || draft !== next || draftHidden !== nextHidden;
    if (!problem) applyHidden(nextHidden, stay);
    draw();
    if (stay) drawSettings();
    else if (!board.hidden) showView(null);
  }
  function clash(name, own) {
    const same = (each) => each !== own && each.toLowerCase() === name.toLowerCase();
    return !name ? say("Folder name missing.", "Nom du dossier manquant.")
      : draft.folders.some(same) ? say("This folder already exists.", "Ce dossier existe déjà.") : "";
  }
  function part(tag, name, text) {
    const made = document.createElement(tag);
    if (name) made.className = name;
    if (text) made.textContent = text;
    return made;
  }
  function tool(path, label, key, action) {
    const made = part("button");
    made.type = "button";
    made.innerHTML = icon(path);
    made.title = label;
    made.setAttribute("aria-label", label);
    made.dataset.key = key;
    made.addEventListener("click", action);
    return made;
  }
  function nameField(value, key) {
    const made = part("input", "grow");
    made.type = "text";
    made.maxLength = 40;
    made.value = value;
    made.dataset.key = key;
    made.setAttribute("aria-label", say("Folder name", "Nom du dossier"));
    return made;
  }
  const APP = "M21,2H3C1.9,2 1,2.9 1,4V20C1,21.1 1.9,22 3,22H21C22.1,22 23,21.1 23,20V4C23,2.9 22.1,2 21,2M21,20H3V6H21V20Z";
  const GRIP = "M21,11H3V9H21V11M21,13H3V15H21V13Z";
  // Puts a folder or an app next to another line; an app goes in "folder", or out of any
  function place(key, spot) {
    const what = { order: lines(draft).filter((each) => each !== key) };
    what.order.splice(what.order.indexOf(spot.near) + (spot.after ? 1 : 0), 0, key);
    if (key.startsWith("app:")) {
      what.apps = Object.assign({}, draft.apps);
      delete what.apps[key.slice(4)];
      if (spot.folder) what.apps[key.slice(4)] = spot.folder;
    }
    change(what);
    // The handle, never the list: on iOS a list that gets the focus opens by itself
    const grip = [...board.querySelectorAll("[data-key]")].find((each) => each.dataset.key === "grip" + key);
    if (grip) grip.focus();
  }
  // The last place of a folder, or of the row
  function lastPlace(folder, key) {
    const near = lines(draft).filter((each) => each !== key && (each === "folder:" + folder || parentOf(each) === (folder && "folder:" + folder))).pop();
    return near && { near: near, after: true, folder: folder };
  }
  function parentOf(key) {
    const name = key.startsWith("app:") ? folderIn(draft, key.slice(4)) : "";
    return name && "folder:" + name;
  }
  // One step up or down among the lines of the same level
  function step(key, way) {
    const same = lines(draft).filter((each) => parentOf(each) === parentOf(key));
    const near = same[same.indexOf(key) + way];
    if (near) place(key, { near: near, after: way > 0, folder: parentOf(key).slice(7) });
  }
  // The icons of Home Assistant, read from it: their names with words to find
  // them, and their drawings in parts, each part from a name on
  const MDI = "/static/mdi/";
  const COMMON = ("home briefcase server lan router-wireless cloud printer camera television movie music gamepad-variant "
    + "book-open-variant image chart-line cash wrench lightbulb flash thermometer car heart star shield-home account-group cart "
    + "silverware-fork-knife calendar email file-document download").split(" ");
  const read = {};
  function readFile(name) {
    if (!read[name]) {
      read[name] = fetch(MDI + name + ".json").then((answer) => {
        if (!answer.ok) throw new Error(answer.status);
        return answer.json();
      });
      // Not read: asked again the next time
      read[name].catch(() => { delete read[name]; });
    }
    return read[name];
  }
  async function drawingOf(name) {
    const parts = (await readFile("iconMetadata")).parts;
    const later = parts.findIndex((each) => each.start !== undefined && name < each.start);
    return (await readFile(parts[(later < 0 ? parts.length : later) - 1].file))[name];
  }
  // The names that start with the text first, then those that have it, then the other words
  async function findIcons(text) {
    text = text.trim().toLowerCase().replace(/^mdi:/, "").replace(/\\s+/g, "-");
    if (!text) return COMMON;
    const rank = (each) => each.name.startsWith(text) ? 0 : each.name.includes(text) ? 1
      : each.keywords.some((word) => word.replace(/\\s+/g, "-").includes(text)) ? 2 : 3;
    return (await readFile("iconList")).map((each) => [rank(each), each.name]).filter((each) => each[0] < 3)
      .sort((a, b) => a[0] - b[0]).slice(0, 60).map((each) => each[1]);
  }
  function setMark(name, path) {
    const marks = Object.fromEntries(Object.entries(draft.marks).filter(([each]) => each !== name));
    change({ marks: path ? { ...marks, [name]: path } : marks });
  }
  function openIcons(button, name) {
    closeMenu();
    const shade = part("div", "shade");
    shade.addEventListener("click", closeMenu);
    const box = part("div", "menu pick");
    const label = say("Icon of the folder ", "Icône du dossier ") + name;
    box.setAttribute("role", "dialog");
    box.setAttribute("aria-label", label);
    const field = part("input");
    field.type = "text";
    field.placeholder = say("Name of the icon", "Nom de l'icône, en anglais");
    field.setAttribute("aria-label", field.placeholder);
    const grid = part("div", "grid");
    const note = part("p");
    note.setAttribute("role", "status");
    let turn = 0;
    const list = async () => {
      const mine = ++turn;
      let found = [], problem = "";
      try {
        const names = await findIcons(field.value);
        if (mine !== turn) return;
        found = await Promise.all(names.map(async (each) => [each, await drawingOf(each)]));
      } catch (error) {
        problem = say("Icons not available.", "Icônes indisponibles.");
      }
      // Another text was written meanwhile
      if (mine !== turn) return;
      grid.textContent = "";
      const add = (each, path, kept) => {
        const made = tool(path, each, "icon-" + each, () => { closeMenu(); setMark(name, kept); });
        made.classList.toggle("on", path === markOf(draft, name));
        grid.append(made);
      };
      if (!field.value.trim()) add("folder", FOLDER, "");
      found.filter((each) => each[1]).forEach(([each, path]) => add(each, path, path));
      note.textContent = problem || (grid.children.length ? "" : say("No icon found.", "Aucune icône trouvée."));
    };
    field.addEventListener("input", list);
    box.append(field, grid, note);
    document.body.append(shade, box);
    menu = { shade: shade, box: box, button: button, stays: true };
    field.focus();
    list();
  }
  // A line held by its handle: where it goes if it is let go at this height
  let drag = null;
  function aim(key, y) {
    const all = [...drag.list.children];
    const top = (line) => line.getBoundingClientRect().top, bottom = (line) => line.getBoundingClientRect().bottom;
    if (y > bottom(all[all.length - 1])) {
      const spot = lastPlace("", key);
      return spot && Object.assign(spot, { mark: all[all.length - 1] });
    }
    const line = all.find((each) => y < bottom(each)) || all[0];
    const parent = parentOf(line.dataset.line);
    if (key.startsWith("folder:")) {
      const near = parent || line.dataset.line;
      if (near === key) return null;
      const block = all.filter((each) => each.dataset.line === near || parentOf(each.dataset.line) === near);
      const after = y > (top(block[0]) + bottom(block[block.length - 1])) / 2;
      return { near: near, after: after, folder: "", mark: block[after ? block.length - 1 : 0] };
    }
    if (line.dataset.line === key) return null;
    const after = y > (top(line) + bottom(line)) / 2;
    const into = after && line.dataset.line.startsWith("folder:");
    return { near: line.dataset.line, after: after, folder: (into ? line.dataset.line : parent).slice(7), mark: line, into: into };
  }
  function unmark() { [...drag.list.children].forEach((each) => each.classList.remove("before", "after", "into")); }
  function pull() {
    if (!drag) return;
    if (drag.moved) {
      const edge = board.getBoundingClientRect();
      if (drag.y < edge.top + 50) board.scrollTop -= 8;
      else if (drag.y > edge.bottom - 100) board.scrollTop += 8;
      const spot = aim(drag.key, drag.y);
      unmark();
      if (spot) spot.mark.classList.add(spot.after ? "after" : "before");
      if (spot && spot.into) spot.mark.classList.add("into");
    }
    requestAnimationFrame(pull);
  }
  function letGo(done) {
    if (!drag) return;
    const spot = done && drag.moved && aim(drag.key, drag.y);
    const key = drag.key;
    unmark();
    drag.line.classList.remove("held");
    drag = null;
    if (spot) place(key, spot);
  }
  function handle(line, list, key, name) {
    const made = tool(GRIP, say("Move", "Déplacer") + " " + name, "grip" + key, () => {});
    made.className = "grip";
    made.addEventListener("pointerdown", (event) => {
      if (event.button || drag) return;
      made.setPointerCapture(event.pointerId);
      drag = { key: key, line: line, list: list, from: event.clientY, y: event.clientY, moved: false };
      line.classList.add("held");
      pull();
    });
    made.addEventListener("pointermove", (event) => {
      if (!drag) return;
      drag.y = event.clientY;
      if (Math.abs(drag.y - drag.from) > 5) drag.moved = true;
    });
    made.addEventListener("pointerup", () => letGo(true));
    made.addEventListener("pointercancel", () => letGo(false));
    made.addEventListener("keydown", (event) => {
      const way = { ArrowUp: -1, ArrowDown: 1 }[event.key];
      if (!way) return;
      event.preventDefault();
      step(key, way);
    });
    return made;
  }
  function drawSettings() {
    if (board.hidden) return;
    // Drawn again at each change: what was in use stays in use
    const used = board.contains(document.activeElement) ? document.activeElement.dataset.key : "";
    const typed = (board.querySelector('[data-key="new"]') || {}).value || "";
    const height = board.scrollTop;
    board.textContent = "";
    const title = (text) => board.append(part("h2", "", text));
    const card = () => { const made = part("div", "card"); board.append(made); return made; };
    title(say("Tabs", "Onglets"));
    const first = card();
    const error = part("p", "error");
    error.setAttribute("role", "alert");
    const refuse = (text) => { error.textContent = text; };
    // A name still being written is part of what is saved
    let finish = () => true;
    const list = part("div", "list");
    first.append(list);
    const folderLine = (line, key, name) => {
      const n = draft.folders.indexOf(name);
      line.append(handle(line, list, key, name));
      const mark = tool(markOf(draft, name), say("Icon of the folder ", "Icône du dossier ") + name, "mark" + n, () => openIcons(mark, name));
      mark.className = "mark";
      line.append(mark);
      if (renamed === name) {
        const field = nameField(name, "name" + n);
        const accept = () => {
          const wanted = field.value.trim();
          const why = clash(wanted, name);
          if (why) { refuse(why); field.focus(); return false; }
          renamed = null;
          const apps = {};
          for (const id in draft.apps) apps[id] = draft.apps[id] === name ? wanted : draft.apps[id];
          change({ folders: draft.folders.map((each) => each === name ? wanted : each), apps: apps,
            marks: Object.fromEntries(Object.entries(draft.marks).map(([each, path]) => [each === name ? wanted : each, path])),
            order: draft.order.map((each) => each === key ? "folder:" + wanted : each) });
          return true;
        };
        finish = accept;
        field.addEventListener("keydown", (event) => {
          if (event.key === "Enter") accept();
          if (event.key === "Escape") { renamed = null; drawSettings(); }
        });
        line.append(field, tool(CHECK, say("Save", "Enregistrer"), "edit" + n, accept));
        return;
      }
      line.append(part("span", "grow", name),
        tool(PENCIL, say("Rename", "Renommer") + " " + name, "edit" + n, () => {
          renamed = name;
          drawSettings();
          board.querySelector('[data-key="name' + n + '"]').select();
        }),
        tool(TRASH, say("Delete", "Supprimer") + " " + name, "trash" + n, () => {
          const apps = {};
          for (const id in draft.apps) if (draft.apps[id] !== name) apps[id] = draft.apps[id];
          // Its apps take its place
          change({ folders: draft.folders.filter((each) => each !== name), apps: apps,
            marks: Object.fromEntries(Object.entries(draft.marks).filter(([each]) => each !== name)),
            order: lines(draft).filter((each) => each !== key) });
        }));
    };
    const appLine = (line, key) => {
      const id = key.slice(4), name = find(id).dataset.name;
      const off = draftHidden.includes(id);
      line.classList.toggle("in", admin && !!parentOf(key));
      line.classList.toggle("off", off);
      if (admin) line.append(handle(line, list, key, name));
      if ((settings.icons || settings.small) && (icons[id] || {}).src) addLogo(line, id);
      else line.insertAdjacentHTML("beforeend", icon(APP));
      line.append(part("span", "grow", name));
      if (admin) line.append(folderChoice(key, id, name));
      line.append(tool(LINK, say("Link of ", "Lien de ") + name, "links" + id, () => {
        linked = linked === id ? "" : id;
        drawSettings();
      }), tool(off ? EYE_OFF : EYE, off ? say("Show " + name + " on this device", "Afficher " + name + " sur cet appareil")
        : say("Hide " + name + " on this device", "Masquer " + name + " sur cet appareil"), "eye" + id, () => {
        draftHidden = off ? draftHidden.filter((each) => each !== id) : draftHidden.concat(id);
        problem = "";
        drawSettings();
      }));
      if (linked === id) line.append(linksOf(id));
    };
    const folderChoice = (key, id, name) => {
      const choice = part("select");
      choice.dataset.key = key;
      choice.setAttribute("aria-label", say("Folder of ", "Dossier de ") + name);
      [""].concat(draft.folders).forEach((each) => {
        const option = part("option", "", each || say("No folder", "Aucun dossier"));
        option.value = each;
        choice.append(option);
      });
      choice.value = folderIn(draft, id);
      choice.addEventListener("change", () => place(key, lastPlace(choice.value, key) || { near: key, folder: "" }));
      return choice;
    };
    lines(draft).filter((key) => admin || key.startsWith("app:")).forEach((key) => {
      const line = part("div", "line");
      line.dataset.line = key;
      if (key.startsWith("folder:")) folderLine(line, key, key.slice(7));
      else appLine(line, key);
      list.append(line);
    });
    const row = part("div", "new");
    const field = nameField(typed, "new");
    field.placeholder = say("Folder name", "Nom du dossier");
    const create = () => {
      const wanted = field.value.trim();
      const why = clash(wanted);
      if (why) { refuse(why); field.focus(); return false; }
      field.value = "";
      change({ folders: draft.folders.concat(wanted), order: lines(draft).concat("folder:" + wanted) });
      return true;
    };
    field.addEventListener("keydown", (event) => { if (event.key === "Enter") create(); });
    field.addEventListener("input", () => refuse(""));
    const add = part("button", "add", say("Add", "Ajouter"));
    add.type = "button";
    add.dataset.key = "add";
    add.addEventListener("click", create);
    row.append(field, add);
    if (admin) first.append(row, error);
    if (admin) title(say("Display", "Affichage"));
    const shown = admin && card();
    const option = (key, name, text) => {
      const line = part("label", "line");
      const words = part("span", "grow", name);
      words.append(part("small", "", text));
      const box = part("input");
      box.type = "checkbox";
      box.checked = draft[key];
      box.dataset.key = key;
      box.addEventListener("change", () => change({ [key]: box.checked }));
      line.append(words, box);
      shown.append(line);
    };
    if (admin) option("icons", say("App icons", "Icônes des applications"),
      say("Icon shown in front of the name of each app.", "Icône affichée devant le nom de chaque application."));
    if (admin) option("small", say("Icons only on small screens", "Icônes seules sur petit écran"),
      say("Tabs shown without their name on a phone.", "Onglets affichés sans leur nom sur téléphone."));
    const end = part("div", "end");
    const failed = part("p", "error", problem);
    failed.setAttribute("role", "alert");
    const keep = part("button", "save", say("Save", "Enregistrer"));
    keep.type = "button";
    keep.dataset.key = "save";
    keep.disabled = saving;
    keep.addEventListener("click", () => {
      if (!finish() || (field.value.trim() && !create())) return;
      save();
    });
    end.append(failed, keep);
    board.append(end);
    const again = [...board.querySelectorAll("[data-key]")].find((each) => used && each.dataset.key === used);
    if (again && again.tagName !== "SELECT") again.focus();
    board.scrollTop = height;
  }
  // Between two pages of an app the frame shows its own background: it takes
  // the colour of the page, so that a dark app does not flash white.
  function follow(frame) {
    frame.addEventListener("load", () => {
      try {
        const page = frame.contentDocument;
        const colours = [page.body, page.documentElement].map((part) => getComputedStyle(part).backgroundColor);
        const colour = colours.find((c) => c && c !== "transparent" && !/, 0\\)$/.test(c));
        frame.style.background = colour || "#fff";
      } catch (error) { /* not the same site */ }
    });
  }
  // Back from a login on another site (see web/shim.js): the address of the
  // panel ends with "sd_path=" and the page the app must open. It is taken
  // out of the address, so that reloading the panel does not open it again.
  function comeback() {
    try {
      const where = window.parent.location;
      const at = where.search.indexOf("sd_path=");
      if (at < 0) return "";
      const page = (where.search.slice(at + 8) + where.hash).replace(/^[/]+/, "");
      window.parent.history.replaceState(window.parent.history.state, "",
        where.pathname + where.search.slice(0, at).replace(/[?&]$/, ""));
      // Never another site, nor a way out of the app ("..", also encoded)
      let plain = "";
      try { plain = decodeURIComponent(page); } catch (error) { return ""; }
      return /^[a-z][a-z0-9+.-]*:|(^|[/\\\\])[.][.]([/\\\\]|$)|^[/\\\\]/i.test(plain) ? "" : page;
    } catch (error) {
      return "";
    }
  }
  // An app about to open another site (see web/shim.js), in a window without a
  // Back button (Home Assistant as a desktop program): the site would fill it
  // with no way back. The name of the site is shown first, with a cross.
  const CROSS = "M19,6.41L17.59,5L12,10.59L6.41,5L5,6.41L10.59,12L5,17.59L6.41,19L12,13.41L17.59,19L19,17.59L13.41,12L19,6.41Z";
  const outside = {};
  let previous = null;
  function dropOutside(id) {
    if (outside[id]) outside[id].remove();
    delete outside[id];
  }
  // "clicked": the person asked for it in the app, which then stays as it is.
  // Else the app left by itself, and has nothing to show without the site.
  function closeOutside(id, clicked) {
    dropOutside(id);
    if (clicked) return;
    if (frames[id]) { frames[id].remove(); delete frames[id]; }
    if (previous && previous !== id && !isHidden(previous)) show(previous);
    else { current = null; leave(window.parent); }
  }
  window.sideDoorLeaves = (id, address, clicked) => {
    if (!/ Electron[/]/.test(navigator.userAgent) || !frames[id]) return false;
    const site = new URL(address);
    if (!/^https?:$/.test(site.protocol)) return false;
    dropOutside(id);
    const box = outside[id] = document.createElement("div");
    box.className = "outside";
    box.hidden = current !== id;
    const title = document.createElement("strong");
    title.textContent = say("External page", "Page externe");
    const name = document.createElement("span");
    name.textContent = site.host;
    const open = document.createElement("button");
    open.type = "button";
    open.className = "open";
    open.textContent = say("Open", "Ouvrir");
    open.addEventListener("click", () => { dropOutside(id); window.top.location.assign(site.href); });
    const close = document.createElement("button");
    close.type = "button";
    close.className = "close";
    close.title = say("Close", "Fermer");
    close.setAttribute("aria-label", close.title);
    close.innerHTML = icon(CROSS);
    close.addEventListener("click", () => closeOutside(id, clicked));
    box.append(title, name, open, close);
    main.append(box);
    return true;
  };
  // "force": an app asked by a dashboard button opens even when hidden here
  function show(key, page, force) {
    showView(null);
    let tab = find(key);
    if (!tab || (isHidden(tab.dataset.app) && !force)) tab = tabs.find((t) => !isHidden(t.dataset.app));
    const empty = main.querySelector(".none");
    if (empty) empty.remove();
    if (!tab) {
      current = null;
      tabs.forEach((t) => t.classList.remove("on"));
      for (const key in frames) frames[key].hidden = true;
      for (const key in outside) outside[key].hidden = true;
      const note = document.createElement("div");
      note.className = "none";
      note.textContent = say("All the apps are hidden on this device.", "Toutes les applications sont masquées sur cet appareil.");
      main.appendChild(note);
      drawFolders();
      return;
    }
    const id = tab.dataset.app;
    if (current && current !== id) previous = current;
    current = id;
    tabs.forEach((t) => t.classList.toggle("on", t === tab));
    if (!frames[id]) {
      frames[id] = document.createElement("iframe");
      frames[id].title = tab.dataset.name;
      follow(frames[id]);
      frames[id].src = "app/" + id + "/" + (page || tab.dataset.start || "");
      main.appendChild(frames[id]);
    }
    for (const key in frames) frames[key].hidden = key !== id;
    for (const key in outside) outside[key].hidden = key !== id;
    try { localStorage.setItem("side_door_app", id); } catch (error) { /* private window */ }
    drawFolders();
  }
  // The row as it must look: a hidden app has no tab, except while it is open
  function draw() {
    document.body.classList.toggle("short", settings.small);
    document.body.classList.toggle("plain", !settings.icons);
    tabs.forEach((t) => {
      const off = isHidden(t.dataset.app);
      t.hidden = !!folderOf(t.dataset.app) || (off && t.dataset.app !== current);
      t.innerHTML = "";
      addLogo(t, t.dataset.app);
      // Shown in the place of the name when the icon is not known
      if (!(icons[t.dataset.app] || {}).src) t.append(part("span", "letter", [...t.dataset.name][0].toUpperCase()));
      t.append(part("span", "word", t.dataset.name));
      t.setAttribute("aria-label", t.dataset.name);
      if ((settings.icons || settings.small) && !off) learnIcon(t.dataset.app);
    });
    drawFolders();
  }
  // A hidden app is not loaded: its frame goes away. "stay": the settings stay open
  function applyHidden(next, stay) {
    const gone = next.filter((id) => !isHidden(id));
    hiddenApps = next;
    saveHidden();
    gone.forEach((id) => {
      dropOutside(id);
      if (frames[id]) { frames[id].remove(); delete frames[id]; }
    });
    if (current !== null && !gone.includes(current)) return;
    show(null);
    if (stay) showView(board);
  }
  tabs.forEach((t) => t.addEventListener("click", () => show(t.dataset.app)));
  // A single app in the list, or an app asked alone: no row, the app fills the panel
  placeRow();
  let last = null;
  try { last = localStorage.getItem("side_door_app"); } catch (error) { /* private window */ }
  const first = find(asked()) ? asked() : null;
  show(first || last, first ? comeback() : "", !!first);
  draw();
  try {
    window.parent.addEventListener("location-changed", () => {
      if (find(asked())) { show(asked(), "", true); draw(); }
      placeRow();
    });
  } catch (error) { /* not the same site */ }
</script>
</body>
</html>
"""


def log(message):
    print(f"[side_door] {message}", flush=True)


def parse_target(url):
    """Returns (proxy_pass, origin, host header, base path) or raises ValueError."""
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("the address must look like http://192.168.1.10:8000")
    if parts.username or parts.password:
        raise ValueError("the address must not contain a user name or a password")
    if parts.query or parts.fragment:
        raise ValueError("the address must not contain '?' or '#'")
    if any(c in url for c in " ;{}$'\"\\"):
        raise ValueError("the address contains a character that is not allowed")
    origin = f"{parts.scheme}://{parts.netloc}"
    base = parts.path or "/"
    if not base.endswith("/"):
        base += "/"
    return origin + base, origin, parts.netloc, base


def redirect_rules(origin, base, ingress):
    """nginx directives moving the redirections and the cookies of the target
    under 'ingress', the path of the app as the browser sees it."""
    lines = [
        f"proxy_redirect {origin}{base} {ingress};",
        f"proxy_redirect {base} {ingress};",
        f"proxy_cookie_path {base} {ingress};",
    ]
    return "".join(f"            {line}\n" for line in lines)


def all_prefixes(extra):
    """The texts found right before a path of an app."""
    prefixes = list(PREFIXES)
    for prefix in extra:
        if not prefix or "\n" in prefix:
            log(f"rewrite_prefixes: {prefix!r} ignored (empty, or contains a line break)")
        elif prefix not in prefixes:
            prefixes.append(prefix)
    return prefixes


def app_id(name, used):
    """Short id for the path of an app, from its name."""
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "app"
    candidate, n = base, 2
    while candidate in used:
        candidate, n = f"{base}-{n}", n + 1
    used.add(candidate)
    return candidate


def discreet(url):
    """An address as the log may show it: without the user name and password
    someone may have written in it ("http://user:password@host/")."""
    return re.sub(r"//[^/@]*@", "//***@", url)


def flag(entry, key, default):
    """A yes/no setting of an app entry; the default when it is not set."""
    value = entry.get(key)
    return default if value is None else bool(value)


def valid_start(start):
    """A start page the add-on accepts: only letters, digits and ._~/#?=&%!-,
    and no way out of the app."""
    return bool(re.fullmatch(r"[A-Za-z0-9._~/#?=&%!-]*", start)) and ".." not in start


def read_apps(options):
    """Valid apps of the options: a list of dicts name, id, target, origin,
    host, base, and the settings of the app. 'apps' wins over the single
    'target_url', which takes the default settings."""
    entries = []
    for entry in options.get("apps") or []:
        if isinstance(entry, dict):
            entries.append(entry)
    single = (options.get("target_url") or "").strip()
    if entries and single:
        log("apps is set: target_url is ignored")
    elif single:
        entries = [{"url": single}]
    apps, used = [], set()
    for entry in entries:
        name, url = (entry.get("name") or "").strip(), (entry.get("url") or "").strip()
        start, headers = (entry.get("start") or "").strip(), entry.get("headers") or ""
        hidden = flag(entry, "hidden", False)
        label = name or discreet(url) or "(empty)"
        if not url:
            log(f"app {label!r} ignored: no address")
            continue
        try:
            target, origin, host, base = parse_target(url)
        except ValueError as error:
            log(f"app {label!r} ignored: {error} (got {discreet(url)!r})")
            continue
        name = name[:40] or host
        start = start.lstrip("/")
        if not valid_start(start):
            log(f"app {label!r}: start page {start!r} ignored (only letters, digits and ._~/#?=&%!- are accepted)")
            start = ""
        workers = str(entry.get("service_worker") or "auto").lower()
        if workers not in ("auto", "off"):
            log(f"app {label!r}: service_worker {workers!r} ignored (auto or off)")
            workers = "auto"
        verify_tls = str(entry.get("verify_tls") or "auto").lower()
        if verify_tls not in ("auto", "on", "off"):
            log(f"app {label!r}: verify_tls {verify_tls!r} ignored (auto, on or off)")
            verify_tls = "auto"
        device = str(entry.get("device") or "auto").lower()
        if device != "auto" and device not in DEVICES:
            log(f"app {label!r}: device {device!r} ignored (auto, desktop or mobile)")
            device = "auto"
        # A hidden app keeps its place: the paths of the others do not move
        apps.append({"name": name, "id": app_id(name, used), "target": target,
                     "origin": origin, "host": host, "base": base, "start": start,
                     "hidden": hidden, "headers": [] if hidden else read_headers(label, headers),
                     # On unless turned off: harmless for an app that does
                     # not need it, needed by an app built in JavaScript
                     "rewrite": flag(entry, "rewrite", True), "inject": flag(entry, "inject_script", True),
                     "hide_proxy": flag(entry, "hide_proxy", False), "verify_tls": verify_tls,
                     "workers": workers != "off", "device": device,
                     # Nobody but the administrators unless written here
                     "users": [] if hidden else read_users(label, entry.get("users")),
                     # What the user wrote: the others are the add-on's own choice
                     # (or, for the ones in "detected", what it found out: see detect)
                     "detected": [],
                     "set": [key for key in ("start", "headers", "rewrite", "inject_script", "hide_proxy",
                                              "service_worker", "device", "verify_tls", "users")
                             if entry.get(key) not in (None, "")]})
    return apps


# The certificates of the public authorities (package ca-certificates)
AUTHORITIES = "/etc/ssl/certs/ca-certificates.crt"


def tls_verified(app):
    """True when the certificate of an https app is checked ("auto": when the
    app is given by a name, not by an IP address)."""
    mode = app["verify_tls"]
    if mode == "auto":
        try:
            ipaddress.ip_address(urlsplit(app["origin"]).hostname)
            mode = "off"
        except ValueError:
            mode = "on"
    return mode == "on"


def tls_rules(app):
    """nginx directives on the certificate of an app reached over HTTPS.
    "auto": checked when the app is given by a name (a public site, or a name
    with a real certificate), not when it is given by an address (a device of
    the local network, most often with a certificate it signed itself)."""
    if not app["origin"].startswith("https://"):
        return ""
    if not tls_verified(app):
        return "            proxy_ssl_verify off;\n"
    return ("            proxy_ssl_verify on;\n"
            f"            proxy_ssl_trusted_certificate {AUTHORITIES};\n"
            "            proxy_ssl_verify_depth 5;\n"
            f"            proxy_ssl_name {urlsplit(app['origin']).hostname};\n")


# Headers the add-on sets itself: an app entry cannot replace them
OWN_HEADERS = {"host", "connection", "upgrade", "content-length", "transfer-encoding", "accept-encoding",
               "if-none-match", "if-modified-since"}


# Option device: the kind of browser an app is told it talks to. An app that
# picks its desktop or its mobile pages from the User-Agent can have one of the
# two that does not work through a relay. "auto" is not here: the User-Agent
# of the browser goes through unchanged.
DEVICES = {
    "desktop": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"),
    "mobile": ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
               "Version/18.0 Mobile/15E148 Safari/604.1"),
}


def device_rule(app):
    """nginx directive of the option device. A User-Agent written in 'headers'
    is the choice of the user for this app: it stays, and nothing is added."""
    if app["device"] not in DEVICES or any(name.lower() == "user-agent" for name, _ in app["headers"]):
        return ""
    return f'            proxy_set_header User-Agent "{DEVICES[app["device"]]}";\n'


def read_headers(label, text):
    """Headers sent to an app with every request, written "Name: value" and
    separated by " | ". For an app behind a gate that lets a token in.
    Returns [(name, value)]. The values are secrets: never logged."""
    headers = []
    for part in str(text).split("|"):
        part = part.strip()
        if not part:
            continue
        name, colon, value = part.partition(":")
        name, value = name.strip(), value.strip()
        if not colon or not re.fullmatch(r"[A-Za-z0-9-]+", name) or not value:
            log(f"app {label!r}: a header is ignored (expected \"Name: value\")")
        elif name.lower() in OWN_HEADERS:
            log(f"app {label!r}: header {name} ignored (set by Side Door)")
        elif not re.fullmatch(r"[\x20-\x7e]+", value) or any(c in value for c in "\"$\\;{}"):
            log(f"app {label!r}: header {name} ignored (its value has a character that is not accepted)")
        else:
            headers.append((name, value))
    if headers:
        log(f"app {label!r}: sends the headers {', '.join(name for name, _ in headers)}")
    return headers


REPORT_STATES = {
    "apply": "auto_settings: apply. A start page that is found is applied; nothing else is.",
    "report": "auto_settings: report. Nothing is applied, it is only said here.",
    "first": "First start of the detection: nothing was applied, it is only said here. "
             "The next start applies the start page found.",
    "off": "auto_settings: off. The apps were not looked at.",
    "none": "The detection did not run.",
}


def sentence(text):
    """A sentence from a fragment of the log: capital letter, full stop."""
    if "_" not in text.split(" ")[0]:  # not the name of a setting
        text = text[:1].upper() + text[1:]
    return text if text.endswith((".", "!", "?")) else text + "."


def suggestions(report):
    """How many suggestions (a setting the user may change) the report holds."""
    return sum(1 for app in report["apps"] for each in app["hints"] if each["advice"])


def report_page(report):
    """The part of the tabs page that says what is in effect for each app, what
    the detection found and what it suggests. Made from what the add-on knows
    at its start; everything is escaped (an answer of an app is not trusted)."""
    esc = html.escape
    out = ["<h2>Detected settings / Réglages détectés</h2>",
           f'<p>{esc(REPORT_STATES.get(report["state"], REPORT_STATES["none"]))}</p>',
           '<p class="muted">Seen at the last start of Side Door. '
           "<b>set</b>: written in the configuration. <b>default</b>: the choice of Side Door. "
           "<b>detected</b>: found by the detection. hide_proxy, headers and verify_tls are never set automatically.</p>"]
    for app in report["apps"]:
        out.append(f'<div class="app"><h3>{esc(app["name"])}</h3><table>')
        for name, value, where in app["settings"]:
            out.append(f"<tr><td>{esc(name)}</td><td>{esc(value)}</td><td class=\"muted\">{esc(where)}</td></tr>")
        out.append(f'</table><p>Detection: {esc(app["verdict"])}.</p>')
        for each in app["hints"]:
            if not each["advice"]:
                out.append(f'<p class="muted">{esc(sentence(each["seen"]))}</p>')
                continue
            out.append(f'<div class="tip"><b>{esc(each["setting"])}</b>: suggestion, not applied.<br>'
                       f'{esc(sentence(each["seen"]))} {esc(sentence(each["advice"]))}<br>'
                       f'{esc(sentence(each["warning"]))}')
            if each.get("copy"):
                out.append("<br>To set it: Configuration tab of Side Door, add this line to the entry of this app "
                           f'(editing in YAML), save, then restart Side Door:<br><code>{esc(each["copy"])}</code>')
            out.append("</div>")
        out.append("</div>")
    return "\n".join(out)


MAX_FOLDERS = 50
# The drawing of an icon: the commands of an SVG path, and nothing else
DRAWING = re.compile(r"[MmZzLlHhVvCcSsQqTtAa0-9eE+\-., ]{1,5000}")
MAX_SETTINGS = 256 * 1024


def clean_tabs(data, ids):
    """The settings of the row of tabs, as they are used: {"icons": yes or no,
    "small": icons alone on a small screen, "folders": [name], "marks": {name of
    a folder: drawing of its icon}, "apps": {id of an app: name of its folder},
    "order": ["folder:<name>" or "app:<id>"]}. Raises ValueError when they do not have
    that shape. An app that is no longer in the configuration, or whose folder
    is gone, is left out."""
    if not isinstance(data, dict):
        raise ValueError("not an object")
    icons, names, apps = data.get("icons", False), data.get("folders", []), data.get("apps", {})
    order, small, marks = data.get("order", []), data.get("small", False), data.get("marks", {})
    if not isinstance(small, bool) or not isinstance(marks, dict):
        raise ValueError("wrong type")
    if not isinstance(icons, bool) or not isinstance(names, list) or not isinstance(apps, dict) or not isinstance(order, list):
        raise ValueError("wrong type")
    folders = []
    for name in names:
        name = name.strip() if isinstance(name, str) else ""
        if not 0 < len(name) <= 40 or not name.isprintable():
            raise ValueError("wrong folder name")
        if name.lower() in [each.lower() for each in folders]:
            raise ValueError("folder written twice")
        folders.append(name)
    if len(folders) > MAX_FOLDERS:
        raise ValueError("too many folders")
    marks = {name: marks[name] for name in folders if name in marks}
    if not all(isinstance(path, str) and DRAWING.fullmatch(path) for path in marks.values()):
        raise ValueError("wrong icon")
    known = [f"folder:{name}" for name in folders] + [f"app:{key}" for key in ids]
    return {"icons": icons, "small": small, "folders": folders, "marks": marks,
            "apps": {key: apps[key] for key in ids if isinstance(apps.get(key), str) and apps[key] in folders},
            "order": sorted((key for key in known if key in order), key=order.index)}


def load_tabs(ids, path=TABS):
    try:
        with open(path, encoding="utf-8") as handle:
            return clean_tabs(json.load(handle), ids)
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as error:
        log(f"folders of the tabs not readable ({error}): none is used")
    return clean_tabs({}, ids)


def in_page(tabs):
    """The settings of the row of tabs as a value of the script of the page: no
    text of theirs can end the script."""
    return json.dumps(tabs, ensure_ascii=True).replace("<", "\\u003c")


def shell_page(apps, report=None, admin=True, tabs_settings=None):
    """The page with the row of tabs (and, for an administrator only, the
    settings report, behind the button at the end of the row)."""
    tabs_settings = tabs_settings or clean_tabs({}, [])
    tabs = "".join(
        f'<button type="button" data-app="{app["id"]}" data-start="{html.escape(app["start"])}">'
        f'{html.escape(app["name"])}</button>' for app in apps
    )
    if not admin:
        # The report says addresses and settings of every app: not in this page
        # nor the folders of the apps the account does not have
        own = {app["id"]: tabs_settings["apps"][app["id"]] for app in apps if app["id"] in tabs_settings["apps"]}
        names = [name for name in tabs_settings["folders"] if name in own.values()]
        known = [f"folder:{name}" for name in names] + [f"app:{app['id']}" for app in apps]
        marks = {name: path for name, path in tabs_settings["marks"].items() if name in names}
        seen = dict(tabs_settings, apps=own, folders=names, marks=marks, order=[key for key in tabs_settings["order"] if key in known])
        return SHELL % {"tabs": tabs, "report": "", "badge": "", "noinfo": " hidden", "settings": in_page(seen)}
    report = report or {"state": "none", "apps": []}
    count = suggestions(report)
    badge = f'<span class="badge">{count}</span>' if count else ""
    return SHELL % {"tabs": tabs, "report": report_page(report), "badge": badge, "noinfo": "",
                    "settings": in_page(tabs_settings)}


def read_users(label, text):
    """The accounts an app is shared with, besides the administrators: the user
    names of Home Assistant, separated by commas, in lower case."""
    names = []
    for part in str(text or "").split(","):
        name = part.strip().lower()
        if not name or name in names:
            continue
        if not name.isprintable():
            log(f"app {label!r}: a user name is ignored (it has a character that is not accepted)")
            continue
        names.append(name)
    return names


def user_pages(script_apps):
    """{user name: file of its tabs page}, for every account an app is shared
    with."""
    names = sorted({name for entry in script_apps.values() for name in entry["users"]})
    return {name: f"user-{n}.html" for n, name in enumerate(names, 1)}


def name_servers(path="/etc/resolv.conf"):
    """The DNS servers of the add-on, as nginx writes them."""
    found = []
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                parts = line.split()
                if len(parts) >= 2 and parts[0] == "nameserver":
                    try:
                        address = ipaddress.ip_address(parts[1].split("%")[0])
                    except ValueError:
                        continue
                    found.append(f"[{address}]" if address.version == 6 else str(address))
    except OSError:
        pass
    return found


def by_name(origin):
    """True when the app is given by a host name, not by an IP address."""
    try:
        ipaddress.ip_address(urlsplit(origin).hostname)
        return False
    except ValueError:
        return True


def build(options, mark="sd0", dns=None, probe=None, pages=None, row=None):
    """Returns (nginx configuration, apps for njs/side_door.js, tabs page of
    the administrators or None, message for the log). 'dns': the DNS servers
    (read from the system when not given). 'probe': what looks at the apps to
    find out their start page (see detect); it gets the apps and returns
    ({address: start page}, lines for the log, what the report of the tabs page
    says). 'pages': filled with {file: tabs page} of the other accounts. 'row':
    filled with "ids", the ids of the apps, and "draw", which gives {file: tabs
    page} of every account for the settings of the row of tabs it gets."""
    if dns is None:
        dns = name_servers()
    apps = read_apps(options)
    shown = [app for app in apps if not app["hidden"]]
    if not shown:
        head = HEAD % {"port": PORT, "web": WEB, "njs": NJS, "mark": mark, "maps": ""}
        why = "every app is hidden" if apps else "no valid app"
        return head + NOT_SET, {}, None, f"{why}: set one in the configuration of Side Door"
    found, notes, facts = probe(shown) if probe else ({}, [], {"state": "none", "apps": {}})
    for app in shown:
        if found.get(app["target"]) and not app["start"]:
            app["start"] = found[app["target"]]
            app["detected"].append("start")
    # Tabs as soon as the list has two apps, hidden ones included: hiding an
    # app does not move the others (they would ask for a new login)
    several = len(apps) > 1
    prefixes = all_prefixes(options.get("rewrite_prefixes") or [])
    timeout = int(options.get("timeout", 120))
    maps, locations, script_apps = "", "", {}
    uses_dns = False
    for n, app in enumerate(apps, 1):
        if app["hidden"]:
            # Not relayed at all: no tab, and its address answers "not found"
            continue
        path = f"/app/{app['id']}/" if several else "/"
        maps += MAPS % {"n": n, "origin": app["origin"]}
        rewrite = ""
        if app["rewrite"]:
            rewrite = redirect_rules(app["origin"], app["base"], "$sd_prefix" + path)
        forwarded = NOT_FORWARDED if app["hide_proxy"] else FORWARDED
        extra = "".join(f'            proxy_set_header {name} "{value}";\n' for name, value in app["headers"])
        # A "Cookie" written in 'headers' replaces those of the browser, all of
        # them: a second line would send both
        if not any(name.lower() == "cookie" for name, _ in app["headers"]):
            extra += "            proxy_set_header Cookie $sd_app_cookie;\n"
        extra += device_rule(app) + tls_rules(app)
        target = app["target"]
        if dns and by_name(app["origin"]):
            # A host name is looked up at each use, not once at the start: a
            # name that does not resolve yet (Internet not ready when Home
            # Assistant starts) only makes its own tab unavailable, and a name
            # whose addresses change (a CDN) is followed. IPv4 only: Home
            # Assistant often has no IPv6 route.
            target = f"$sd_target_{n}"
            extra += (f"            set $sd_target_{n} {app['origin']};\n"
                      f"            rewrite \"(?s)^{path}(.*)$\" {app['base']}$1 break;\n")
            uses_dns = True
        locations += APP_LOCATION % {
            "path": path, "target": target, "host": app["host"],
            "n": n, "timeout": timeout, "rewrite": rewrite, "forwarded": forwarded + extra,
        }
        if several:
            locations += SLASH_LOCATION % {"id": app["id"], "n": n}
        if app["start"] and not several:
            locations += START_LOCATION % {"start": app["start"], "n": n}
        script_apps[str(n)] = {
            "path": path, "base": app["base"], "own": app["origin"] + app["base"],
            "rewrite": app["rewrite"], "inject": app["inject"], "prefixes": prefixes,
            "workers": app["workers"], "users": app["users"],
        }
    if uses_dns:
        maps += f"    resolver {' '.join(dns)} ipv6=off valid=30s;\n    resolver_timeout 5s;\n"
    elif any(by_name(app["origin"]) for app in shown):
        log("no DNS server found: the names of the apps are looked up once, at the start")
    conf = HEAD % {"port": PORT, "web": WEB, "njs": NJS, "mark": mark, "maps": maps}
    conf += SERVER % {"max_body_mb": int(options.get("max_body_mb", 100)), "generated": GENERATED}
    if several:
        conf += SHELL_LOCATION % {"shell_dir": SHELL_DIR} + NO_APP_LOCATION + TABS_LOCATION % {"socket": TABS_SOCKET}
    conf += locations + "    }\n}\n"
    listed = ", ".join(f"{app['name']} -> {app['target']}{settings(app)}" for app in shown)
    hidden = [app["name"] for app in apps if app["hidden"]]
    if hidden:
        listed += f" (hidden: {', '.join(hidden)})"
    message = f"{len(shown)} app(s): {listed}"
    for app in shown:
        message += f"\n[side_door] {app['name']}: {in_effect(app)}"
    for app in shown:
        # What sharing an app gives away, said each time
        if app["users"] and app["hide_proxy"]:
            message += (f"\n[side_door] {app['name']}: shared with {', '.join(app['users'])} and hide_proxy on: "
                        "if the app lets Home Assistant in without a login, they get in without one")
        if app["users"] and app["headers"]:
            message += (f"\n[side_door] {app['name']}: shared with {', '.join(app['users'])}: "
                        "their requests carry the headers of this app too")
    for note in notes:
        message += f"\n[side_door] {note}"
    report = {"state": facts["state"], "apps": []}
    for app in shown:
        fact = facts["apps"].get(app["target"]) or {
            "verdict": "not looked at (auto_settings: off)" if facts["state"] == "off" else "not looked at", "hints": []}
        report["apps"].append({"name": app["name"], "settings": effective(app), **fact})
    if not several:
        return conf, script_apps, None, message

    def draw(tabs):
        every = {file: shell_page([app for app in shown if user in app["users"]], admin=False, tabs_settings=tabs)
                 for user, file in user_pages(script_apps).items()}
        every["index.html"] = shell_page(shown, report, tabs_settings=tabs)
        return every

    if row is not None:
        row.update(ids=[app["id"] for app in apps], draw=draw)
    every = draw(None)
    admin = every.pop("index.html")
    if pages is not None:
        pages.update(every)
    return conf, script_apps, admin, message


def settings(app):
    """The settings of an app that are not the default ones, for the log."""
    said = []
    if not app["rewrite"]:
        said.append("paths not rewritten")
    if not app["inject"]:
        said.append("script not injected")
    if app["hide_proxy"]:
        said.append("relay hidden")
    if not app["workers"]:
        said.append("service workers off")
    if device_rule(app):
        said.append(f"shown as {app['device']}")
    if app["origin"].startswith("https://"):
        said.append("certificate " + ("checked" if "proxy_ssl_verify on;" in tls_rules(app) else "not checked"))
    return f" [{', '.join(said)}]" if said else ""


def effective(app):
    """Every setting of an app as it applies, and where it comes from: [(name,
    value, origin)], origin "set" (written in the configuration), "detected"
    or "default" (the choice of Side Door). The values of 'headers' are
    secrets: only their names are given."""
    def origin(key):
        if key in app["set"]:
            return "set"
        return "detected" if key in app["detected"] else "default"

    def onoff(value):
        return "on" if value else "off"

    rows = [("start", app["start"] or "-", origin("start")),
            ("rewrite", onoff(app["rewrite"]), origin("rewrite")),
            ("inject_script", onoff(app["inject"]), origin("inject_script")),
            ("hide_proxy", onoff(app["hide_proxy"]), origin("hide_proxy")),
            ("service_worker", "auto" if app["workers"] else "off", origin("service_worker")),
            ("device", app["device"], origin("device"))]
    if app["origin"].startswith("https://"):
        rows.append(("verify_tls", f"{app['verify_tls']} -> certificate {'checked' if tls_verified(app) else 'not checked'}",
                     origin("verify_tls")))
    names = ", ".join(name for name, _ in app["headers"])
    rows.append(("headers", names or "-", origin("headers")))
    rows.append(("users", f"administrators and {', '.join(app['users'])}" if app["users"] else "administrators only",
                 origin("users")))
    return rows


def in_effect(app):
    """The settings of an app, for the log."""
    return "; ".join(f"{name} {value} ({where})" for name, value, where in effective(app))


# Detection of the settings of an app (DOCS.md, "Automatic detection"). Each
# app is looked at once, at the start, with a few plain GET requests: no cookie,
# no identification, no header of the configuration.
MODES = ("off", "report", "apply")
PROBE_SECONDS = 5
PROBE_BYTES = 256 * 1024
REDIRECTIONS = 3
REDIRECTION_CODES = (301, 302, 303, 307, 308)
# What a login looks like: in the address of the page, or as a password field
LOGIN_ADDRESS = re.compile(r"log-?in|log-?on|sign-?in|auth|sso|oauth|session|account", re.I)
PASSWORD_FIELD = re.compile(rb"""type\s*=\s*["']?password""", re.I)
# The address of Home Assistant for the app, as when it relays a request
RELAYED = {"X-Forwarded-For": "172.30.32.2"}


class Failed(Exception):
    """An app could not be looked at (off, too slow, error): nothing is learnt."""


def auto_mode(options):
    """off, report or apply (the default)."""
    mode = str(options.get("auto_settings") or "apply").lower()
    if mode not in MODES:
        log(f"auto_settings {mode!r} ignored (off, report or apply)")
        return "apply"
    return mode


def fetch(app, path, deadline, headers=None):
    """One GET of an app. Returns (status, Location, sets a cookie, start of
    the body) or raises Failed."""
    left = deadline - time.monotonic()
    if left <= 0:
        raise Failed("no answer in time")
    parts = urlsplit(app["origin"])
    sent = {"Host": parts.netloc, "Accept": "text/html,*/*;q=0.8", "Accept-Encoding": "identity",
            "User-Agent": "Side-Door"}
    sent.update(headers or {})
    try:
        if parts.scheme == "https":
            cafile = AUTHORITIES if os.path.exists(AUTHORITIES) else None
            context = ssl.create_default_context(cafile=cafile)
            if not tls_verified(app):
                context.check_hostname = False
                context.verify_mode = ssl.CERT_NONE
            conn = http.client.HTTPSConnection(parts.hostname, parts.port, timeout=left, context=context)
        else:
            conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=left)
        try:
            conn.request("GET", path, headers=sent)
            reply = conn.getresponse()
            body = reply.read(PROBE_BYTES)
            return reply.status, reply.getheader("Location") or "", bool(reply.getheader("Set-Cookie")), body
        finally:
            conn.close()
    except ssl.SSLCertVerificationError as error:
        raise Failed("certificate verify failed") from error
    except (OSError, http.client.HTTPException) as error:
        raise Failed(type(error).__name__) from error


def probe_app(app, get=fetch):
    """What one app tells about its start page. Returns {"start": page or "",
    "why": why none was kept, "hints": [what the user may set]}; raises Failed.
    A start page is kept only when the root of the app leads to it by
    redirections that stay on the app and set no cookie, and when it is not a
    login (unknown to the add-on when the app shows it without redirecting)."""
    deadline = time.monotonic() + PROBE_SECONDS
    base, origin = app["base"], app["origin"]
    path, hops, first = base, 0, None
    result = {"start": "", "why": "", "hints": []}
    while True:
        status, location, cookie, body = get(app, path, deadline)
        first = first or (status, location)
        if status >= 500:
            raise Failed(f"answers {status}")
        if status not in REDIRECTION_CODES or not location:
            break
        if cookie:
            result["why"] = "a redirection sets a cookie"
            break
        if hops == REDIRECTIONS:
            result["why"] = f"more than {REDIRECTIONS} redirections"
            break
        target = urlsplit(urljoin(origin + path, location))
        if f"{target.scheme}://{target.netloc}".lower() != origin.lower():
            result["why"] = "the address leads to another site"
            break
        path = (target.path or "/") + (f"?{target.query}" if target.query else "")
        hops += 1
    if first[0] in (401, 403) and "headers" not in app["set"]:
        result["hints"].append(hint("headers", f"answers {first[0]} to a plain request",
                                    "if a gateway guards it, 'headers' can carry the token it lets in",
                                    "never set automatically"))
    if not result["why"]:
        result["why"] = leads_to(result, base, path, status, body)
    if "hide_proxy" not in app["set"] and not app["hide_proxy"]:
        try:
            again = get(app, base, deadline, RELAYED)
            if again[:2] != first:
                result["hints"].append(hint(
                    "hide_proxy", f"answers differently (status {first[0]}, then {again[0]}) when the request looks relayed",
                    "if it asks for a login only through Side Door, set hide_proxy",
                    "never set automatically: it opens the app without login to whoever may open it in Side Door"))
        except Failed as error:
            result["hints"].append(hint("hide_proxy", f"hide_proxy not checked: the request that looks relayed failed ({error})"))
    return result


# What to write in the entry of an app to follow a suggestion, ready to copy.
# "off" is quoted: without quotes YAML reads it as false. No value of a header
# is ever proposed
TO_COPY = {"hide_proxy": "hide_proxy: true", "headers": 'headers: "Header-Name: value"',
           "verify_tls": 'verify_tls: "off"'}


def hint(setting, seen, advice="", warning=""):
    """What the detection saw, and what the user may set because of it. A
    suggestion is never applied. Said in the log as one line."""
    line = f"{seen}: {advice} ({warning})" if advice else seen
    copy = TO_COPY.get(setting, "") if advice else ""
    if copy:
        line += f". To set it, add to the entry of this app: {copy}"
    return {"setting": setting, "seen": seen, "advice": advice, "warning": warning, "copy": copy, "line": line}


def leads_to(result, base, path, status, body):
    """Sets result["start"] when the page reached from the root is a start
    page; returns what stopped it ("" when nothing has to be said)."""
    if status in (401, 403):
        return f"answers {status}"
    if not 200 <= status < 300:
        return f"answers {status}"
    plain = path.split("?")[0]
    if plain == base:
        return ""
    if not plain.startswith(base):
        return "the page is outside the app address"
    start = path[len(base):]
    if LOGIN_ADDRESS.search(plain):
        return "the page looks like a login (its address)"
    if PASSWORD_FIELD.search(body):
        return "the page has a password field"
    if not valid_start(start):
        return "the address has a character that is not accepted"
    result["start"] = start
    return ""


def load_detected(path):
    """What the last start found, {address of the app: start page}."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {key: value for key, value in data.items() if isinstance(key, str) and isinstance(value, str)}


def save_detected(path, data):
    try:
        with open(path + ".tmp", "w", encoding="utf-8") as handle:
            json.dump(data, handle, sort_keys=True)
        os.replace(path + ".tmp", path)
    except OSError as error:
        log(f"detection: {path} not written ({error})")


def detect(apps, mode, get=fetch, path=DETECTED):
    """Looks at the apps whose start page is not written in the configuration.
    Returns ({address of the app: start page to apply}, lines for the log).
    Only the start page is ever applied, and only in mode "apply". An app that
    cannot be looked at keeps the page found last time; a value written in the
    configuration is never replaced."""
    if mode == "off" or not apps:
        return {}, [], {"state": "off", "apps": {}}
    # The very first time (no file of what was found yet), nothing is applied:
    # the user sees in the log what would be, and the next start applies it
    first = mode == "apply" and not os.path.exists(path)
    applying = mode == "apply" and not first
    not_applied = "first start of the detection: restart to apply it" if first else "auto_settings: report"
    saved = load_detected(path)
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(apps)) as pool:
        jobs = [(app, pool.submit(probe_app, app, get)) for app in apps]
    keep, notes, facts = {}, [], {}
    for app, job in jobs:
        key, name, written = app["target"], app["name"], "start" in app["set"]
        hints = []
        try:
            result = job.result()
        except Exception as error:  # an app that cannot be looked at must not stop the add-on
            old = saved.get(key, "")
            if str(error) == "certificate verify failed" and "verify_tls" not in app["set"]:
                hints.append(hint("verify_tls", "certificate verify failed",
                                  "verify_tls off lets it in if you trust the network", "never set automatically"))
            if written:
                verdict = f"start page written in the configuration, not replaced; not looked at ({error})"
            else:
                keep[key] = old
                verdict = f"not looked at ({error})" + (f", start page kept as last time: {old}" if old else "")
        else:
            hints = result["hints"]
            # One line for each app that was looked at
            if written:
                verdict = "start page written in the configuration, not replaced"
            else:
                keep[key] = result["start"]
                if result["start"] and applying:
                    verdict = f"start page {result['start']} found (the address redirects there) and applied"
                elif result["start"]:
                    verdict = f"start page {result['start']} found, not applied ({not_applied})"
                elif result["why"]:
                    verdict = f"no start page applied ({result['why']})"
                else:
                    verdict = "no start page needed (the root of the app answers)"
        notes.append(f"{name}: {verdict}")
        notes += [f"{name}: {each['line']}" for each in hints]
        facts[key] = {"verdict": verdict, "hints": hints}
    save_detected(path, keep)
    if first:
        notes.insert(0, "detection: first start, nothing is applied, only said below; the next start applies it")
    found = {key: start for key, start in keep.items() if start and valid_start(start)} if applying else {}
    state = "first" if first else mode
    return found, notes, {"state": state, "apps": facts}


def script(source, script_apps, mark="sd0", worker=""):
    """njs/side_door.js with the apps of the configuration, the mark and the
    text of web/worker.js."""
    for marker in ("var APPS = {};", "var USERS = {};", "var MARK = '';", "var WORKER = '';"):
        if marker not in source:
            raise ValueError(f"{NJS_SOURCE}: line '{marker}' not found")
    source = source.replace("var USERS = {};", "var USERS = " + json.dumps(user_pages(script_apps), ensure_ascii=True)
                            + ";", 1)
    source = source.replace("var APPS = {};", "var APPS = " + json.dumps(script_apps, ensure_ascii=True) + ";", 1)
    source = source.replace("var WORKER = '';", "var WORKER = " + json.dumps(worker, ensure_ascii=True) + ";", 1)
    return source.replace("var MARK = '';", f"var MARK = '{mark}';", 1)


SHIM_MARK = 'var MARK = "";'


SHIM_WORKER = 'var WORKER_SOURCE = "";'


def page_script(source, mark, worker=""):
    """web/shim.js with the mark and the text of web/worker.js: the copy nginx
    serves."""
    for line in (SHIM_MARK, SHIM_WORKER):
        if line not in source:
            raise ValueError(f"{WEB}/shim.js: line '{line}' not found")
    source = source.replace(SHIM_MARK, f'var MARK = "{mark}";', 1)
    return source.replace(SHIM_WORKER, "var WORKER_SOURCE = " + json.dumps(worker, ensure_ascii=True) + ";", 1)


def mark_key(path=MARK_KEY):
    """A random key of this installation, kept from one start to the next. When
    it cannot be kept, a new one each time: the mark then changes at each start."""
    try:
        with open(path, "rb") as handle:
            key = handle.read()
        if len(key) == 32:
            return key
    except OSError:
        pass
    key = os.urandom(32)
    try:
        with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as handle:
            handle.write(key)
    except OSError as error:
        log(f"{path} not written ({error})")
    return key


def make_mark(options, source, key):
    """Changes with the configuration and with the code of the add-on. Every
    account can read it: made with the key, it says nothing of the
    configuration, which holds addresses and secrets."""
    with open(__file__, "rb") as handle:
        own = handle.read()
    seed = json.dumps(options, sort_keys=True).encode() + source.encode() + own
    return "sd" + hmac.new(key, seed, hashlib.sha256).hexdigest()[:10]


def write_pages(pages, folder=SHELL_DIR):
    """The tabs pages nginx serves, each replaced at once."""
    os.makedirs(folder, exist_ok=True)
    os.chmod(folder, 0o755)
    for file, page in pages.items():
        path = os.path.join(folder, file)
        with open(path + ".tmp", "w", encoding="utf-8") as handle:
            handle.write(page)
        os.chmod(path + ".tmp", 0o644)
        os.replace(path + ".tmp", path)


def save_tabs(body, row, path=TABS, folder=SHELL_DIR):
    """Keeps the settings of the row of tabs sent by the page and draws the
    pages again. Raises ValueError when they are refused."""
    tabs = clean_tabs(json.loads(body), row["ids"])
    with open(path + ".tmp", "w", encoding="utf-8") as handle:
        json.dump(tabs, handle, ensure_ascii=False)
    os.replace(path + ".tmp", path)
    write_pages(row["draw"](tabs), folder)
    return tabs


def tabs_handler(row, path=TABS, folder=SHELL_DIR):
    """What answers behind /side_door_tabs. nginx only lets the administrators
    in (see TABS_LOCATION)."""
    lock = threading.Lock()

    class Handler(http.server.BaseHTTPRequestHandler):
        timeout = 10

        def do_POST(self):
            try:
                # A page of another site cannot send this type without being asked first
                if self.headers.get_content_type() != "application/json":
                    raise ValueError("not JSON")
                length = int(self.headers.get("Content-Length") or 0)
                if not 0 < length <= MAX_SETTINGS:
                    raise ValueError("wrong length")
                body = self.rfile.read(length)
                with lock:
                    answer, status = save_tabs(body, row, path, folder), 200
            except ValueError as error:
                answer, status = {"error": str(error)}, 400
            except OSError as error:
                log(f"folders of the tabs not saved ({error})")
                answer, status = {"error": "not saved"}, 500
            data = json.dumps(answer).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    return Handler


def serve_tabs(row, address=TABS_SOCKET):
    """Listens on a socket file only nginx, in this container, can reach."""
    class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
        daemon_threads = True

    if os.path.exists(address):
        os.remove(address)
    server = Server(address, tabs_handler(row))
    # nginx answers from another account of the container
    os.chmod(address, 0o666)
    threading.Thread(target=server.serve_forever, daemon=True).start()


def leave(signum, frame):
    os._exit(0)


def main():
    # Looking at the apps may take a few seconds: a stop asked meanwhile must
    # not be ignored (run_nginx takes over once nginx runs)
    for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGQUIT):
        signal.signal(signum, leave)
    try:
        with open(OPTIONS, encoding="utf-8") as handle:
            options = json.load(handle)
    except (OSError, ValueError) as error:
        log(f"options not readable ({error}): default values")
        options = {}
    with open(NJS_SOURCE, encoding="utf-8") as handle:
        source = handle.read()
    with open(os.path.join(WEB, "worker.js"), encoding="utf-8") as handle:
        worker = handle.read()
    with open(os.path.join(WEB, "shim.js"), encoding="utf-8") as handle:
        shim = handle.read()
    # The scripts given to the browser count too: what it kept of an app is
    # dropped when one of them changes (see web/shim.js)
    mark = make_mark(options, source + worker + shim, mark_key())
    mode = auto_mode(options)
    row = {}
    conf, script_apps, shell, message = build(options, mark, probe=lambda apps: detect(apps, mode), row=row)
    with open(CONF, "w", encoding="utf-8") as handle:
        handle.write(conf)
    with open(NJS, "w", encoding="utf-8") as handle:
        handle.write(script(source, script_apps, mark, worker))
    os.makedirs(GENERATED, exist_ok=True)
    with open(os.path.join(GENERATED, "shim.js"), "w", encoding="utf-8") as handle:
        handle.write(page_script(shim, mark, worker))
    os.chmod(GENERATED, 0o755)
    os.chmod(os.path.join(GENERATED, "shim.js"), 0o644)
    if shell:
        write_pages(row["draw"](load_tabs(row["ids"])))
    log(message)
    if "--check" in sys.argv:
        os.execvp("nginx", ["nginx", "-t", "-c", CONF])
    if shell:
        serve_tabs(row)
    sys.exit(run_nginx())


# What follows "?" in an address: it may hold a token of the app
PARAMETERS = re.compile(r"\?[^\s\"']*")
# The address of Home Assistant: a log is often shown in public to get help
HOME_ADDRESS = re.compile(r', (?:host|referrer): "[^"]*"')


def discreet_line(line):
    """A line of nginx as the log may show it."""
    return PARAMETERS.sub("?...", HOME_ADDRESS.sub("", line))


def run_nginx():
    """Runs nginx and relays what it says (see discreet_line): nginx writes
    whole addresses in its error messages."""
    child = subprocess.Popen(["nginx", "-c", CONF], stderr=subprocess.PIPE, text=True, errors="replace")

    def stop(signum, frame):
        child.send_signal(signal.SIGTERM)

    # Run as process 1, this script dies of no signal it does not catch. The
    # nginx image stops its containers with SIGQUIT: left alone, it was
    # ignored and the container was killed after 10 s, in error.
    for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGQUIT):
        signal.signal(signum, stop)
    for line in child.stderr:
        sys.stderr.write(discreet_line(line))
        sys.stderr.flush()
    return child.wait()


if __name__ == "__main__":
    main()
