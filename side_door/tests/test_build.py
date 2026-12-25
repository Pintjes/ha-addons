# © 2026 Pintjes. All rights reserved. See LICENSE.
"""What run.py writes from the options: nginx configuration, tabs page, log.

Run from the repository: python -m unittest discover -s side_door/tests -p "test_build.py"
"""
import contextlib
import http.client
import http.server
import importlib.util
import io
import json
import os
import pathlib
import random
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("run", HERE.parent / "run.py")
run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run)

A = {"name": "Immo", "url": "http://192.168.1.10:8000"}
B = {"name": "Plex", "url": "http://192.168.1.20:32400", "start": "web/index.html"}


def build(options, dns=()):
    """(configuration, apps of the script, tabs page, message, log)."""
    said = io.StringIO()
    with contextlib.redirect_stdout(said):
        conf, apps, shell, message = run.build(options, "sdtest", list(dns))
    return conf, apps, shell, message, said.getvalue()


class Build(unittest.TestCase):
    def test_nothing_set(self):
        conf, apps, shell, message, _ = build({})
        self.assertIn("not_configured", conf)
        self.assertNotIn("proxy_pass", conf)
        self.assertEqual(apps, {})
        self.assertIsNone(shell)

    def test_refused_addresses(self):
        for bad in ["192.168.1.10:8000", "ftp://x", "http://u:p@h/", "http://h/?a=1", "http://h/a;b",
                    "http://h/$x", "http://"]:
            self.assertNotIn("proxy_pass", build({"target_url": bad})[0], bad)
            self.assertNotIn("proxy_pass", build({"apps": [{"name": "X", "url": bad}]})[0], bad)

    def test_password_of_a_refused_address_is_not_logged(self):
        for options in ({"target_url": "http://user:s3cret@host/"}, {"apps": [{"name": "", "url": "http://user:s3cret@host/"}]}):
            said = build(options)[4]
            self.assertNotIn("s3cret", said)
            self.assertIn("//***@host", said)

    def test_single_app(self):
        conf, apps, shell, _, _ = build({"target_url": A["url"], "rewrite_prefixes": ['data-url="', "pri$x", ""]})
        self.assertIsNone(shell)
        for line in ["location / {", "proxy_pass http://192.168.1.10:8000/;", "set $sd_app 1;",
                     "proxy_redirect / $sd_prefix/;", "proxy_cookie_path / $sd_prefix/;",
                     "js_header_filter sd.headers;", "js_body_filter sd.body buffer_type=buffer;"]:
            self.assertIn(line, conf)
        self.assertNotIn("%(", conf)
        self.assertEqual(apps["1"]["prefixes"], run.PREFIXES + ['data-url="', "pri$x"])
        self.assertEqual(conf, build({"apps": [A]})[0])

    def test_several_apps(self):
        conf, apps, shell, _, _ = build({"target_url": "http://ignored:1", "apps": [
            A, {"name": "<b>NAS & co</b>", "url": "https://nas.lan/app", "inject_script": True},
            dict(A, url="http://10.0.0.5"), {"name": "x", "url": "nope"}]})
        for line in ["location = / {", "location /app/immo/ {", "location /app/b-nas-co-b/ {",
                     "location /app/immo-2/ {", "proxy_pass https://nas.lan/app/;",
                     "proxy_redirect /app/ $sd_prefix/app/b-nas-co-b/;", "set $sd_app 3;"]:
            self.assertIn(line, conf)
        self.assertNotIn("ignored", conf)
        self.assertNotIn("nope", conf)
        self.assertEqual(apps["2"], {"path": "/app/b-nas-co-b/", "base": "/app/", "own": "https://nas.lan/app/",
                                     "rewrite": True, "inject": True, "prefixes": run.PREFIXES, "workers": True, "users": []})
        self.assertIn('data-app="b-nas-co-b" data-start="">&lt;b&gt;NAS &amp; co&lt;/b&gt;</button>', shell)
        self.assertEqual(shell.count("data-app="), 3)
        self.assertNotIn("%%", shell)

    def test_hidden_app_is_not_relayed_and_moves_nothing(self):
        reference = build({"apps": [A, B, dict(A, url="http://10.0.0.5")]})[0]
        conf, apps, shell, message, _ = build({"apps": [A, dict(B, hidden=True, headers="X-T: secret"),
                                                        dict(A, url="http://10.0.0.5")]})
        self.assertIn("location /app/immo-2/ {", conf)
        self.assertNotIn("/app/plex/", conf)
        self.assertNotIn("32400", conf)
        self.assertNotIn("X-T", conf)
        self.assertEqual(set(apps), {"1", "3"})
        self.assertNotIn('data-app="plex"', shell)
        self.assertIn("(hidden: Plex)", message)
        self.assertEqual(build({"apps": [A, dict(B, hidden=False), dict(A, url="http://10.0.0.5")]})[0], reference)
        self.assertIn("every app is hidden", build({"apps": [dict(A, hidden=True)]})[3])

    def test_start_page(self):
        conf, _, shell, _, said = build({"apps": [A, dict(B, start="/web/index.html"),
                                                  {"name": "Bad", "url": "http://b", "start": 'x"><script>'}]})
        self.assertIn('data-app="plex" data-start="web/index.html">Plex</button>', shell)
        self.assertIn('data-app="bad" data-start="">', shell)
        self.assertIn("start page", said)
        conf = build({"apps": [B]})[0]
        self.assertIn("return 302 $sd_prefix/web/index.html;", conf)

    def test_headers_reach_nginx_but_not_the_log(self):
        conf, _, _, _, said = build({"apps": [A, {"name": "Gate", "url": "https://g.example", "headers":
                                                  "CF-Access-Client-Id: abc.access | CF-Access-Client-Secret: s3cr3t"
                                                  ' | Host: evil | Bad Name: x | X-Q: a"b | X-V: $var | nocolon'}]})
        self.assertIn('proxy_set_header CF-Access-Client-Id "abc.access";', conf)
        self.assertIn('proxy_set_header CF-Access-Client-Secret "s3cr3t";', conf)
        for refused in ["evil", "$var", 'a"b', "Bad Name"]:
            self.assertNotIn(refused, conf)
        self.assertNotIn("s3cr3t", said)
        self.assertIn("sends the headers CF-Access-Client-Id, CF-Access-Client-Secret", said)

    def test_ingress_path_is_read_from_either_header_and_told_to_the_app_once(self):
        conf = build({"apps": [A]})[0]
        self.assertIn("map $http_x_forwarded_prefix $sd_prefix {", conf)
        self.assertIn("default $http_x_forwarded_prefix;", conf)
        self.assertIn("''      $http_x_ingress_path;", conf)
        self.assertIn('proxy_set_header X-Forwarded-Prefix "";', conf)
        self.assertIn("proxy_set_header X-Ingress-Path $sd_prefix;", conf)
        # Nothing else reads the older header
        self.assertEqual(conf.count("$http_x_ingress_path"), 1)
    def test_hide_proxy(self):
        self.assertIn("proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;", build({"apps": [A]})[0])
        conf = build({"apps": [dict(A, hide_proxy=True)]})[0]
        self.assertIn('proxy_set_header X-Forwarded-For "";', conf)
        self.assertNotIn("$proxy_add_x_forwarded_for", conf)

    def test_the_cookies_sent_to_an_app_are_filtered(self):
        conf = build({"apps": [A, B, {"name": "Gate", "url": "http://g", "headers": "cookie: pass=1"}]})[0]
        self.assertIn("js_set $sd_app_cookie sd.appCookies;", conf)
        for app_id_ in ("immo", "plex"):
            self.assertEqual(self.location(conf, app_id_).count("proxy_set_header Cookie $sd_app_cookie;"), 1)
        # A "Cookie" of 'headers' replaces them all: never two lines
        gate = self.location(conf, "gate")
        self.assertEqual(gate.lower().count("proxy_set_header cookie "), 1)
        self.assertIn('proxy_set_header cookie "pass=1";', gate)
        # Every location relayed to an app carries one of the two
        self.assertEqual(conf.count("proxy_pass "), conf.lower().count("proxy_set_header cookie "))

    def test_every_way_to_an_app_is_guarded(self):
        guard = 'if ($sd_allowed != "1") {\n                return 403;\n            }\n'
        for options in ({"apps": [A, B, {"name": "Named", "url": "https://nas.example/x/", "users": "alice"}]},
                        {"apps": [B]}, {"target_url": A["url"]}):
            conf = build(options, ["127.0.0.11"])[0]
            # One guard before each relay, and one before the redirection to
            # the start page of a single app; nothing may come before it
            blocks = re.findall(r"\n        location ([^\n]*?) \{\n(.*?)\n        \}\n", conf, re.S)
            relayed = [body for name, body in blocks if "proxy_pass " in body or "return 30" in body or "/app/" in name]
            self.assertGreaterEqual(len(relayed), 1)
            for body in relayed:
                self.assertIn(guard, body)
                before = body[:body.index(guard)]
                self.assertRegex(before.strip(), r"^(# Which app of njs/side_door\.js this is\s+)?set \$sd_app \d+;"
                                                 r"(\s+# First of all: who may reach it)?$")

    def test_the_names_of_the_apps_cannot_be_guessed(self):
        # With or without the final "/", known or unknown, the same question
        # comes first: who is looking
        conf = build({"apps": [dict(A, users="alice"), B]})[0]
        for app_id_ in ("immo", "plex"):
            self.assertIn(f"location = /app/{app_id_} {{", conf)
            self.assertIn(f"return 301 $sd_prefix/app/{app_id_}/$is_args$args;", conf)
        self.assertIn("location /app/ {\n            set $sd_app 0;", conf)
        self.assertNotIn("location /app/ {", build({"apps": [A]})[0])

    def test_an_app_cannot_send_nginx_to_another_app(self):
        # An internal redirection would reuse the answer "allowed" nginx keeps
        # for the whole request
        conf = build({"apps": [dict(A, users="alice"), B]})[0]
        self.assertEqual(conf.count("proxy_pass "), conf.count("proxy_ignore_headers X-Accel-Redirect;"))

    def test_each_account_gets_its_own_tabs_page_without_the_report(self):
        pages = {}
        options = {"apps": [dict(A, users="alice"), dict(B, users="alice, bob"),
                            {"name": "Private", "url": "http://10.9.9.9", "headers": "X-Key: s3cr3t"},
                            {"name": "Gone", "url": "http://g", "users": "carol", "hidden": True}]}
        with contextlib.redirect_stdout(io.StringIO()):
            _, apps, admin, message = run.build(options, "sdtest", [], pages=pages)
        users = run.user_pages(apps)
        self.assertEqual(sorted(users), ["alice", "bob"])
        self.assertEqual(sorted(pages), sorted(users.values()))
        alice, bob = pages[users["alice"]], pages[users["bob"]]
        self.assertEqual(re.findall(r'data-app="([a-z-]+)"', alice), ["immo", "plex"])
        self.assertEqual(re.findall(r'data-app="([a-z-]+)"', bob), ["plex"])
        self.assertEqual(re.findall(r'data-app="([a-z-]+)"', admin), ["immo", "plex", "private"])
        for page in (alice, bob):
            for private in ("Private", "10.9.9.9", "192.168.1.", "X-Key", "s3cr3t", 'class="app"', "auto_settings:"):
                self.assertNotIn(private, page)
            self.assertIn('class="info" hidden', page)
        self.assertNotIn('class="info" hidden', admin)
        self.assertIn("administrators and alice, bob", admin)
        self.assertIn("administrators only", admin)
        self.assertEqual(apps["3"]["users"], [])
        self.assertIn("var USERS = {\"alice\": \"" + users["alice"],
                      run.script((HERE.parent / "njs" / "side_door.js").read_text(encoding="utf-8"), apps))

    def test_every_setting_of_an_app_has_a_name_and_a_help_in_the_form(self):
        config = (HERE.parent / "config.yaml").read_text(encoding="utf-8")
        schema = config[config.index("  apps:\n    - name: str\n"):config.index("  rewrite_prefixes:\n    - str")]
        settings = re.findall(r"^      ([a-z_]+): ", schema, re.M) + ["name"]
        # In every language of the form, not only in English
        languages = sorted((HERE.parent / "translations").glob("*.yaml"))
        self.assertEqual([file.name for file in languages], ["en.yaml", "fr.yaml"])
        for file in languages:
            words = file.read_text(encoding="utf-8")
            self.assertIn("    fields:\n", words, file.name)
            fields = words[words.index("    fields:\n"):words.index("  rewrite_prefixes:\n")]
            self.assertEqual(sorted(re.findall(r"^      ([a-z_]+):\n        name: .+\n        description: .+$",
                                               fields, re.M)), sorted(settings), file.name)

    def test_a_suggestion_comes_with_the_line_to_copy(self):
        for setting, line in (("hide_proxy", "hide_proxy: true"), ("verify_tls", 'verify_tls: "off"'),
                              ("headers", 'headers: "Header-Name: value"')):
            made = run.hint(setting, "seen", "advice", "warning")
            self.assertEqual(made["copy"], line)
            self.assertTrue(made["line"].endswith("To set it, add to the entry of this app: " + line))
            page = run.report_page({"state": "apply", "apps": [
                {"name": "A", "settings": [], "verdict": "x", "hints": [made]}]})
            self.assertIn("<code>" + run.html.escape(line) + "</code>", page)
        # Nothing to follow, nothing to copy
        self.assertEqual(run.hint("hide_proxy", "not checked")["copy"], "")
        self.assertNotIn("<code>", run.report_page({"state": "apply", "apps": [
            {"name": "A", "settings": [], "verdict": "x", "hints": [run.hint("hide_proxy", "not checked")]}]}))

    def test_sharing_says_what_it_gives_away(self):
        message = build({"apps": [dict(A, users="alice", hide_proxy=True, headers="X-Key: s3cr3t"), B]})[3]
        self.assertIn("shared with alice and hide_proxy on", message)
        self.assertIn("their requests carry the headers of this app too", message)
        self.assertNotIn("s3cr3t", message)
        self.assertNotIn("shared with", build({"apps": [dict(A, hide_proxy=True), B]})[3])

    def location(self, conf, app_id):
        """The block of an app in the configuration."""
        start = conf.index(f"location /app/{app_id}/ {{")
        return conf[start:conf.index("\n        }\n", start)]

    def test_settings_are_per_app(self):
        conf, apps, _, message, _ = build({"apps": [
            A, dict(B, hide_proxy=True), {"name": "Raw", "url": "http://h", "rewrite": False, "inject_script": False}]})
        immo, plex, raw = self.location(conf, "immo"), self.location(conf, "plex"), self.location(conf, "raw")
        self.assertIn("$proxy_add_x_forwarded_for", immo)
        self.assertIn('proxy_set_header X-Forwarded-For "";', plex)
        self.assertIn("proxy_redirect", immo)
        self.assertNotIn("proxy_redirect", raw)
        # The script is injected unless it is turned off
        self.assertEqual([apps[n]["inject"] for n in "123"], [True, True, False])
        self.assertEqual([apps[n]["rewrite"] for n in "123"], [True, True, False])
        self.assertIn("Plex -> http://192.168.1.20:32400/ [relay hidden]", message)
        self.assertIn("Raw -> http://h/ [paths not rewritten, script not injected]", message)
        self.assertIn("Immo -> http://192.168.1.10:8000/,", message)

    def test_log_says_every_setting_and_where_it_comes_from(self):
        _, _, _, message, _ = build({"apps": [
            A,
            dict(B, hide_proxy=False, headers="X-Token: secret-value"),
            {"name": "Lan", "url": "https://192.168.1.1", "verify_tls": "auto"},
            {"name": "Named", "url": "https://app.example.com"}]})
        lines = {line.split("] ", 1)[1].split(": ", 1)[0]: line for line in message.split("\n")[1:]}
        self.assertEqual(lines["Immo"].split(": ", 1)[1],
                         "start - (default); rewrite on (default); inject_script on (default); "
                         "hide_proxy off (default); service_worker auto (default); device auto (default); "
                         "headers - (default); "
                         "users administrators only (default)")
        # An explicit "off" is a value written by the user, not the default
        self.assertIn("start web/index.html (set)", lines["Plex"])
        self.assertIn("hide_proxy off (set)", lines["Plex"])
        self.assertIn("headers X-Token (set)", lines["Plex"])
        self.assertIn("verify_tls auto -> certificate not checked (set)", lines["Lan"])
        self.assertIn("verify_tls auto -> certificate checked (default)", lines["Named"])
        # Never the value of a header
        self.assertNotIn("secret-value", message)

    def test_device_sets_the_user_agent_of_one_app_only(self):
        conf, _, _, message, said = build({"apps": [
            A, dict(B, device="desktop"), {"name": "Phone", "url": "http://p", "device": "Mobile"},
            {"name": "Own", "url": "http://o", "device": "desktop", "headers": "user-agent: Mine/1.0"},
            {"name": "Odd", "url": "http://d", "device": "tablet"}]})
        sent = "proxy_set_header User-Agent "
        # Left out, "auto" or not understood: the User-Agent of the browser goes through
        self.assertNotIn(sent, self.location(conf, "immo"))
        self.assertNotIn(sent, self.location(conf, "odd"))
        self.assertIn("device 'tablet' ignored (auto, desktop or mobile)", said)
        self.assertEqual(self.location(conf, "plex").count(sent), 1)
        self.assertIn(sent + '"' + run.DEVICES["desktop"] + '";', self.location(conf, "plex"))
        self.assertIn(sent + '"' + run.DEVICES["mobile"] + '";', self.location(conf, "phone"))
        self.assertIn("Windows", run.DEVICES["desktop"])
        self.assertNotIn("Mobile", run.DEVICES["desktop"])
        self.assertIn("Mobile", run.DEVICES["mobile"])
        # A User-Agent written in 'headers' stays, alone
        self.assertEqual(self.location(conf, "own").count(sent), 0)
        self.assertEqual(self.location(conf, "own").count('proxy_set_header user-agent "Mine/1.0";'), 1)
        self.assertIn("Plex -> http://192.168.1.20:32400/ [shown as desktop]", message)
        self.assertIn("Phone -> http://p/ [shown as mobile]", message)
        self.assertIn("Own -> http://o/,", message)
        self.assertIn("device desktop (set)", message)
        self.assertIn("device mobile (set)", message)
        self.assertIn("device auto (default)", message)
        # The value goes into the configuration of nginx between quotes
        for value in run.DEVICES.values():
            self.assertRegex(value, r'^[\x20-\x7e]+$')
            self.assertFalse(any(c in value for c in '"$\\{}'))
        self.assertEqual(build({"apps": [A]})[0], build({"apps": [dict(A, device="auto")]})[0])

    def test_configuration_does_not_depend_on_where_a_setting_comes_from(self):
        # Written as the default or left out: the same nginx configuration
        plain = build({"apps": [A]})[0]
        written = build({"apps": [dict(A, rewrite=True, inject_script=True, hide_proxy=False, verify_tls="auto")]})[0]
        self.assertEqual(plain, written)

    def test_old_options_of_the_whole_add_on_are_ignored(self):
        conf, apps, _, _, _ = build({"apps": [A], "inject_script": False, "hide_proxy": True, "rewrite_paths": False})
        self.assertTrue(apps["1"]["inject"])
        self.assertTrue(apps["1"]["rewrite"])
        self.assertIn("$proxy_add_x_forwarded_for", conf)

    def test_certificate(self):
        conf = build({"apps": [
            {"name": "Lan", "url": "https://192.168.1.1"},
            {"name": "Named", "url": "https://plex.example.com"},
            {"name": "Self", "url": "https://nas.local", "verify_tls": "off"},
            {"name": "Forced", "url": "https://10.0.0.9", "verify_tls": "on"},
            {"name": "Plain", "url": "http://10.0.0.8"},
            {"name": "Odd", "url": "https://odd.example", "verify_tls": "maybe"}]})[0]
        checked = "proxy_ssl_verify on;\n            proxy_ssl_trusted_certificate /etc/ssl/certs/ca-certificates.crt;"
        self.assertIn("proxy_ssl_verify off;", self.location(conf, "lan"))
        self.assertIn(checked, self.location(conf, "named"))
        self.assertIn("proxy_ssl_name plex.example.com;", self.location(conf, "named"))
        self.assertIn("proxy_ssl_verify off;", self.location(conf, "self"))
        self.assertIn(checked, self.location(conf, "forced"))
        self.assertNotIn("proxy_ssl_verify", self.location(conf, "plain"))
        self.assertIn(checked, self.location(conf, "odd"))

    def test_certificate_of_a_name_looked_up_at_each_use(self):
        conf = build({"apps": [A, {"name": "R", "url": "https://remote.example"}]}, ["172.30.32.3"])[0]
        block = self.location(conf, "r")
        self.assertIn("proxy_ssl_verify on;", block)
        self.assertEqual(block.count("proxy_ssl_name remote.example;"), 1)

    def test_host_name_is_looked_up_at_each_use(self):
        conf = build({"apps": [A, {"name": "R", "url": "https://remote.example/x"}]}, ["172.30.32.3", "[fd00::1]"])[0]
        self.assertIn("    resolver 172.30.32.3 [fd00::1] ipv6=off valid=30s;", conf)
        block = self.location(conf, "r")
        self.assertIn("set $sd_target_2 https://remote.example;", block)
        self.assertIn('rewrite "(?s)^/app/r/(.*)$" /x/$1 break;', block)
        self.assertIn("proxy_pass $sd_target_2;", block)
        self.assertIn("proxy_pass http://192.168.1.10:8000/;", self.location(conf, "immo"))

    def test_without_dns_server_a_name_is_looked_up_at_the_start(self):
        conf, _, _, _, said = build({"apps": [A, {"name": "R", "url": "https://remote.example/x"}]})
        self.assertNotIn("resolver", conf)
        self.assertIn("proxy_pass https://remote.example/x/;", conf)
        self.assertIn("no DNS server found", said)

    def test_no_resolver_when_every_app_is_given_by_address(self):
        self.assertNotIn("resolver", build({"apps": [A, B]}, ["172.30.32.3"])[0])

    def test_name_servers_of_the_system(self):
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".conf", delete=False) as handle:
            handle.write("# comment\nnameserver 172.30.32.3\nnameserver fe80::1%eth0\nnameserver bad\noptions ndots:0\n")
        try:
            self.assertEqual(run.name_servers(handle.name), ["172.30.32.3", "[fe80::1]"])
        finally:
            pathlib.Path(handle.name).unlink()
        self.assertEqual(run.name_servers("/does/not/exist"), [])

    def test_log_of_nginx_loses_the_parameters_of_addresses(self):
        line = '[error] connect() failed, request: "GET /app/p/hubs?type=2&X-Plex-Token=SECRET HTTP/1.1", ' \
               'upstream: "https://[2606::1]:443/hubs?X-Plex-Token=SECRET", host: "ha.example.org:8123", ' \
               'referrer: "https://ha.example.org:8123/api/hassio_ingress/TOKEN/x?app=Plex"\n'
        clean = run.discreet_line(line)
        self.assertNotIn("SECRET", clean)
        self.assertEqual(clean.count("?..."), 2)
        # A log is shown in public to get help: not the address of Home Assistant
        self.assertNotIn("ha.example.org", clean)
        self.assertNotIn("TOKEN", clean)
        self.assertIn("2606::1", clean)
        self.assertTrue(clean.endswith('"\n'))

    def test_way_back_from_a_login_never_leaves_the_app(self):
        shell = build({"apps": [A, B]})[2]
        self.assertIn("plain = decodeURIComponent(page)", shell)

    def test_script_receives_the_apps_and_the_mark(self):
        source = (HERE.parent / "njs" / "side_door.js").read_text(encoding="utf-8")
        _, apps, _, _, _ = build({"apps": [A, B]})
        out = run.script(source, apps, "sdtest", 'var a = "</b>\\n";')
        self.assertIn('var APPS = {"1"', out)
        self.assertIn("var MARK = 'sdtest';", out)
        self.assertIn('var WORKER = "var a = \\"</b>\\\\n\\";";', out)
        key = b"k" * 32
        self.assertNotEqual(run.make_mark({"a": 1}, source, key), run.make_mark({"a": 2}, source, key))
        # Made with the key of the installation: the same options give another
        # mark elsewhere, so it says nothing of them
        self.assertEqual(run.make_mark({"a": 1}, source, key), run.make_mark({"a": 1}, source, key))
        self.assertNotEqual(run.make_mark({"a": 1}, source, key), run.make_mark({"a": 1}, source, b"x" * 32))

    def test_the_key_of_the_mark_is_kept(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "mark_key")
            key = run.mark_key(path)
            self.assertEqual(len(key), 32)
            self.assertEqual(run.mark_key(path), key)
            pathlib.Path(path).write_bytes(b"short")
            self.assertEqual(len(run.mark_key(path)), 32)
            # Not writable: a new key, and no failure
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(len(run.mark_key(os.path.join(folder, "none", "k"))), 32)

    def test_script_of_the_pages_receives_the_mark(self):
        source = (HERE.parent / "web" / "shim.js").read_text(encoding="utf-8")
        out = run.page_script(source, "sdtest", 'var a = "</b>\n";')
        self.assertIn('var MARK = "sdtest";', out)
        self.assertIn('var WORKER_SOURCE = "var a = \\"</b>\\n\\";";', out)
        self.assertRaises(ValueError, run.page_script, "no such line", "sdtest")
        conf = build({"apps": [A]})[0]
        self.assertIn("location = /side_door_shim.js {\n            root /tmp/side_door_scripts;", conf)
        self.assertIn("location = /side_door_worker.js {", conf)

    def test_service_workers_can_be_turned_off_for_an_app(self):
        _, apps, _, message, said = build({"apps": [A, dict(B, service_worker="off"),
                                                     {"name": "Odd", "url": "http://h", "service_worker": "maybe"}]})
        self.assertEqual([apps[n]["workers"] for n in "123"], [True, False, True])
        self.assertIn("service workers off]", message)
        self.assertIn("service_worker off (set)", message)
        self.assertIn("service_worker auto (default)", message)
        self.assertIn("service_worker 'maybe' ignored", said)


INGRESS = "/api/hassio_ingress/TOKEN"
SHIM = "https://ha.test" + INGRESS + "/side_door_shim.js"


def node(script, text=""):
    done = subprocess.run([shutil.which("node"), str(HERE / script)], input=text, capture_output=True,
                          text=True, encoding="utf-8", timeout=60)
    if done.returncode:
        raise AssertionError(done.stderr)
    return json.loads(done.stdout)


@unittest.skipUnless(shutil.which("node"), "node is needed to run the scripts")
class Answers(unittest.TestCase):
    """What njs/side_door.js does to the answer of an app (run with node)."""

    def answer(self, headers=None, chunks=("<html><head></head></html>",), entry=None, status=200, asked=None,
               uri=None, several=False, options=None, **variables):
        source = (HERE.parent / "njs" / "side_door.js").read_text(encoding="utf-8")
        apps = build(dict({"apps": [dict(A, **(entry or {}))] + ([B] if several else [])}, **(options or {})))[1]
        known = {"sd_app": "1", "sd_prefix": INGRESS, "sd_public": "https://ha.test", "sd_plain": "0"}
        return node("njs_harness.mjs", json.dumps({
            "source": run.script(source, apps, "sdtest", "/* WORKER SCRIPT */"), "status": status,
            "asked": asked or {}, "variables": dict(known, **variables), "uri": uri,
            "headers": dict({"Content-Type": "text/html", "ETag": '"abc"'}, **(headers or {})),
            "chunks": list(chunks)}))

    def policy(self, text, **kwargs):
        """(policy sent to the browser, nonce of the injected tag, whole answer)."""
        out = self.answer({"Content-Security-Policy": text}, **kwargs)
        tag = re.search(r'side_door_shim\.js"[^>]*?(?: nonce="([^"]*)")?></script>', out["body"])
        return out["headers"].get("Content-Security-Policy"), tag and tag.group(1), out

    def who(self, headers, entry=None):
        """(may reach the app, tabs page) for a request with these headers."""
        out = self.answer(entry=entry, asked=headers)
        return out["allowed"], out["tabs"]

    def test_an_administrator_reaches_everything(self):
        for groups in ("system-admin", "system-users,system-admin", "system-admin, other"):
            self.assertEqual(self.who({"X-Remote-User-Groups": groups}), ("1", "index.html"), groups)

    def test_nobody_else_reaches_an_app_that_is_not_shared(self):
        for headers in ({}, {"X-Remote-User-Name": "alice"}, {"X-Remote-User-Id": "0123abc"},
                        {"X-Remote-User-Groups": "system-users", "X-Remote-User-Name": "alice"},
                        {"X-Remote-User-Groups": "system-admins,x-system-admin,SYSTEM-ADMIN,system-admin-no"},
                        # What only an administrator has is never taken from another header
                        {"X-Remote-User-Name": "system-admin", "X-Remote-User-Id": "system-admin",
                         "X-Remote-User-Display-Name": "system-admin"}):
            self.assertEqual(self.who(headers), ("", ""), headers)

    def test_a_shared_app_is_reached_by_the_accounts_written_only(self):
        entry = {"users": " Alice , zoé,, bob smith"}
        for name in ("alice", "ALICE", " alice ", "zoé", "bob smith"):
            allowed, tabs = self.who({"X-Remote-User-Groups": "system-users", "X-Remote-User-Name": name}, entry)
            self.assertEqual(allowed, "1", name)
            self.assertRegex(tabs, r"^user-\d\.html$", name)
        for name in ("", "alic", "alice2", "alice,zoé", "bob", "smith", "constructor", "__proto__",
                     "toString", "hasOwnProperty"):
            self.assertEqual(self.who({"X-Remote-User-Name": name}, entry), ("", ""), name)
        # The display name and the id are not names of accounts
        self.assertEqual(self.who({"X-Remote-User-Display-Name": "alice", "X-Remote-User-Id": "alice"}, entry)[0], "")

    def test_refused_without_the_groups_is_said_in_the_log(self):
        self.assertIn("2026.10.4", " ".join(self.answer()["said"]))
        self.assertEqual(self.answer(asked={"X-Remote-User-Groups": "system-users"})["said"], [])

    def test_an_app_never_gets_the_cookie_of_home_assistant(self):
        for sent, kept in [
                ("ingress_session=abc", ""),
                ("ingress_session=abc; app=1", "app=1"),
                ("app=1; ingress_session=abc; b=2", "app=1; b=2"),
                ("a=1;ingress_session=abc", "a=1"),
                ("ingress_session=abc; ingress_session=def; app=1", "app=1"),
                (" ingress_session = abc ;app=1", "app=1"),
                # Names of the apps, close or not, are theirs
                ("my_ingress_session=1; ingress_session2=2; Ingress_Session=3; v=ingress_session=4",
                 "my_ingress_session=1; ingress_session2=2; Ingress_Session=3; v=ingress_session=4"),
                ("", "")]:
            self.assertEqual(self.answer(asked={"Cookie": sent})["cookie"], kept, sent)
        self.assertEqual(self.answer()["cookie"], "")

    def test_an_app_cannot_set_the_cookie_of_home_assistant(self):
        out = self.answer({"Set-Cookie": ["ingress_session=x; Path=/", "app=1; Path=/"]})
        self.assertEqual(out["headers"]["Set-Cookie"], [f"app=1; Path={INGRESS}/"])
        out = self.answer({"Set-Cookie": ["ingress_session=x; Path=/"]})
        self.assertNotIn("Set-Cookie", out["headers"])
        out = self.answer({"Set-Cookie": ["=ingress_session=x; Path=/", " = ingress_session=y"]})
        self.assertNotIn("Set-Cookie", out["headers"])

    def test_cookies_with_a_name_the_browser_would_refuse_are_renamed(self):
        # As nginx gives them: "Path=/" already moved under the path of the app
        p = f"Path={INGRESS}/"
        sent = [f"__Secure-csrf=1; {p}; Secure; SameSite=None", f"__Host-id=2; {p}; Secure",
                "__secure-low=3; Secure", " __Host-sp=4; Secure", "plain=5; Secure", "x__Secure-y=6"]
        # Plain HTTP: no "Secure", so both kinds are renamed
        self.assertEqual(self.answer({"Set-Cookie": sent}, sd_plain="1")["headers"]["Set-Cookie"], [
            f"side_door.__Secure-csrf=1; {p}; SameSite=Lax", f"side_door.__Host-id=2; {p}",
            "side_door.__secure-low=3", "side_door.__Host-sp=4", "plain=5", "x__Secure-y=6"])
        # HTTPS: "__Secure-" is kept, "__Host-" never has the path it needs
        self.assertEqual(self.answer({"Set-Cookie": sent})["headers"]["Set-Cookie"], [
            f"__Secure-csrf=1; {p}; Secure; SameSite=None", f"side_door.__Host-id=2; {p}; Secure",
            "__secure-low=3; Secure", "side_door.__Host-sp=4; Secure", "plain=5; Secure", "x__Secure-y=6"])

    def test_paths_are_moved_as_the_regular_expression_did(self):
        """The paths after a prefix are cut with split (linear in njs): the
        answer is the one the regular expression gave, "prefix//host" kept."""
        tokens = ['href="', 'src="', "url(", 'url("', "/", "//", "app/", "x", '"', "'", " ", "(", "a/"]
        for seed in range(6):
            pick = random.Random(seed).choice
            text = "".join(pick(tokens) for _ in range(3000))
            for base, entry, extra in [("/", None, []), ("/app/", {"url": "http://192.168.1.10:8000/app/"}, []),
                                       ("/", None, ["/", "a/a"])]:
                expected = text
                for prefix in run.PREFIXES + extra:
                    expected = re.sub(re.escape(prefix + base) + ("(?!/)" if base == "/" else ""),
                                      lambda _: prefix + INGRESS + "/", expected)
                out = self.answer({"Content-Type": "application/javascript"}, [text, ""],
                                  entry=dict(entry or {}, inject_script=False),
                                  options={"rewrite_prefixes": extra} if extra else None)
                self.assertNotEqual(expected, text)
                self.assertEqual(out["body"], expected, (seed, base, extra))

    def test_the_script_comes_first_in_every_page(self):
        tag = re.escape(f'<script src="{INGRESS}/side_door_shim.js"') + "[^>]*></script>"
        for before, after in (("<html><head>", "<title>a</title></head></html>"), ("<!doctype html><HEAD lang=a>", "<p>"),
                              ("<!doctype html>\n<html>", "<body><p>"), ("<!DOCTYPE html>", "<title>a</title>"),
                              ("<!-- <head> --><html><!-- <p> -->", "<script>a</script>"), ("<p></p><head>", "</head>"),
                              ("<!doctype html><!--\n<head>\n-->", "<meta charset=utf-8>")):
            for chunks in ([before + after], (before + after).splitlines(True)):
                out = self.answer(chunks=chunks)["body"]
                self.assertRegex(out, "^" + re.escape(before) + tag + re.escape(after) + "$")
        # A piece of a page, asked by the app itself
        for text in ("<tr><td>1</td></tr>", "<header>a</header>", "plain"):
            self.assertEqual(self.answer(chunks=[text])["body"], text)

    def test_every_way_to_write_a_path_in_a_page_is_moved(self):
        one = INGRESS + "/"
        for text, expected in (
                ("<a href=/x>", "<a href=~x>"), ("<script src=/a.js></script>", "<script src=~a.js></script>"),
                ('<a class="b" HREF = "/x">', '<a class="b" HREF = "~x">'), ("<a href=/>", "<a href=~>"),
                ('<object data="/x.pdf">', '<object data="~x.pdf">'),
                ('<meta http-equiv="refresh" content="0; url=/x">', '<meta http-equiv="refresh" content="0; url=~x">'),
                ("<meta http-equiv=refresh content=\"5;URL='/x'\">", "<meta http-equiv=refresh content=\"5;URL='~x'\">"),
                ('<img srcset="/a.png 1x, /b.png 2x">', '<img srcset="~a.png 1x, ~b.png 2x">'),
                ("<img srcset='a.png 1x,/b.png 2x, //cdn.test/c.png 3x'>", "<img srcset='a.png 1x,~b.png 2x, //cdn.test/c.png 3x'>"),
                ('<script type="importmap">{"imports": {"a": "/a.js", "/b/": "/b/", "c": "./c.js"}}</script>',
                 '<script type="importmap">{"imports": {"a": "~a.js", "~b/": "~b/", "c": "./c.js"}}</script>')):
            out = self.answer(chunks=["<html><head></head><body>" + text + "</body></html>"])["body"]
            self.assertIn("<body>" + expected.replace("~", one) + "</body>", out, text)
        # Not a path of the app, or not in a tag: left as it is
        for text in ("<a href=//cdn.test/x>", "<a href=x/y>", '<a title="a data=1">', "<script>var data = /x/g, src=/y/;</script>"):
            self.assertIn("<body>" + text + "</body>", self.answer(chunks=["<html><head></head><body>" + text + "</body></html>"])["body"])
        # Cut in pieces, in a script and in an import map
        out = self.answer(chunks=['<script type="importmap">\n{"imports": {\n', '"a": "/a.js"}}\n</script>\n<script>\n',
                                  "data = /x/;\n</script>\n", "<a href=/x>\n"])["body"]
        self.assertIn(f'"a": "{one}a.js"', out)
        self.assertIn("data = /x/;", out)
        self.assertIn(f"<a href={one}x>", out)
        # An app under a folder of its server; moved once
        out = self.answer(chunks=['<a href=/app/x><a href="/app/y"><a href=/other>'], entry={"url": "http://192.168.1.10/app/"})["body"]
        self.assertEqual(out, f'<a href={one}x><a href="{one}y"><a href=/other>')

    def test_a_long_line_in_many_pieces_is_rewritten_without_being_copied_again_and_again(self):
        """A script on one line (16 MB in pieces of 4 KB): each piece was
        copied with all those before it, seconds of the only worker of nginx."""
        piece = 'a=fetch("/api/x");' + "b" * 82
        text = piece * (16 * 1024 * 1024 // len(piece))
        chunks = [text[n:n + 4096] for n in range(0, len(text), 4096)] + ["\n", ""]
        started = time.monotonic()
        out = self.answer({"Content-Type": "application/javascript"}, chunks)
        took = time.monotonic() - started
        self.assertEqual(out["body"], text.replace('fetch("/api/x")', f'fetch("{INGRESS}/api/x")') + "\n")
        self.assertLess(took, 8, f"{took:.1f} s")
        # Lines that end inside the pieces: each is sent as soon as it is whole
        out = self.answer({"Content-Type": "application/javascript"},
                          ['x=fetch("/a");\ny=fe', 'tch("/b");', '\nz=1', ''])
        self.assertEqual(out["body"], f'x=fetch("{INGRESS}/a");\ny=fetch("{INGRESS}/b");\nz=1')

    def test_a_cookie_never_reaches_beyond_the_path_of_its_app(self):
        """A "Path=" nginx did not move (rewrite off, or an app under a folder
        that names "/") would send the cookie to every other app."""
        def paths(sent, entry=None, **variables):
            return self.answer({"Set-Cookie": sent}, entry=entry, **variables)["headers"]["Set-Cookie"]
        own = f"{INGRESS}/"
        # Single app at "/", rewrite off: what the app writes is moved
        self.assertEqual(paths(["a=1; Path=/", "b=2; path=/x/y; HttpOnly", "c=3", "d=4; Path=relative",
                                f"e=5; Path={own}sub", f"f=6; Path={INGRESS}", "g=7; Path=/api/hassio_ingress/"],
                               entry={"rewrite": False}),
                         [f"a=1; Path={own}", f"b=2; path={own}x/y; HttpOnly", "c=3", "d=4; Path=relative",
                          f"e=5; Path={own}sub", f"f=6; Path={INGRESS}", f"g=7; Path={own}api/hassio_ingress/"])
        # An app under a folder: its own paths follow it, "/" stays in it
        folder = {"url": "http://192.168.1.10:8000/app/"}
        self.assertEqual(paths(["a=1; Path=/", "b=2; Path=/app/x", f"c=3; Path={own}x", "d=4; Path=/other/"],
                               entry=folder),
                         [f"a=1; Path={own}", f"b=2; Path={own}x", f"c=3; Path={own}x", f"d=4; Path={own}"])
        # A tab of a row of tabs: under the path of that tab
        tabs = self.answer({"Set-Cookie": ["a=1; Path=/"]}, several=True)
        self.assertEqual(tabs["headers"]["Set-Cookie"], [f"a=1; Path={INGRESS}/app/immo/"])

    def test_an_app_gets_its_renamed_cookies_under_their_own_names(self):
        sent = "side_door.__Secure-csrf=1; side_door.__Host-id=2; a=3; ingress_session=x; side_door.other=4"
        self.assertEqual(self.answer(asked={"Cookie": sent}, sd_plain="1")["cookie"],
                         "__Secure-csrf=1; __Host-id=2; a=3; side_door.other=4")
        # Over HTTPS the browser keeps the "__Secure-" cookie of the app: one
        # renamed in plain HTTP is left out
        self.assertEqual(self.answer(asked={"Cookie": sent + "; __Secure-csrf=9"})["cookie"],
                         "__Host-id=2; a=3; side_door.other=4; __Secure-csrf=9")

    def test_a_policy_that_lets_the_script_load_is_not_changed(self):
        for policy in ["default-src 'self'", "script-src 'self' 'unsafe-inline'", "default-src *",
                       "img-src 'none'", "default-src 'none'", "script-src 'none'; default-src https://x.example",
                       "default-src https://x.example; script-src-elem 'self'"]:
            with self.subTest(policy):
                sent, nonce, out = self.policy(policy + "; frame-ancestors 'none'")
                self.assertEqual(sent, policy)
                self.assertIsNone(nonce)
                self.assertTrue(out["headers"]["ETag"].startswith('W/"sdtest-'))

    def test_the_nonce_of_the_scripts_is_given_to_the_injected_script(self):
        # The nonce of the styles comes first: it is not the one of the scripts
        policy = "style-src 'nonce-STYLE'; script-src 'nonce-abc123=' 'strict-dynamic'"
        sent, nonce, out = self.policy(policy)
        self.assertEqual((sent, nonce), (policy, "abc123="))
        self.assertIn("ETag", out["headers"])

    def test_a_policy_of_fingerprints_gets_one_nonce_for_the_injected_script(self):
        for policy in ["script-src 'sha256-AAAA='", "default-src 'self'; script-src 'strict-dynamic' 'sha256-AAAA='",
                       "script-src 'self' 'strict-dynamic'"]:
            with self.subTest(policy):
                sent, nonce, out = self.policy(policy)
                self.assertRegex(nonce or "", r"^[A-Za-z0-9+/]{24}$")
                self.assertEqual(sent, f"{policy} 'nonce-{nonce}'")
                # Never brought back by an answer "not changed"
                self.assertEqual(out["headers"]["Cache-Control"], "no-store")
                self.assertNotIn("ETag", out["headers"])
        self.assertNotEqual(self.policy("script-src 'sha256-AAAA='")[1], self.policy("script-src 'sha256-AAAA='")[1])

    def test_a_policy_of_addresses_gets_the_address_of_the_script_alone(self):
        for policy in ["script-src https://cdn.example 'unsafe-inline'", "default-src https://cdn.example"]:
            with self.subTest(policy):
                sent, nonce, out = self.policy(policy)
                self.assertEqual((sent, nonce), (f"{policy} {SHIM}", None))
                self.assertNotIn("ETag", out["headers"])

    def test_without_the_address_of_home_assistant(self):
        # A nonce, unless it would switch 'unsafe-inline' off
        sent, nonce, _ = self.policy("script-src https://cdn.example", sd_public="")
        self.assertEqual(sent, f"script-src https://cdn.example 'nonce-{nonce}'")
        sent, nonce, out = self.policy("script-src https://cdn.example 'unsafe-inline'", sd_public="")
        self.assertEqual((sent, nonce), ("script-src https://cdn.example 'unsafe-inline'", None))
        self.assertIn("does not let the injected script load", out["warnings"][0])
        # An address that could add something to the policy is not written in it
        sent = self.policy("script-src https://cdn.example", sd_public="https://ha.test; script-src *")[0]
        self.assertNotIn("*", sent)

    def test_each_of_several_policies_lets_the_script_load(self):
        sent, nonce, _ = self.policy("script-src 'nonce-aaa', default-src https://x.example")
        self.assertEqual(nonce, "aaa")
        self.assertEqual(sent, f"script-src 'nonce-aaa', default-src https://x.example {SHIM}")

    def test_no_policy_is_completed_without_the_injected_script(self):
        policy = "script-src 'sha256-AAAA='"
        for kwargs in ({"entry": {"inject_script": False}}, {"headers": {"Content-Type": "application/json"}},
                       {"headers": {"Content-Type": "application/javascript"}}, {"status": 206}):
            with self.subTest(str(kwargs)):
                out = self.answer(dict({"Content-Security-Policy": policy}, **kwargs.pop("headers", {})), **kwargs)
                self.assertEqual(out["headers"]["Content-Security-Policy"], policy)
        # A policy that only reports refuses nothing: left as it is
        out = self.answer({"Content-Security-Policy-Report-Only": policy})
        self.assertEqual(out["headers"]["Content-Security-Policy-Report-Only"], policy)

    def test_a_policy_written_in_the_page(self):
        page = ('<html><head>\n<meta HTTP-EQUIV="Content-Security-Policy" content="default-src \'self\'; '
                'frame-ancestors \'none\'; script-src \'nonce-abc\'">\n'
                '<meta name="x" content="a; frame-ancestors b">\n'
                '<meta http-equiv="Content-Security-Policy" content="default-src &#39;self&#39;; '
                'frame-ancestors &#39;none&#39;">\n</head></html>')
        body = self.answer(chunks=[page])["body"]
        self.assertIn('content="default-src \'self\'; script-src \'nonce-abc\'">', body)
        self.assertIn('<meta name="x" content="a; frame-ancestors b">', body)
        self.assertIn("frame-ancestors &#39;none&#39;", body)
        # The script comes before the policy, which therefore does not hold it
        self.assertLess(body.index("side_door_shim.js"), body.index("Content-Security-Policy"))

    def test_the_scope_of_a_service_worker_never_leaves_the_app(self):
        own = A["url"] + "/"
        for said, expected in [("/", INGRESS + "/"), ("/static/", INGRESS + "/static/"),
                               (own + "static/", INGRESS + "/static/"), (INGRESS + "/x/", INGRESS + "/x/")]:
            with self.subTest(said):
                out = self.answer({"Service-Worker-Allowed": said, "Content-Type": "application/javascript"})
                self.assertEqual(out["headers"]["Service-Worker-Allowed"], expected)
        for said in ["/../../", "/%2e%2e/%2E./", "//other.example/", "https://other.example/", "../../../", "/a\\..",
                     "/, /"]:
            with self.subTest(said):
                self.assertNotIn("Service-Worker-Allowed", self.answer({"Service-Worker-Allowed": said})["headers"])

    def test_the_scope_of_a_service_worker_of_an_app_under_a_folder(self):
        entry = {"url": "http://192.168.1.10/app/"}
        for said, expected in [("/", INGRESS + "/"), ("/app/", INGRESS + "/"), ("/app/x/", INGRESS + "/x/")]:
            out = self.answer({"Service-Worker-Allowed": said}, entry=entry)
            self.assertEqual(out["headers"].get("Service-Worker-Allowed"), expected, said)
        self.assertNotIn("Service-Worker-Allowed",
                         self.answer({"Service-Worker-Allowed": "/elsewhere/"}, entry=entry)["headers"])
        # Even for an app whose paths are not rewritten
        out = self.answer({"Service-Worker-Allowed": "/"}, entry={"rewrite": False, "inject_script": False})
        self.assertEqual(out["headers"]["Service-Worker-Allowed"], INGRESS + "/")


    JS = {"Content-Type": "text/javascript", "ETag": '"abc"'}

    def test_the_script_of_a_worker_gets_the_script_of_side_door_first(self):
        line = ('self.__sd_worker={"base":"' + INGRESS + '/","part":"side_door/app/","own":"http://192.168.1.10:8000/",'
                '"shim":"' + INGRESS + '/side_door_shim.js","mark":"sdtest"};\n/* WORKER SCRIPT */\n')
        for asked in ({"Sec-Fetch-Dest": "serviceworker"}, {"Sec-Fetch-Dest": "worker"},
                      {"Sec-Fetch-Dest": "sharedworker"}, {"Service-Worker": "script"}):
            with self.subTest(str(asked)):
                out = self.answer(self.JS, chunks=["var a = 1;\n", "fetch('/x');\n"], asked=asked)
                self.assertEqual(out["body"], line + f"var a = 1;\nfetch('{INGRESS}/x');\n")
                # Not the same text as the script asked another way
                self.assertNotIn("ETag", out["headers"])
                self.assertEqual(out["headers"]["Cache-Control"], "no-cache")
        # Any other script, and a worker of an app without the injected script
        out = self.answer(self.JS, chunks=["var a = 1;\n"], asked={"Sec-Fetch-Dest": "script"})
        self.assertEqual(out["body"], "var a = 1;\n")
        self.assertIn("ETag", out["headers"])
        out = self.answer(self.JS, chunks=["var a = 1;\n"], asked={"Sec-Fetch-Dest": "worker"},
                          entry={"inject_script": False})
        self.assertEqual(out["body"], "var a = 1;\n")

    def test_a_marked_address_is_the_script_of_a_worker_whatever_the_browser_says(self):
        # Over plain HTTP nothing is said; asked again by a service worker (the
        # one of Home Assistant), "empty" is said
        for asked in ({}, {"Sec-Fetch-Dest": "empty"}):
            with self.subTest(str(asked)):
                out = self.answer(self.JS, chunks=["var a = 1;\n"], asked=asked, arg_side_door_as="worker")
                self.assertIn("/* WORKER SCRIPT */\nvar a = 1;", out["body"])
                self.assertNotIn("ETag", out["headers"])
        out = self.answer(self.JS, chunks=["var a = 1;\n"], arg_side_door_as="other")
        self.assertEqual(out["body"], "var a = 1;\n")
        # A marked address is not a service worker: "off" does not replace it
        out = self.answer(self.JS, chunks=["var a = 1;\n"], entry={"service_worker": "off"}, arg_side_door_as="worker")
        self.assertIn("var a = 1;", out["body"])

    def test_a_module_worker_imports_side_door_first(self):
        # What a module imports runs before it: Side Door is its first import
        for asked in ({}, {"Sec-Fetch-Dest": "worker"}):
            with self.subTest(str(asked)):
                out = self.answer(self.JS, chunks=["import './dep.js';\n", "go();\n"], asked=asked,
                                  uri="/app/one/my main.js", arg_side_door_as="module")
                self.assertEqual(out["body"], 'import "./my%20main.js?side_door_as=boot";\nimport \'./dep.js\';\ngo();\n')
        out = self.answer(self.JS, chunks=["var a = 1;\n", "go();\n"], arg_side_door_as="boot")
        self.assertTrue(out["body"].startswith("self.__sd_worker={"))
        self.assertEqual(out["body"].count("/* WORKER SCRIPT */"), 1)
        self.assertNotIn("go()", out["body"])
        self.assertNotIn("ETag", out["headers"])

    def test_the_part_of_an_app_in_a_row_of_tabs(self):
        source = (HERE.parent / "njs" / "side_door.js").read_text(encoding="utf-8")
        apps = build({"apps": [A, B]})[1]
        out = node("njs_harness.mjs", json.dumps({
            "source": run.script(source, apps, "sdtest", "/* W */"), "status": 200,
            "asked": {"Sec-Fetch-Dest": "worker"}, "headers": dict(self.JS), "chunks": ["x"],
            "variables": {"sd_app": "2", "sd_prefix": INGRESS, "sd_public": "", "sd_plain": "0"}}))
        self.assertIn('"base":"' + INGRESS + '/app/plex/","part":"side_door/plex/"', out["body"])

    def test_service_workers_turned_off(self):
        off = {"service_worker": "off"}
        out = self.answer(self.JS, chunks=["var a = 1;\n", "var b = 2;\n"], entry=off,
                          asked={"Sec-Fetch-Dest": "serviceworker"})
        self.assertEqual(out["body"].count("self.registration.unregister()"), 1)
        self.assertNotIn("var a", out["body"])
        self.assertNotIn("var b", out["body"])
        self.assertNotIn("WORKER SCRIPT", out["body"])
        # A plain worker still runs, and the pages are told
        out = self.answer(self.JS, chunks=["var a = 1;\n"], entry=off, asked={"Sec-Fetch-Dest": "worker"})
        self.assertIn("/* WORKER SCRIPT */\nvar a = 1;", out["body"])
        self.assertIn(' data-sw="off"></script>', self.answer(entry=off)["body"])
        self.assertNotIn("data-sw", self.answer()["body"])


@unittest.skipUnless(shutil.which("node"), "node is needed to run the scripts")
class InTheWorkers(unittest.TestCase):
    """What web/worker.js does inside a worker of an app (run with node)."""
    BASE = "https://ha.test" + INGRESS + "/app/one/"

    def test_addresses_and_storage(self):
        out = node("worker_harness.mjs", '{"online": true}')
        base = self.BASE
        self.assertEqual(out["location"], ["https://ha.test/sw.js", "/sw.js", "https://ha.test/"])
        self.assertEqual(out["fetched"], [base + "api/x", base + "rel", base + "computed", "https://other.example/y"])
        self.assertEqual(out["imported"], [base + "lib.js", base + "rel.js"])
        self.assertEqual(out["requestUrl"], "https://ha.test/r")
        self.assertTrue(out["instance"])
        self.assertEqual(out["redirect"], base + "login")
        # Its own part of the kept files: the others are neither seen nor removed
        self.assertEqual(out["caches"], [["v1"], [base, base + "app.css", base + "k"], "K", "K", False])
        self.assertEqual(out["keptCaches"], ["home-assistant", "side_door/one/v1", "side_door/two/v1"])
        self.assertEqual(out["keptFiles"], [base, base + "app.css", base + "k", base + "w.js"])
        self.assertEqual(out["databases"], ["mine", [{"name": "mine", "version": 3}]])
        self.assertEqual(out["keptDatabases"], {"ha-db": 1, "side_door/two/db": 1, "side_door/one/mine": 3})
        # The windows of Home Assistant are not shown
        self.assertEqual(out["clients"], ["https://ha.test/page"])
        self.assertEqual(out["shown"], [
            "openWindow " + base + "open", "navigate " + base + "go",
            ["notification", "T", {"icon": base + "i.png", "badge": base + "b.png",
                                   "actions": [{"action": "a", "icon": base + "a.png"}, {"action": "b"}]}]])

    def test_the_workers_made_inside_a_worker(self):
        out = node("worker_harness.mjs", '{"online": true}')
        base = self.BASE
        self.assertEqual(out["started"], [base + "inner.js?side_door_as=worker", base + "m.js?side_door_as=module",
                                          out["started"][2], "data:text/javascript,x"])
        self.assertTrue(out["started"][2].startswith("blob:"))
        self.assertTrue(out["inner"].startswith("self.__sd_worker={"))
        self.assertIn("(function sideDoorWorker()", out["inner"])
        self.assertTrue(out["inner"].endswith("INNER TEXT"))

    def test_the_script_of_a_worker_given_by_the_worker_of_the_app(self):
        out = node("worker_harness.mjs", '{"online": false}')
        # A copy without Side Door in front gets it
        self.assertTrue(out["keptScript"].startswith("self.__sd_worker={"))
        self.assertTrue(out["keptScript"].endswith("();\nAPP"))
        self.assertEqual(out["keptModule"], 'import "./main.js?side_door_as=boot";\nAPP')
        self.assertEqual(out["relayedScript"], "self.__sd_worker={};APP")
        self.assertEqual(out["otherScript"], "APP")
        # The first import of a module worker, even without network
        self.assertTrue(out["boot"][0])
        self.assertTrue(out["boot"][1].startswith("self.__sd_worker={"))
        self.assertEqual(out["notBoot"], [False, None])
        # A file kept by its address alone is found with the mark, and the mark
        # is not shown
        self.assertEqual(out["foundAgain"], ["KEPT W", "KEPT W", "https://ha.test/w.js"])

    def test_answers_of_a_service_worker(self):
        base = self.BASE
        out = node("worker_harness.mjs", '{"online": true}')
        # It fails or gives nothing: the network
        self.assertEqual(out["fails"], ["NETWORK " + base + "data", [base + "data"]])
        self.assertEqual(out["nothing"], ["NETWORK " + base + "data", [base + "data"]])
        self.assertEqual(out["kept"], ["FROM WORKER", []])
        # A page that did not go through Side Door: the one of the network
        self.assertEqual(out["builtPage"], ["NETWORK " + base + "page", [base + "page"]])
        self.assertEqual(out["relayedPage"][1], [])
        self.assertEqual(out["builtNotAPage"], ["<html><head></head><body>BUILT</body></html>", []])
        # The scripts of Side Door are never the copy of a worker
        self.assertEqual(out["ownScript"][0], "NETWORK https://ha.test" + INGRESS + "/side_door_shim.js")
        # Without network, that page gets at least the script of the pages
        out = node("worker_harness.mjs", '{"online": false}')
        self.assertEqual(out["builtPage"][0], '<html><head><script src="' + INGRESS + '/side_door_shim.js" data-base="'
                         + INGRESS + '/app/one/" data-own="http://app.test/"></script></head><body>BUILT</body></html>')
        self.assertTrue(out["fails"].startswith("ERROR"))


@unittest.skipUnless(shutil.which("node"), "node is needed to run the scripts")
class HomeButton(unittest.TestCase):
    """The button of the row of tabs that goes back to Home Assistant."""

    def test_only_in_the_row_of_tabs(self):
        shell = build({"apps": [A, B]})[2]
        self.assertEqual(shell.count('class="home"'), 1)
        self.assertLess(shell.index('class="home"'), shell.index('class="tabs"'))
        self.assertIsNone(build({"apps": [A]})[2])

    def leave(self, hass, old=None):
        shell = build({"apps": [A, B]})[2]
        code = shell[shell.index("  function leave(ha) {"):shell.index('  home.addEventListener("click"')]
        code += """
        const asked = %s, said = [];
        leave({ document: { querySelector: () => asked.hass && { hass: asked.hass } },
          localStorage: { getItem: () => asked.old },
          history: { pushState: (state, title, url) => said.push(url) },
          location: { assign: (url) => said.push("loads " + url) },
          CustomEvent: class { constructor(name, more) { this.text = name + " " + JSON.stringify(more.detail); } },
          dispatchEvent: (event) => said.push(event.text) });
        console.log(JSON.stringify(said));""" % json.dumps({"hass": hass, "old": old})
        done = subprocess.run([shutil.which("node"), "-"], input=code, capture_output=True, text=True, encoding="utf-8",
                              timeout=60)
        self.assertEqual(done.stderr, "")
        return json.loads(done.stdout)

    def test_goes_to_the_home_page_of_the_account(self):
        panels = {"home": {}, "lovelace": {}, "dash-one": {}, "dash-two": {}}
        moved = 'location-changed {"replace":false}'
        for hass, old, page in (({"userData": {"default_panel": "dash-one"}, "systemData": {"default_panel": "dash-two"}}, None, "dash-one"),
                                ({"systemData": {"default_panel": "dash-two"}}, None, "dash-two"),
                                ({"userData": None}, '"lovelace"', "lovelace"),
                                ({"userData": {"default_panel": "gone"}}, "not json", "home")):
            self.assertEqual(self.leave(dict(hass, panels=panels), old), ["/" + page, moved], page)
        # Another Home Assistant than expected: its address is opened
        for hass in (None, {}, {"panels": {}}):
            self.assertEqual(self.leave(hass), ["loads /"], hass)


class Folders(unittest.TestCase):
    """The settings of the row of tabs: folders and icons."""
    IDS = ["immo", "plex", "gone"]

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = pathlib.Path(folder.name)
        self.file = str(self.folder / "tabs.json")
        self.web = str(self.folder / "web")
        self.row = {}
        options = {"apps": [dict(A, users="alice"), dict(B, users="alice, bob"), dict(A, name="Gone", hidden=True)]}
        with contextlib.redirect_stdout(io.StringIO()):
            _, self.apps, _, _ = run.build(options, "sdtest", [], row=self.row)

    def settings(self, page):
        return json.loads(re.search(r"^  let settings = (.*);$", page, re.M).group(1))

    def test_what_is_kept(self):
        self.assertEqual(self.row["ids"], self.IDS)
        kept = run.clean_tabs({"icons": True, "folders": [" Home ", "Net"], "other": 1,
                               "apps": {"immo": "Home", "plex": "No such", "unknown": "Net", "gone": "Net"}}, self.IDS)
        # A hidden app keeps its folder
        self.assertEqual(kept, {"icons": True, "small": False, "folders": ["Home", "Net"], "marks": {},
                                "apps": {"immo": "Home", "gone": "Net"}, "order": []})
        self.assertEqual(run.clean_tabs({}, self.IDS), {"icons": False, "small": False, "folders": [], "marks": {},
                                                          "apps": {}, "order": []})
        # The icon of a folder that is gone is not kept
        kept = run.clean_tabs({"folders": ["Home"], "small": True, "marks": {"Home": "M1,2L3-4Z", "Old": "M0"}}, self.IDS)
        self.assertEqual((kept["small"], kept["marks"]), (True, {"Home": "M1,2L3-4Z"}))
        # The order: written once each, without what is gone
        kept = run.clean_tabs({"folders": ["Home"], "order": ["app:plex", "folder:Home", "app:plex", "folder:Old", "app:no", 3,
                                                              "app:immo"]}, self.IDS)
        self.assertEqual(kept["order"], ["app:plex", "folder:Home", "app:immo"])

    def test_what_is_refused(self):
        for data in ([], None, {"icons": 1}, {"folders": "Home"}, {"apps": []}, {"order": "app:immo"}, {"folders": [""]}, {"folders": ["a\nb"]},
                     {"small": 1}, {"marks": []}, {"folders": ["Home"], "marks": {"Home": 3}},
                     {"folders": ["Home"], "marks": {"Home": ""}}, {"folders": ["Home"], "marks": {"Home": 'M1"/><script>'}},
                     {"folders": ["Home"], "marks": {"Home": "M" * 5001}},
                     {"folders": ["x" * 41]}, {"folders": [3]}, {"folders": ["Home", "home"]},
                     {"folders": [str(n) for n in range(run.MAX_FOLDERS + 1)]}):
            with self.assertRaises(ValueError, msg=str(data)):
                run.clean_tabs(data, self.IDS)

    def test_a_file_that_cannot_be_read_gives_no_folder(self):
        self.assertEqual(run.load_tabs(self.IDS, self.file)["folders"], [])
        pathlib.Path(self.file).write_text("{", encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()) as said:
            self.assertEqual(run.load_tabs(self.IDS, self.file)["folders"], [])
        self.assertIn("not readable", said.getvalue())

    def test_an_account_sees_the_folders_of_its_own_apps_alone(self):
        pages = self.row["draw"]({"icons": True, "small": True, "folders": ["Secret", "Films"], "marks": {"Secret": "M1", "Films": "M2"},
                                  "apps": {"immo": "Secret", "plex": "Films"},
                                  "order": ["folder:Films", "app:gone", "app:immo", "folder:Secret", "app:plex"]})
        users = run.user_pages(self.apps)
        self.assertEqual(sorted(pages), sorted(["index.html"] + list(users.values())))
        self.assertEqual(self.settings(pages[users["bob"]]), {"icons": True, "small": True, "folders": ["Films"],
                                                                 "marks": {"Films": "M2"}, "apps": {"plex": "Films"},
                                                                 "order": ["folder:Films", "app:plex"]})
        self.assertNotIn("Secret", pages[users["bob"]])
        self.assertEqual(self.settings(pages["index.html"])["folders"], ["Secret", "Films"])
        # Every account has the settings page, the administrators alone the report
        for page, hidden in ((pages[users["bob"]], True), (pages["index.html"], False)):
            self.assertIn('class="cog"></button>', page)
            self.assertEqual('class="info" hidden' in page, hidden)

    def test_a_name_cannot_end_the_script_of_the_page(self):
        name = "</script><b>\"'&"
        page = self.row["draw"](run.clean_tabs({"folders": [name], "apps": {"immo": name}}, self.IDS))["index.html"]
        self.assertNotIn(name, page)
        self.assertEqual(self.settings(page)["folders"], [name])

    def test_only_the_administrators_reach_the_settings(self):
        conf = build({"apps": [A, B]})[0]
        block = conf[conf.index("location = /side_door_tabs {"):]
        block = block[:block.index("\n        }\n")]
        # No app has the number 0: nothing can be shared under it
        self.assertLess(block.index("set $sd_app 0;"), block.index('if ($sd_allowed != "1") {'))
        self.assertLess(block.index("return 403;"), block.index("proxy_pass http://unix:"))
        self.assertNotIn("side_door_tabs", build({"apps": [A]})[0])

    def ask(self, body, kind="application/json"):
        """(status, answer) of the real handler, over HTTP."""
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), run.tabs_handler(self.row, self.file, self.web))
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        try:
            connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
            connection.request("POST", "/", body, {"Content-Type": kind})
            answer = connection.getresponse()
            data = answer.status, json.loads(answer.read())
            connection.close()
            return data
        finally:
            server.shutdown()
            server.server_close()

    def test_a_change_is_kept_and_shown_at_once(self):
        wanted = {"icons": True, "small": True, "folders": ["Été"], "marks": {"Été": "M10,4H4Z"}, "apps": {"plex": "Été"},
                  "order": ["app:immo", "folder:Été"]}
        self.assertEqual(self.ask(json.dumps(wanted)), (200, wanted))
        self.assertEqual(run.load_tabs(self.IDS, self.file), wanted)
        for file in self.row["draw"](None):
            page = pathlib.Path(self.web, file).read_text(encoding="utf-8")
            self.assertEqual(self.settings(page)["folders"], ["Été"], file)

    def test_a_refused_change_changes_nothing(self):
        good = {"icons": False, "small": False, "folders": ["Home"], "marks": {}, "apps": {}, "order": []}
        self.assertEqual(self.ask(json.dumps(good))[0], 200)
        self.assertEqual(self.ask("{")[0], 400)
        self.assertEqual(self.ask("")[0], 400)
        self.assertEqual(self.ask(json.dumps({"folders": [""]}))[0], 400)
        # What a page of another site could send without being asked first
        self.assertEqual(self.ask(json.dumps({"folders": ["Other"]}), "text/plain")[0], 400)
        self.assertEqual(run.load_tabs(self.IDS, self.file), good)

    @unittest.skipUnless(shutil.which("node"), "node is needed to run the scripts")
    def test_folders_and_apps_are_moved_in_one_list(self):
        shell = build({"apps": [A, B]})[2]
        page = shell[shell.index("  function redraw() {"):shell.index("  function closeMenu() {")]
        page += shell[shell.index("  let draft = settings;"):shell.index("  // Between two pages of an app")]
        page += shell[shell.index("  function folderIn(from, id) {"):shell.index("  // The language of Home Assistant")]
        code = """
        let renderings = 0;
        const focused = [];
        class Part {
          constructor(tag) { this.tagName = tag.toUpperCase(); this.dataset = {}; this.children = []; this.on = {}; this.value = "";
            this.marks = new Set();
            this.classList = { add: (...names) => names.forEach((each) => this.marks.add(each)),
              remove: (...names) => names.forEach((each) => this.marks.delete(each)),
              toggle: (name, on) => on ? this.marks.add(name) : this.marks.delete(name) }; }
          append(...parts) { this.children.push(...parts.filter((each) => each instanceof Part)); }
          insertAdjacentHTML() {}
          setAttribute() {}
          setPointerCapture() {}
          addEventListener(name, run) { this.on[name] = run; }
          focus() { focused.push(this.dataset.key); document.activeElement = this; }
          set textContent(text) { this.children = []; if (this === board) renderings++; }
          all() { return this.children.flatMap((each) => [each, ...each.all()]); }
          contains(part) { return this.all().includes(part); }
          querySelectorAll() { return this.all().filter((each) => each.dataset.key); }
          querySelector(what) { return this.all().find((each) => what === '[data-key="' + each.dataset.key + '"]'); }
          select() {}
          // Each line is 10 high, the first one at the top
          getBoundingClientRect() {
            const n = rows().indexOf(this);
            return n < 0 ? { top: -1000, bottom: 1000 } : { top: 10 * n, bottom: 10 * n + 10 };
          }
        }
        const document = { createElement: (tag) => new Part(tag), activeElement: null };
        const board = new Part("div"), say = (en) => en, icon = () => "", addLogo = () => {}, draw = () => {};
        const showView = () => {}, requestAnimationFrame = () => {}, CHECK = "", PENCIL = "", TRASH = "", FOLDER = "";
        const EYE = "", EYE_OFF = "", LINK = "", hiddenApps = [], linksOf = () => new Part("div");
        let admin = true;
        const tabs = ["one", "two", "three"].map((id) => ({ dataset: { app: id, name: id } })), icons = {};
        const find = (id) => tabs.find((each) => each.dataset.app === id);
        const rows = () => board.all().filter((each) => each.dataset.line);
        const on = (key) => board.all().find((each) => each.dataset.key === key).on;
        const out = {};
        const look = (name) => { out[name] = rows().map((each) => (each.marks.has("in") ? "> " : "") + each.dataset.line); };
        const pick = (id, folder) => {
          const list = board.all().find((each) => each.dataset.key === "app:" + id);
          document.activeElement = list;
          list.value = folder;
          list.on.change();
        };
        const pullTo = (key, y, end) => {
          const grip = on("grip" + key);
          grip.pointerdown({ button: 0, pointerId: 1, clientY: 500 });
          grip.pointermove({ clientY: y });
          grip[end || "pointerup"]({});
        };
        let settings = { icons: false, small: false, folders: ["Work"], marks: { Work: "M1" }, apps: {}, order: [] }, late = false;
        """ + page + """
        drawSettings();
        look("first");
        pick("one", "Work");
        look("chosen");
        out.focused = focused.slice();
        // An icon that arrives while a list is in use, or a line held, draws nothing again
        document.activeElement = board.all().find((each) => each.dataset.key === "app:two");
        const before = renderings;
        redraw();
        document.activeElement = null;
        on("gripapp:two").pointerdown({ button: 0, pointerId: 1, clientY: 0 });
        redraw();
        on("gripapp:two").pointerup({});
        out.still = renderings - before;
        // Folder, one, two, three. Under the name of the folder: its first app
        pullTo("app:three", 8);
        look("into");
        // The top half of the folder: before it, out of it
        pullTo("app:one", 2);
        look("before");
        // A folder goes with its apps; below the list is the last place
        pullTo("folder:Work", 36);
        look("folder");
        pullTo("app:three", 99);
        look("out");
        pullTo("app:three", 2, "pointercancel");
        look("cancelled");
        on("gripapp:three").keydown({ key: "ArrowUp", preventDefault() {} });
        look("keys");
        pick("two", "Work");
        pick("one", "Work");
        on("edit0").click();
        board.all().find((each) => each.dataset.key === "name0").value = "Home";
        on("edit0").click();
        look("renamed");
        out.marks = [draft.marks];
        on("trash0").click();
        look("deleted");
        out.marks.push(draft.marks);
        board.all().find((each) => each.dataset.key === "small").checked = true;
        on("small").change();
        board.all().find((each) => each.dataset.key === "new").value = "New";
        on("add").click();
        look("added");
        out.sent = [draft, settings.order];
        // The eye waits for Save like the rest, and is not part of what is for everyone
        on("eyetwo").click();
        out.eye = [draftHidden, rows().filter((each) => each.marks.has("off")).map((each) => each.dataset.line), hiddenApps];
        on("eyetwo").click();
        out.shown = draftHidden;
        // Another account: its apps, their link and their eye, nothing else
        pick("two", "New");
        admin = false;
        drawSettings();
        look("other");
        out.parts = board.all().map((each) => each.dataset.key).filter(Boolean);
        console.log(JSON.stringify(out));"""
        done = subprocess.run([shutil.which("node"), "-"], input=code, capture_output=True, text=True, encoding="utf-8",
                              timeout=60)
        self.assertEqual(done.stderr, "")
        out = json.loads(done.stdout)
        work, one, two, three = "folder:Work", "app:one", "app:two", "app:three"
        self.assertEqual(out["first"], [work, one, two, three])
        self.assertEqual(out["chosen"], [work, "> " + one, two, three])
        # On iOS a list that gets the focus opens by itself: the handle gets it
        self.assertEqual(out["focused"], ["gripapp:one"])
        self.assertEqual(out["still"], 0)
        self.assertEqual(out["into"], [work, "> " + three, "> " + one, two])
        self.assertEqual(out["before"], [one, work, "> " + three, two])
        self.assertEqual(out["folder"], [one, two, work, "> " + three])
        self.assertEqual(out["out"], [one, two, work, three])
        self.assertEqual(out["cancelled"], out["out"])
        self.assertEqual(out["keys"], [one, two, three, work])
        self.assertEqual(out["renamed"], [three, "folder:Home", "> " + two, "> " + one])
        # The apps of a deleted folder take its place
        self.assertEqual(out["deleted"], [three, two, one])
        self.assertEqual(out["added"], [three, two, one, "folder:New"])
        self.assertEqual(out["eye"], [["two"], ["app:two"], []])
        self.assertEqual(out["shown"], [])
        self.assertEqual(out["other"], [three, one, two])
        self.assertEqual(out["parts"], ["linksthree", "eyethree", "linksone", "eyeone", "linkstwo", "eyetwo", "save"])
        # The icon follows the name of its folder, and goes with it
        self.assertEqual(out["marks"], [{"Home": "M1"}, {}])
        self.assertEqual(out["sent"], [{"icons": False, "small": True, "folders": ["New"], "marks": {}, "apps": {},
                                        "order": out["added"]}, []])

    @unittest.skipUnless(shutil.which("node"), "node is needed to run the scripts")
    def test_the_icons_of_home_assistant_are_found(self):
        shell = build({"apps": [A, B]})[2]
        code = shell[shell.index('  const MDI = "'):shell.index("  function setMark(name, path) {")]
        code = """
        const files = {
          iconMetadata: { version: "1", parts: [{ file: "p1" }, { start: "home", file: "p2" }, { start: "server", file: "p3" }] },
          iconList: [{ name: "ab-testing", keywords: [] }, { name: "smart-home", keywords: [] }, { name: "home", keywords: ["house"] },
            { name: "home-lock", keywords: [] }, { name: "server", keywords: ["storage rack"] }],
          p1: { "ab-testing": "M1" }, p2: { "home": "M2", "home-lock": "M3" }, p3: { "server": "M4", "smart-home": "M5" } };
        const asked = [];
        let works = false;
        const fetch = async (url) => { asked.push(url); return { ok: works, status: 503, json: async () => files[url.slice(12, -5)] }; };
        """ + code + """
        (async () => {
          const out = {};
          out.refused = await drawingOf("home").catch(() => "none");
          works = true;
          out.drawings = await Promise.all(["ab-testing", "home", "home-lock", "server", "smart-home", "no"].map(drawingOf));
          out.found = await Promise.all(["home", " MDI:Home Lock", "storage r", "zzz"].map(findIcons));
          out.first = (await findIcons("")).length;
          out.asked = asked;
          console.log(JSON.stringify(out));
        })();"""
        done = subprocess.run([shutil.which("node"), "-"], input=code, capture_output=True, text=True, encoding="utf-8",
                              timeout=60)
        self.assertEqual(done.stderr, "")
        out = json.loads(done.stdout)
        # A file that was not read is asked again, the others once each
        self.assertEqual(out["refused"], "none")
        self.assertEqual(sorted(out["asked"]), sorted("/static/mdi/" + name + ".json" for name in
                                                      ("iconMetadata", "iconMetadata", "iconList", "p1", "p2", "p3")))
        self.assertEqual(out["drawings"], ["M1", "M2", "M3", "M4", "M5", None])
        self.assertEqual(out["found"], [["home", "home-lock", "smart-home"], ["home-lock"], ["server"], []])
        self.assertGreater(out["first"], 20)

    @unittest.skipUnless(shutil.which("node"), "node is needed to run the scripts")
    def test_the_row_follows_the_order(self):
        shell = build({"apps": [A, B]})[2]
        code = shell[shell.index("  function folderIn(from, id) {"):shell.index("  // The language of Home Assistant")]
        code += shell[shell.index("  function drawFolders() {"):shell.index("  // The settings page: the changes")]
        code = """
        class Part {
          constructor(app) { this.dataset = { app: app, name: app }; this.text = app || ""; this.names = [];
            this.classList = { toggle() {} }; }
          insertAdjacentHTML() {} setAttribute() {} addEventListener() {}
          append(what) { this.text += what instanceof Part ? what.text : what; }
          remove() { row.children.splice(row.children.indexOf(this), 1); }
        }
        let moved = [];
        const row = { children: [], querySelectorAll: () => row.children.filter((each) => each.className === "folder"),
          insertBefore: (each, next) => {
            moved.push(each.text);
            if (row.children.includes(each)) row.children.splice(row.children.indexOf(each), 1);
            row.children.splice(next ? row.children.indexOf(next) : row.children.length, 0, each); } };
        const tabs = ["one", "two", "three"].map((id) => new Part(id));
        row.children.push(...tabs);
        const document = { createElement: () => new Part() }, closeMenu = () => {}, icon = () => "", FOLDER = "", DOWN = "";
        const isHidden = () => false, say = (en) => en, current = "two";
        let settings;
        """ + code + """
        const out = {};
        const look = (name, order) => {
          settings = { folders: ["Work", "Empty"], marks: {}, apps: { three: "Work" }, order: order };
          moved = [];
          drawFolders();
          out[name] = [row.children.map((each) => each.text), moved];
        };
        look("none", []);
        look("set", ["app:two", "folder:Work", "app:one"]);
        look("again", ["app:two", "folder:Work", "app:one"]);
        // What has no place yet comes last
        look("new", ["app:two"]);
        console.log(JSON.stringify(out));"""
        done = subprocess.run([shutil.which("node"), "-"], input=code, capture_output=True, text=True, encoding="utf-8",
                              timeout=60)
        self.assertEqual(done.stderr, "")
        out = json.loads(done.stdout)
        # "three" is in a folder: its tab is there, not shown
        self.assertEqual(out["none"][0], ["Work", "three", "one", "two"])
        self.assertEqual(out["set"][0], ["two", "Work", "three", "one"])
        # A tab that is at its place is not touched: only the folder is made again
        self.assertEqual(out["again"], [["two", "Work", "three", "one"], ["Work"]])
        self.assertEqual(out["new"][0], ["two", "Work", "three", "one"])

    @unittest.skipUnless(shutil.which("node"), "node is needed to run the scripts")
    def test_an_app_hidden_on_this_device_is_closed(self):
        shell = build({"apps": [A, B]})[2]
        code = shell[shell.index("  function applyHidden(next, stay) {"):shell.index("  tabs.forEach((t) => t.addEventListener(\"click\"")]
        code = """
        const out = {}, shown = [], views = [], removed = [], board = "board";
        const frame = (id) => ({ remove: () => removed.push(id) });
        const frames = { one: frame("one"), two: frame("two") }, dropOutside = () => {}, saveHidden = () => {};
        let hiddenApps = ["old"], current = "one";
        const isHidden = (id) => hiddenApps.includes(id), show = (key) => shown.push(key), showView = (view) => views.push(view);
        """ + code + """
        applyHidden(["old", "two"]);
        out.other = [shown.length, removed.slice()];
        // Opened by a dashboard button although hidden: it stays open
        current = "old";
        applyHidden(["old", "two"]);
        out.asked = shown.length;
        current = "one";
        applyHidden(["one", "two"], true);
        out.open = [[...shown], views, removed, Object.keys(frames), hiddenApps];
        current = null;
        applyHidden(["one"]);
        out.back = shown.length;
        console.log(JSON.stringify(out));"""
        done = subprocess.run([shutil.which("node"), "-"], input=code, capture_output=True, text=True, encoding="utf-8",
                              timeout=60)
        self.assertEqual(done.stderr, "")
        out = json.loads(done.stdout)
        self.assertEqual((out["other"], out["asked"]), ([0, ["two"]], 0))
        self.assertEqual(out["open"], [[None], ["board"], ["two", "one"], [], ["one", "two"]])
        self.assertEqual(out["back"], 2)

    @unittest.skipUnless(shutil.which("node"), "node is needed to run the scripts")
    def test_the_changes_are_sent_by_the_save_button_alone(self):
        shell = build({"apps": [A, B]})[2]
        code = shell[shell.index("  let draft = settings;"):shell.index("  function clash(name, own) {")]
        code = """
        let settings = { icons: false, folders: [], apps: {} };
        const sent = [], views = [], applied = [], board = { hidden: false };
        let works = false, admin = true, hiddenApps = [];
        const applyHidden = (next) => { applied.push(next); hiddenApps = next; };
        const say = (en) => en, draw = () => {}, drawSettings = () => {}, showView = (view) => views.push(view);
        const fetch = async (url, how) => { sent.push([url, how.method, how.headers, JSON.parse(how.body)]); return { ok: works }; };
        """ + code + """
        (async () => {
          const out = {};
          change({ folders: ["Home"] });
          change({ icons: true });
          out.before = [sent.length, settings.folders];
          draftHidden = ["one"];
          await save();
          out.kept = applied.length;
          out.refused = [settings.folders, draft.folders, problem, views.length];
          works = true;
          const first = save();
          await Promise.all([first, save()]);
          out.saved = [settings, problem, [...views], sent.length];
          out.last = sent[1];
          // The eye alone, or an account that is not an administrator: nothing is sent
          draftHidden = [];
          await save();
          admin = false;
          draftHidden = ["two"];
          await save();
          out.local = [sent.length, applied, problem];
          console.log(JSON.stringify(out));
        })();"""
        done = subprocess.run([shutil.which("node"), "-"], input=code, capture_output=True, text=True, encoding="utf-8",
                              timeout=60)
        self.assertEqual(done.stderr, "")
        out = json.loads(done.stdout)
        wanted = {"icons": True, "folders": ["Home"], "apps": {}}
        self.assertEqual(out["before"], [0, []])
        self.assertEqual(out["refused"], [[], ["Home"], "Settings not saved.", 0])
        # Two clicks send the changes once, then the page is left
        self.assertEqual(out["saved"], [wanted, "", [None], 2])
        self.assertEqual(out["kept"], 0)
        self.assertEqual(out["local"], [2, [["one"], [], ["two"]], ""])
        self.assertEqual(out["last"], ["side_door_tabs", "POST", {"Content-Type": "application/json"}, wanted])

    @unittest.skipUnless(shutil.which("node"), "node is needed to run the scripts")
    def test_another_site_is_announced_where_there_is_no_back_button(self):
        shell = build({"apps": [A, B]})[2]
        code = shell[shell.index("  const CROSS = "):shell.index('  // "force": an app asked by')]
        code = """
        class Part {
          constructor() { this.on = {}; this.parts = []; this.gone = false; }
          append(...parts) { this.parts.push(...parts); }
          remove() { this.gone = true; }
          setAttribute() {}
          addEventListener(name, run) { this.on[name] = run; }
        }
        const opened = [], shown = [], left = [];
        const window = { parent: "ha", top: { location: { assign: (url) => opened.push(url) } } };
        const navigator = { userAgent: "Mozilla/5.0 Chrome/140.0 Safari/537.36" };
        const document = { createElement: () => new Part() }, main = new Part();
        const say = (en) => en, icon = () => "", isHidden = () => false;
        const show = (id) => { shown.push(id); current = id; }, leave = (ha) => left.push(ha);
        let current = "plex", frames = { immo: new Part(), plex: new Part() };
        """ + code + """
        const out = {}, site = "https://login.example.com/auth?back=1", ask = window.sideDoorLeaves;
        const press = (n) => outside.plex.parts[n].on.click();
        out.browser = ask("plex", site, true);
        navigator.userAgent += " Electron/38.1.0";
        out.other = [ask("plex", "javascript:alert(1)", true), ask("gone", site, true)];
        out.asked = [ask("plex", site, true), ask("plex", site, true), main.parts.map((part) => part.gone)];
        out.name = outside.plex.parts.slice(0, 3).map((part) => part.textContent);
        press(3);
        out.closed = [Object.keys(outside), Object.keys(frames), shown.length, opened.length];
        ask("plex", site, true);
        press(2);
        out.opened = [opened, Object.keys(outside)];
        // The app left by itself: back to the app before it, else to Home Assistant
        previous = "immo";
        ask("plex", site, false);
        press(3);
        out.before = [[...shown], Object.keys(frames), left.length];
        previous = null; current = "plex"; frames.plex = new Part();
        ask("plex", site, false);
        press(3);
        out.home = [left, current];
        console.log(JSON.stringify(out));"""
        done = subprocess.run([shutil.which("node"), "-"], input=code, capture_output=True, text=True, encoding="utf-8",
                              timeout=60)
        self.assertEqual(done.stderr, "")
        out = json.loads(done.stdout)
        self.assertEqual((out["browser"], out["other"]), (False, [False, False]))
        # Asked twice: one page alone
        self.assertEqual(out["asked"], [True, True, [True, False]])
        self.assertEqual(out["name"], ["External page", "login.example.com", "Open"])
        self.assertEqual(out["closed"], [[], ["immo", "plex"], 0, 0])
        self.assertEqual(out["opened"], [["https://login.example.com/auth?back=1"], []])
        self.assertEqual(out["before"], [["immo"], ["immo"], 0])
        self.assertEqual(out["home"], [["ha"], None])

    @unittest.skipUnless(shutil.which("node"), "node is needed to run the scripts")
    def test_an_app_that_refuses_its_page_still_has_its_icon(self):
        shell = build({"apps": [A, B]})[2]
        code = shell[shell.index("  async function learnIcon(id) {"):shell.index("  function addLogo(to, id) {")]
        code = """
        const WEEK = 1000000, asking = {}, kept = {};
        const icons = { known: { src: "a.svg", at: Date.now() }, none: { src: "", at: Date.now() } };
        const find = () => ({ dataset: {} }), iconIn = () => "favicon.ico", keepIcon = (id, src) => { kept[id] = src; };
        class DOMParser { parseFromString() {} }
        const status = { none: 200, refused: 401, down: 502 };
        const fetch = async (url) => ({ status: status[url.split("/")[1]], text: async () => "" });
        """ + code + """
        Promise.all(["known", "none", "refused", "down"].map(learnIcon)).then(() => console.log(JSON.stringify(kept)));"""
        done = subprocess.run([shutil.which("node"), "-"], input=code, capture_output=True, text=True, encoding="utf-8",
                              timeout=60)
        self.assertEqual(done.stderr, "")
        self.assertEqual(json.loads(done.stdout), {"none": "favicon.ico", "refused": "favicon.ico", "down": ""})

    def test_the_rare_options_are_not_shown_first(self):
        config = (HERE.parent / "config.yaml").read_text(encoding="utf-8")
        self.assertIn("\noptions:\n  apps: []\nschema:\n", config)
        # Each can be left out: the start gives the same configuration
        for line in ("auto_settings: list(off|report|apply)?", "max_body_mb: int(1,10000)?", "timeout: int(10,3600)?",
                     "target_url: str?", "    - str?\n"):
            self.assertIn(line, config)
        full = {"apps": [A, B], "target_url": "", "rewrite_prefixes": [], "auto_settings": "apply", "max_body_mb": 100,
                "timeout": 120}
        self.assertEqual(build({"apps": [A, B]})[0], build(full)[0])


@unittest.skipUnless(shutil.which("node"), "node is needed to run the scripts")
class ServiceWorkers(unittest.TestCase):
    """What web/shim.js does with the workers and with what an app keeps in
    the browser (run with node)."""
    BASE = "https://ha.test" + INGRESS + "/app/one/"

    def storage(self, **asked):
        return node("shim_harness.mjs", json.dumps(dict(asked, flow="storage")))

    def test_cookies_written_and_read_in_javascript(self):
        jar = "side_door.__Secure-csrf=1; side_door.__Host-id=2; a=3"
        write = ["__Secure-csrf=5; path=/; Secure; SameSite=None", "__Host-id=6; path=/; secure", "b=7; Secure"]
        out = node("shim_harness.mjs", json.dumps({"flow": "cookies", "protocol": "http:", "jar": jar,
                                                   "write": write}))
        self.assertEqual(out["read"], "__Secure-csrf=1; __Host-id=2; a=3")
        self.assertEqual(out["written"], ["side_door.__Secure-csrf=5; path=" + INGRESS + "/app/one/; SameSite=Lax",
                                          "side_door.__Host-id=6; path=" + INGRESS + "/app/one/", "b=7"])
        # HTTPS: "Secure" is kept, a "__Secure-" cookie keeps its name, and one
        # renamed in plain HTTP is not shown
        out = node("shim_harness.mjs", json.dumps({"flow": "cookies", "jar": jar + "; __Secure-csrf=9",
                                                   "write": write}))
        self.assertEqual(out["read"], "__Host-id=2; a=3; __Secure-csrf=9")
        self.assertEqual(out["written"], ["__Secure-csrf=5; path=" + INGRESS + "/app/one/; Secure; SameSite=None",
                                          "side_door.__Host-id=6; path=" + INGRESS + "/app/one/; secure",
                                          "b=7; Secure"])

    def router(self, code, path="", page=""):
        """A script of an app as nginx sends it, then run in its page (after
        the script written in the page itself)."""
        script = Answers.answer(Answers(), {"Content-Type": "text/javascript"}, [code], several=True)["body"]
        if page:
            html = Answers.answer(Answers(), chunks=[f"<html><head></head><script>{page}</script></html>"], several=True)["body"]
            script = re.search(r"</script></head><script>(.*)</script></html>$", html, re.S).group(1) + "\n" + script
        return script, node("shim_harness.mjs", json.dumps({"flow": "router", "code": script, "path": path}))

    def test_a_router_sees_the_address_of_the_app(self):
        """A single-page app showed a blank page or its own "not found": its
        router read the path of the ingress."""
        # React Router, once minified: the window comes from the document
        react = ("function h(r={}){let{window:i=document.defaultView,v5Compat:a=!1}=r,o=i.history;"
                 "let{pathname:p}=i.location;i.addEventListener(`popstate`,h);o.pushState({},``,`/queue`);"
                 "i.location.assign(`/login`);return [p,i.document===document,i.URL===URL]}\nreturn h();")
        full = self.BASE
        for path, shown in (("", "/"), ("archives/3", "/archives/3")):
            script, out = self.router(react, path)
            self.assertIn("window:i=document.__sd_view,", script)
            self.assertEqual(out["result"], [shown, True, True])
            self.assertEqual(out["moved"], ["listens popstate", full + "queue", "goes " + full + "login"])
        older = "var o={},n=o.window,w=void 0===n?document.defaultView:n;return w.location.pathname"
        self.assertEqual(self.router(older, "a")[1]["result"], "/a")
        # Nano Stores, wouter, TanStack Router: "location" alone, or on a window given a name
        for code, expected in (("return location.href", "https://ha.test/a/b"), ("return location.pathname+location.search", "/a/b"),
                               ("let e=window;return `${e.location.pathname}!`", "/a/b!"),
                               ("return self.location?.pathname", "/a/b"),
                               # No semicolon before it: still two lines
                               ("let f=String\nlocation.pathname\nreturn f(1)", "1")):
            if "self." in code:
                code = "let self=window;" + code
            self.assertEqual(self.router(code, "a/b")[1]["result"], expected, code)
        self.assertEqual(self.router("let u='/x',e=window;location.href=u;e.location.assign('/y')")[1]["moved"],
                         ["goes " + full + "x", "goes " + full + "y"])

    def test_the_tabs_page_is_asked_before_another_site(self):
        code = ("window.__sd_loc.href = 'https://login.example.com/'; window.__sd_loc.href = '/in'; "
                "return window.sideAsked;")
        for answer, moved in ((True, []), (False, ["top https://login.example.com/"])):
            out = node("shim_harness.mjs", json.dumps({"flow": "router", "leaves": answer, "code": code}))
            self.assertEqual(out["result"], [["one", "https://login.example.com/", True]])
            self.assertEqual(out["moved"], moved + ["goes " + self.BASE + "in"])

    def test_vue_router_sees_the_address_of_the_app(self):
        # As Vue Router 4 and 5 write it once minified
        vue = ("function I(e,t){let{pathname:n,search:r,hash:i}=t;return n+r+i}"
               "function z(e){let{history:t,location:n}=window,r={value:I(e,n)};return[r.value,t===history]}"
               "let c=({state:a})=>I(``,location);return[z(``),c({}),I(``,location)]")
        script, out = self.router(vue, "a/b")
        self.assertIn("{history:t,location:n}=document.__sd_view,", script)
        self.assertEqual(out["result"], [["/a/b", True], "/a/b", "/a/b"])
        for code, expected in (("const { history, location } = window;\nreturn location.pathname", "/a/b"),
                               ("return new URL('c', location).href", "https://ha.test/a/c"),
                               ("return new URL(`?x`,location).href", "https://ha.test/a/b?x")):
            self.assertEqual(self.router(code, "a/b")[1]["result"], expected, code)

    def test_an_app_is_not_loaded_again_without_end(self):
        """2.12.0: SvelteKit compares two readings of its address when it starts."""
        start = "if(document.URL!==location.href){location.href=location.href}return[new URL(location.href).pathname,globalThis.base]"
        _, out = self.router(start, "photos", page='globalThis.base="";')
        self.assertEqual((out["result"], out["moved"]), (["/photos", ""], []))
        # A page that finds by itself the path it is served under keeps the real address
        for where, page in (("photos", 'globalThis.base=new URL(".", location).pathname.slice(0, -1);'),
                            ("photos/7", "globalThis.base=new URL('..', location).pathname.slice(0, -1);")):
            _, out = self.router(start, where, page=page)
            self.assertEqual((out["result"], out["moved"]),
                             ([INGRESS + "/app/one/" + where, INGRESS + "/app/one"], []), page)
        self.assertEqual(self.router("let{window:i=document.defaultView}={};return i.location.pathname", "photos",
                                     page='new URL(".", location).pathname;')[1]["result"], INGRESS + "/app/one/photos")

    def test_what_is_not_a_page_is_opened_by_the_app_itself(self):
        for address in ("blob:https://ha.test/1234", "mailto:a@b.test", "data:text/plain,x"):
            out = self.router(f"window.top={{location:{{assign:()=>{{throw 1}}}}}};let u='{address}';location.href=u")[1]
            self.assertEqual(out["moved"], ["goes " + address])

    def test_a_page_about_to_leave_the_app_is_brought_back(self):
        """"location = '/x'" cannot be caught in the script itself."""
        code = ("let stopped=0,go=(url,more)=>leaves(Object.assign({cancelable:true,downloadRequest:null,formData:null,"
                "navigationType:'push',destination:{url:url},preventDefault(){stopped++}},more));"
                "go('https://ha.test/login');go('%sx');go('https://other.test/y');go('https://ha.test/f',{formData:{}});"
                "go('https://ha.test/d',{downloadRequest:'d'});go('https://ha.test/t',{navigationType:'traverse'});return stopped") % self.BASE
        out = self.router(code)[1]
        self.assertEqual((out["result"], out["moved"]), (1, ["goes " + self.BASE + "login"]))

    def test_a_location_of_the_app_itself_is_left_as_it_is(self):
        for code, expected in (("let location={pathname:'/mine'};return location.pathname", "/mine"),
                               ("let h={location:{href:'#z'}};return h.location.href", "#z"),
                               ("let a={b:{location:{pathname:'/deep'}}};return a.b.location.pathname", "/deep"),
                               ("let location='a-b';return location.replace('-','+')", "a+b"),
                               ("let n;try{n.location.pathname}catch(e){return e instanceof TypeError}", True),
                               ("function f(a,location){return location}let g=(a,location)=>location;return f(1,2)+g(1,3)", 5),
                               ("function f(location){return location}return f('x')", "x"),
                               ("try{throw 1}catch(location){return location}", 1)):
            self.assertEqual(self.router(code)[1]["result"], expected, code)
        same = ('import a from"./location.href.js";x="location.pathname";y=my_location.href;z=$location.href;'
                "w=geolocation.pathname;v={location:1};u=location.hash;t=location.hrefs;s=document.defaultView.getComputedStyle(q);"
                "if(document.defaultView===r)k();l='Near (location)';m='a, location)';n={location:1};window=1;{location}=windows")
        self.assertEqual(Answers.answer(Answers(), {"Content-Type": "text/javascript"}, [same])["body"], same)
        # A text shown in a page is not a script; without inject_script, nothing is touched
        page = "<html><head></head><body><code>location.href</code></body></html>"
        self.assertIn("<code>location.href</code>", Answers.answer(Answers(), chunks=[page])["body"])
        code = "let{window:i=document.defaultView}=r;location.href"
        self.assertEqual(Answers.answer(Answers(), {"Content-Type": "text/javascript"}, [code],
                                        entry={"inject_script": False})["body"], code)

    def test_each_app_has_its_own_part_of_the_caches_and_databases(self):
        out = self.storage()
        base = self.BASE
        self.assertEqual(out["caches"], [["v1"], [base, base + "app.css"], False, "added"])
        self.assertEqual(out["keptCaches"], ["home-assistant", "side_door/one/v1", "side_door/two/v1"])
        self.assertEqual(out["databases"], ["mine", [{"name": "kept", "version": 2}, {"name": "mine", "version": 3}]])
        self.assertEqual(out["keptDatabases"], {"ha-db": 1, "side_door/two/db": 1, "side_door/one/kept": 2,
                                                "side_door/one/mine": 3})
        self.assertEqual(out["appStorage"], [1, None])

    def test_plain_workers_are_asked_under_the_path_of_the_app_with_a_mark(self):
        out = self.storage()
        started, base = out["started"], self.BASE
        self.assertEqual(started[:5], [
            ["Worker", base + "w.js?side_door_as=worker", None],
            ["Worker", base + "rel.js?side_door_as=module", {"type": "module"}],
            ["SharedWorker", base + "s.js?side_door_as=worker"],
            # What the app wrote in the address stays as it is; marked once
            ["Worker", base + "w.js?v=1&side_door_as=worker#h", None],
            ["Worker", base + "w.js?side_door_as=worker", None]])
        # A worker made from a text of the page: one text, web/worker.js first
        text = ('self.__sd_worker={"base":"' + INGRESS + '/app/one/","part":"side_door/one/",'
                '"own":"http://app.test/","shim":"https://ha.test' + INGRESS + '/side_door_shim.js"};\n'
                "/* WORKER */\nAPP TEXT")
        self.assertEqual(out["blobs"], ["APP TEXT", text])
        wrapped, own = "blob:https://ha.test/2", "blob:https://ha.test/1"
        self.assertEqual([each[1] for each in started[5:7]], [wrapped, wrapped])
        # Given up by the app: both are, and the address is no longer changed
        self.assertEqual(out["revoked"], [wrapped, own])
        self.assertEqual([each[1] for each in started[7:]],
                         [own, "blob:https://ha.test/elsewhere", "data:text/javascript,x"])
    def test_after_a_change_of_side_door_what_the_workers_kept_is_dropped_once(self):
        out = self.storage(mark="new", stored="old", installed=True)
        self.assertEqual(out["removed"], [self.BASE])
        self.assertEqual(out["cachesLeft"], ["home-assistant", "side_door/two/v1"])
        self.assertEqual((out["reloads"], out["stored"]), (1, "new"))
        # The databases are data of the user: kept
        self.assertIn("side_door/one/kept", out["keptDatabases"])
        # Nothing changed, or no worker to drop: no page loaded again
        self.assertEqual(self.storage(mark="new", stored="new", installed=True)["reloads"], 0)
        self.assertEqual(self.storage(mark="new", stored="new", installed=True)["removed"], [])
        first = self.storage(mark="new")
        self.assertEqual((first["reloads"], first["stored"], first["removed"]), (0, "new", []))
        # The copy of the tests has no mark: nothing is checked
        self.assertEqual(self.storage(stored="old", installed=True)["removed"], [])

    def test_service_workers_turned_off_for_an_app(self):
        out = self.storage(off=True, installed=True)
        self.assertEqual(out["removed"], [self.BASE])
        self.assertIn("turned off for this app", out["refused"])
        self.assertEqual(out["reloads"], 0)
        self.assertIsNone(self.storage()["refused"])

    def test_service_workers_stay_under_the_path_of_the_app(self):
        out = node("shim_harness.mjs", "{}")
        base = INGRESS + "/app/one/"
        full = "https://ha.test" + base
        self.assertEqual(out["seen"], [
            [full + "sw.js", {"scope": full, "updateViaCache": "none"}],
            [full + "worker.js", None],
            [full + "static/sw.js", {"scope": full + "static/"}],
            [full + "done.js", {"scope": full}]])
        # The workers of Home Assistant and of another app are not shown
        self.assertTrue(out["noWorkerYet"])
        self.assertEqual(out["listedBefore"], [])
        self.assertIsNone(out["controller"])
        self.assertIsNone(out["readyBefore"])
        self.assertEqual(out["readyAfter"], full)
        self.assertEqual(out["own"], full)
        self.assertTrue(all(scope.startswith(full) for scope in out["listedAfter"]))
        self.assertEqual(len(out["listedAfter"]), 4)


class Site:
    """A small web server of the tests. 'routes': path -> (status, headers, body), or a function of
    the request returning that. 'seen': (path, X-Forwarded-For) of each request."""

    def __init__(self, routes):
        site = self
        self.seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                path = self.path.split("?")[0]
                site.seen.append((path, self.headers.get("X-Forwarded-For")))
                route = routes.get(path, (404, [], b""))
                status, headers, body = route(self) if callable(route) else route
                self.send_response(status)
                for name, value in headers:
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def to(place):
    return (302, [("Location", place)], b"")


PAGE = (200, [("Content-Type", "text/html")], b"<html><body>hello</body></html>")


class Detect(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = os.path.join(folder.name, "detected.json")
        # Not the first start of the detection (see test_the_first_start_only_tells)
        with open(self.file, "w", encoding="utf-8") as handle:
            handle.write("{}")

    def site(self, routes):
        site = Site(routes)
        self.addCleanup(site.close)
        return site

    def build(self, options, mode="apply"):
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            conf, apps, shell, message = run.build(
                options, "sdtest", [], probe=lambda found: run.detect(found, mode, path=self.file))
        return conf, shell, message

    def test_a_root_that_leads_to_a_page_gives_the_start_page(self):
        site = self.site({"/": to("/web/index.html"), "/web/index.html": PAGE})
        conf, _, message = self.build({"apps": [{"name": "P", "url": site.url}]})
        self.assertIn("return 302 $sd_prefix/web/index.html;", conf)
        self.assertIn("start web/index.html (detected)", message)
        self.assertIn("P: start page web/index.html found (the address redirects there) and applied", message)

    def test_with_several_apps_the_tab_opens_on_the_start_page(self):
        site = self.site({"/": to("/web/index.html"), "/web/index.html": PAGE})
        other = self.site({"/": PAGE})
        _, shell, _ = self.build({"apps": [{"name": "P", "url": site.url}, {"name": "Q", "url": other.url}]})
        self.assertIn('data-start="web/index.html"', shell)

    def test_a_start_page_is_kept_only_when_it_is_not_a_login_or_a_leak(self):
        cases = {
            "login address": ({"/": to("/accounts/login/"), "/accounts/login/": PAGE}, "looks like a login"),
            "another site": ({"/": to("http://other.example/x")}, "another site"),
            "cookie": ({"/": (302, [("Location", "/home"), ("Set-Cookie", "s=1")], b""), "/home": PAGE}, "cookie"),
            "password field": ({"/": to("/home"), "/home": (200, [], b'<input type="password">')}, "password field"),
            "refused": ({"/": (401, [], b"")}, "answers 401"),
            "loop": ({"/": to("/a"), "/a": to("/b"), "/b": to("/c"), "/c": to("/d"), "/d": PAGE}, "redirections"),
            "no redirection": ({"/": PAGE}, ""),
        }
        for label, (routes, why) in cases.items():
            with self.subTest(label):
                site = self.site(routes)
                conf, _, message = self.build({"apps": [{"name": "P", "url": site.url}]})
                self.assertNotIn("return 302 $sd_prefix/", conf)
                self.assertIn("start - (default)", message)
                self.assertIn(why, message)

    def test_an_app_that_does_not_answer_keeps_what_was_found(self):
        routes = {"/": to("/web/index.html"), "/web/index.html": PAGE}
        site = self.site(routes)
        entry = {"name": "P", "url": site.url}
        self.build({"apps": [entry]})
        site.close()
        conf, _, message = self.build({"apps": [entry]})
        self.assertIn("return 302 $sd_prefix/web/index.html;", conf)
        self.assertIn("not looked at", message)
        self.assertIn("kept as last time: web/index.html", message)

    def test_an_app_that_never_answered_gets_nothing(self):
        conf, _, message = self.build({"apps": [{"name": "P", "url": "http://127.0.0.1:9"}]})
        self.assertNotIn("return 302 $sd_prefix/", conf)
        self.assertIn("P: not looked at", message)

    def test_a_server_error_learns_nothing(self):
        site = self.site({"/": (503, [], b"")})
        self.build({"apps": [{"name": "P", "url": site.url}]})
        with open(self.file, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), {site.url + "/": ""})
        self.assertIn("answers 503", self.build({"apps": [{"name": "P", "url": site.url}]})[2])

    def test_a_start_page_written_by_hand_is_never_replaced(self):
        site = self.site({"/": to("/other"), "/other": PAGE})
        conf, _, message = self.build({"apps": [{"name": "P", "url": site.url, "start": "mine.html"}]})
        self.assertIn("return 302 $sd_prefix/mine.html;", conf)
        self.assertNotIn("/other", conf)
        self.assertIn("start mine.html (set)", message)

    def test_apps_with_every_setting_written_keep_the_same_configuration(self):
        site = self.site({"/": to("/web/index.html"), "/web/index.html": PAGE})
        # An app behind a login: its root leads to the login page
        gate = self.site({"/": to("/login/"), "/login/": PAGE})
        options = {"apps": [
            {"name": "Plex", "url": site.url, "start": "web/index.html", "hide_proxy": True,
             "rewrite": True, "inject_script": True, "verify_tls": "auto"},
            {"name": "Immo", "url": gate.url}]}
        off = build(dict(options, auto_settings="off"))[0]
        self.assertEqual(self.build(options)[0], off)

    def test_the_first_start_only_tells(self):
        site = self.site({"/": to("/web/index.html"), "/web/index.html": PAGE})
        options = {"apps": [{"name": "P", "url": site.url}]}
        os.remove(self.file)
        conf, _, message = self.build(options)
        self.assertNotIn("return 302 $sd_prefix/", conf)
        self.assertIn("detection: first start, nothing is applied", message)
        self.assertIn("start page web/index.html found, not applied (first start of the detection", message)
        self.assertIn("start - (default)", message)
        # What was found is kept: the next start applies it
        conf, _, message = self.build(options)
        self.assertIn("return 302 $sd_prefix/web/index.html;", conf)
        self.assertNotIn("first start", message)

    def test_a_start_in_report_mode_is_not_a_first_start_for_the_next_apply(self):
        site = self.site({"/": to("/web/index.html"), "/web/index.html": PAGE})
        os.remove(self.file)
        self.build({"apps": [{"name": "P", "url": site.url}]}, "report")
        conf, _, _ = self.build({"apps": [{"name": "P", "url": site.url}]})
        self.assertIn("return 302 $sd_prefix/web/index.html;", conf)

    def test_report_mode_only_tells(self):
        site = self.site({"/": to("/web/index.html"), "/web/index.html": PAGE})
        conf, _, message = self.build({"apps": [{"name": "P", "url": site.url}]}, "report")
        self.assertNotIn("return 302 $sd_prefix/", conf)
        self.assertIn("found, not applied (auto_settings: report)", message)

    def test_off_mode_sends_no_request(self):
        site = self.site({"/": to("/web/index.html")})
        os.remove(self.file)
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            found, notes, facts = run.detect(run.read_apps({"apps": [{"name": "P", "url": site.url}]}), "off",
                                             path=self.file)
        self.assertEqual((found, notes, facts["apps"], site.seen), ({}, [], {}, []))
        self.assertFalse(os.path.exists(self.file))

    def test_requests_are_plain_gets_without_the_headers_of_the_configuration(self):
        site = self.site({"/": PAGE})
        self.build({"apps": [{"name": "P", "url": site.url, "headers": "X-Token: abc", "hide_proxy": True}]})
        self.assertEqual(site.seen, [("/", None)])

    def test_a_different_answer_to_a_relayed_request_is_suggested_not_applied(self):
        def root(request):
            return (401, [], b"") if request.headers.get("X-Forwarded-For") else PAGE
        site = self.site({"/": root})
        conf, _, message = self.build({"apps": [{"name": "P", "url": site.url}]})
        self.assertIn("answers differently (status 200, then 401)", message)
        self.assertIn("hide_proxy", message)
        self.assertNotIn('proxy_set_header X-Forwarded-For "";', conf)
        self.assertIn("hide_proxy off (default)", message)
        # Said once it is set
        _, _, message = self.build({"apps": [{"name": "P", "url": site.url, "hide_proxy": False}]})
        self.assertNotIn("answers differently", message)

    def test_a_gateway_answer_suggests_headers_and_changes_nothing(self):
        site = self.site({"/": (403, [], b"")})
        conf, _, message = self.build({"apps": [{"name": "P", "url": site.url}]})
        self.assertIn("answers 403 to a plain request", message)
        self.assertIn("headers - (default)", message)
        self.assertEqual(conf, build({"apps": [{"name": "P", "url": site.url}]})[0])

    def test_each_app_that_was_looked_at_gets_one_line(self):
        plain = self.site({"/": PAGE})
        found = self.site({"/": to("/web/index.html"), "/web/index.html": PAGE})
        gate = self.site({"/": to("/login/"), "/login/": PAGE})
        written = self.site({"/": PAGE})
        _, _, message = self.build({"apps": [
            {"name": "Plain", "url": plain.url}, {"name": "Found", "url": found.url},
            {"name": "Gate", "url": gate.url}, {"name": "Written", "url": written.url, "start": "mine.html"},
            {"name": "Off", "url": "http://127.0.0.1:9"}, {"name": "OffWritten", "url": "http://127.0.0.1:9", "start": "a"}]})
        lines = message.split("\n")
        for name, expected in [
                ("Plain", "no start page needed (the root of the app answers)"),
                ("Found", "start page web/index.html found (the address redirects there) and applied"),
                ("Gate", "no start page applied (the page looks like a login (its address))"),
                ("Written", "start page written in the configuration, not replaced"),
                ("Off", "not looked at ("),
                ("OffWritten", "start page written in the configuration, not replaced; not looked at (")]:
            with self.subTest(name):
                said = [line for line in lines if line.startswith(f"[side_door] {name}: ") and expected in line]
                self.assertEqual(len(said), 1, lines)

    def test_a_failed_check_of_the_relayed_request_is_said(self):
        app = run.read_apps({"apps": [{"name": "P", "url": "http://h"}]})[0]

        def get(app_, path, deadline, headers=None):
            if headers:
                raise run.Failed("TimeoutError")
            return 200, "", False, b""
        result = run.probe_app(app, get)
        self.assertEqual([each["line"] for each in result["hints"]],
                         ["hide_proxy not checked: the request that looks relayed failed (TimeoutError)"])

    def report(self, options, mode="apply"):
        shell = self.build(options, mode)[1]
        return shell[shell.index('<section id="report"'):shell.index("</section>")]

    def test_the_report_says_the_settings_with_their_origin(self):
        site = self.site({"/": to("/web/index.html"), "/web/index.html": PAGE})
        other = self.site({"/": PAGE})
        page = self.report({"apps": [{"name": "P", "url": site.url, "inject_script": False},
                                     {"name": "Q", "url": other.url, "headers": "X-Token: secret"}]})
        self.assertIn("<h3>P</h3>", page)
        self.assertIn("<tr><td>start</td><td>web/index.html</td><td class=\"muted\">detected</td></tr>", page)
        self.assertIn("<tr><td>inject_script</td><td>off</td><td class=\"muted\">set</td></tr>", page)
        self.assertIn("<tr><td>rewrite</td><td>on</td><td class=\"muted\">default</td></tr>", page)
        self.assertIn("<tr><td>headers</td><td>X-Token</td><td class=\"muted\">set</td></tr>", page)
        self.assertIn("Detection: start page web/index.html found (the address redirects there) and applied.", page)
        self.assertIn("Detection: no start page needed (the root of the app answers).", page)
        self.assertIn("auto_settings: apply.", page)
        # Neither a value of 'headers' nor the address of an app
        self.assertNotIn("secret", page)
        self.assertNotIn("127.0.0.1", page)

    def test_the_report_gives_the_suggestions_and_their_warning(self):
        def root(request):
            return (401, [], b"") if request.headers.get("X-Forwarded-For") else PAGE
        relayed = self.site({"/": root})
        guarded = self.site({"/": (403, [], b"")})
        quiet = self.site({"/": PAGE})
        options = {"apps": [{"name": "A", "url": relayed.url}, {"name": "B", "url": guarded.url},
                            {"name": "C", "url": quiet.url}]}
        shell = self.build(options)[1]
        page = self.report(options)
        self.assertIn("<b>hide_proxy</b>: suggestion, not applied.", page)
        self.assertIn("Answers differently (status 200, then 401) when the request looks relayed. "
                      "If it asks for a login only through Side Door, set hide_proxy.", page)
        self.assertIn("Never set automatically: it opens the app without login to whoever may open it in Side Door.", page)
        self.assertIn("<b>headers</b>: suggestion, not applied.", page)
        self.assertIn("Answers 403 to a plain request.", page)
        self.assertEqual(page.count("suggestion, not applied"), 2)
        # The button of the row counts them
        self.assertIn('<span class="badge">2</span></button>', shell)
        # Nothing to suggest: no count
        self.assertNotIn('class="badge"', self.build({"apps": [{"name": "A", "url": quiet.url},
                                                              {"name": "B", "url": quiet.url}]})[1])

    def test_the_report_says_why_an_app_was_not_looked_at(self):
        page = self.report({"apps": [{"name": "Off", "url": "http://127.0.0.1:9"},
                                     {"name": "Two", "url": "http://127.0.0.1:9/x"}]})
        self.assertIn("Detection: not looked at (", page)
        page = self.report({"apps": [{"name": "Off", "url": "http://127.0.0.1:9"}, {"name": "Two", "url": "http://h"}]},
                           "off")
        self.assertIn("auto_settings: off.", page)
        self.assertEqual(page.count("Detection: not looked at (auto_settings: off)."), 2)

    def test_the_report_of_the_first_start_and_of_the_report_mode(self):
        site = self.site({"/": to("/web/index.html"), "/web/index.html": PAGE})
        options = {"apps": [{"name": "P", "url": site.url}, {"name": "Q", "url": site.url + "/q/"}]}
        self.assertIn("auto_settings: report. Nothing is applied", self.report(options, "report"))
        os.remove(self.file)
        page = self.report(options)
        self.assertIn("First start of the detection: nothing was applied", page)
        self.assertIn("found, not applied (first start of the detection: restart to apply it).", page)

    def test_what_an_app_answers_is_escaped_in_the_report(self):
        site = self.site({"/": to("/web/<b>x</b>"), "/web/<b>x</b>": PAGE})
        shell = self.build({"apps": [{"name": "<i>P</i>", "url": site.url}, {"name": "Q", "url": site.url}]})[1]
        self.assertNotIn("<i>P</i>", shell)
        self.assertNotIn("<b>x</b>", shell)
        self.assertIn("&lt;i&gt;P&lt;/i&gt;", shell)

    def test_the_tabs_page_is_valid_with_the_report(self):
        shell = self.build({"apps": [{"name": "P", "url": "http://127.0.0.1:9"}, {"name": "Q", "url": "http://h"}]})[1]
        self.assertNotIn("%(", shell)
        self.assertEqual(shell.count('class="info"'), 1)
        self.assertIn('title="Detected settings / Réglages détectés"', shell)

    def test_the_mode_of_auto_settings(self):
        self.assertEqual(run.auto_mode({}), "apply")
        self.assertEqual(run.auto_mode({"auto_settings": "report"}), "report")
        self.assertEqual(run.auto_mode({"auto_settings": "off"}), "off")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(run.auto_mode({"auto_settings": "x"}), "apply")


if __name__ == "__main__":
    unittest.main()
