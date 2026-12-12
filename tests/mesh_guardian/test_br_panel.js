// © 2026 Pintjes. All rights reserved. See LICENSE.
// 2.41.3: the panel of a border router: header with its state on the right, sections of lines
// "label | value", the nodes as pills, the identity folded, a red Delete at the bottom, no explaining text.
// The real openBr() runs against a small fake page. Fictitious values only.
const fs = require("fs");
const page = fs.readFileSync(process.argv[2], "utf8");   // the page, given by run_all.py
const assert = (c, m) => { if (!c) { console.error("FAIL", m); process.exit(1); } };

const dict = lang => {
  const a = page.search(new RegExp("^\\s*" + lang + ": \\{", "m"));
  const b = lang === "en" ? page.search(/^\s*fr: \{/m) : page.length;
  const d = {};
  for (const m of page.slice(a, b).matchAll(/\b(\w+):"((?:[^"\\]|\\.)*)"/g)) d[m[1]] = m[2].replace(/\\"/g, '"');
  return d;
};
const TEXT = {en: dict("en"), fr: dict("fr")};
const grab = (re, what) => { const m = page.match(re); assert(m, what); return m[0]; };
const code = [grab(/^const F = .*$/m, "F"), grab(/^const brState = .*$/m, "brState"), grab(/^const brRole = .*$/m, "brRole"),
  grab(/^function openBr\(id\) \{[\s\S]*?\n\}/m, "openBr")].join("\n");
const ROLES = {en: {leader: "Leader router", router: "Router", child: "End device"}, fr: {leader: "Routeur leader", router: "Routeur", child: "Appareil final"}};

function render(lang, D, id) {
  const out = {};
  const run = new Function("D", "L", "esc", "dec", "IC", "ACT_ICON", "dt", "ago", "secOpen", "openSheet", "LANG", "tipI",
    "let openId = 1;\n" + code + "\nopenBr(" + JSON.stringify(id) + ");");
  const SRC = {en: {mdns: "announcement"}, fr: {mdns: "annonce"}};
  const L = k => k === "roles" ? ROLES[lang] : k === "br_src" ? SRC[lang] : TEXT[lang][k];
  run(D, L, s => String(s).replace(/&/g, "&amp;"), v => String(v), {ok: "OK", bad: "BAD", warn: "WARN"}, {remove: "TRASH"},
    t => "T" + t, t => "AGO", (key, open) => open, html => { out.html = html; }, lang, text => `<i class="tipi" title="${text}"></i>`);
  return out.html;
}
const now = Date.now() / 1000;
const br = (o = {}) => Object.assign({id: "b0", name: "Hub A", online: true, role: "leader", primary: true, partition: 7, omr: "fd00:1:2:3::/64",
  ha: true, detached_24h: 0, detaches: [now - 3600, now - 90000, now - 20 * 86400], last_contact: now - 30, contact_src: "mdns", same_subnet: true,
  network_name: "Demo net", addresses: ["fd00::1", "192.0.2.1"], vendor: "Demo", model: "Hub", ext_address: "00aa", ext_pan: "11bb",
  interface: "wpan0", preferred: true, usb_latency: {avg_ms: 3.4}}, o);
const base = () => ({border_routers: [br(), br({id: "b1", name: "Hub B", ha: false, role: "router", primary: false, preferred: false})],
  rows: [{name: "Node 1", route: {br: "Hub A"}, parent: "Hub A"}, {name: "Node 2", route: {br: "Hub A"}, parent: "Node 1"}, {name: "Node 3", route: {br: "Hub B"}}],
  network: {omr_changes_24h: 3}, anchor: {wanted: "fd00:1:2:3::/64", enforced: true, report: {anchored_since: "2026-12-01T10:00:00"}, proposal: null}});

let h = render("en", base(), "b0");
assert(h.includes("<h3>Hub A</h3>") && !h.slice(0, h.indexOf("</header>")).includes("Demo"), "name alone in the header");
assert(h.includes('brbadge">online</span>') && h.includes('class="x"'), "state on the right, cross");
for (const t of ["Thread network", "OMR prefix", "Stability", "Nodes", "Identity"]) assert(new RegExp(`<summary[^>]*>${t}</summary>`).test(h), "section " + t);
assert(h.includes("<span>Role</span><span>Leader router · Primary</span>"), "role and primary");
assert(h.includes("<span>Android & iOS credentials</span><span>Yes</span>") && h.includes("<span>Same subnet as Home Assistant</span><span>Yes</span>"), "yes / no");
assert(h.includes('<span>Fixed prefix</span><span><span class="okv">Active</span></span>'), "fixed prefix active in green");
assert(h.includes('<span class="mono">fd00:1:2:3::/64</span>') && h.includes("<span>Fixed since</span>") && h.includes("<span>Changes in 24 h</span><span>3</span>"), "prefix lines");
assert(h.includes("<span>Detaches (7 d)</span><span>2</span>") && h.includes("<span>Radio over USB/IP</span>"), "stability lines");
assert(h.includes('<h4 class="sub">Routed via this border router (2)</h4>') && h.includes('<h4 class="sub">Direct children (1)</h4>')
  && h.includes('<span class="ftag">Node 1</span>'), "nodes as pills");
assert(/data-sec="br_tech"><summary>Identity/.test(h) && !/data-sec="br_tech" open/.test(h), "identity folded");
assert(h.includes('class="brdel"') && h.includes('id="brRemove"') && h.includes("<span>Delete</span>") && !h.includes("Remove from the list"), "red Delete");
assert(!h.includes('class="advice') && !h.includes("tipi") && h.includes('<summary title="Fixed by Thread Anchor">OMR prefix</summary>'), "no advice block, one short bubble on the prefix section");
assert(!h.includes("Before the anchoring") && !h.includes("<ul>"), "no old comparison, no list of times");

// not imposed, not in place, a proposal; a border router that is not the one of Home Assistant; offline
let d = base(); d.anchor = {wanted: null, proposal: "fd00:9::/64"};
h = render("en", d, "b0");
assert(h.includes('<span>Fixed prefix</span><span><span class="">Not fixed</span></span>') && h.includes('<span>Prefix to fix: fd00:9::/64</span>') && h.includes('id="ancSet" data-p="fd00:9::/64"'), "not fixed, button kept");
d = base(); d.anchor.enforced = false;
assert(render("en", d, "b0").includes('class="warnv">Not in place'), "not in place");
h = render("en", base(), "b1");
assert(!h.includes("<span>Fixed prefix</span>") && h.includes('<span class="mono">fd00:1:2:3::/64</span>'), "no fixed prefix line elsewhere");
assert(!h.includes("Changes in 24 h"), "2.41.4: prefix changes only in the panel of the border router of Home Assistant");
d = base(); d.border_routers[1].online = false; d.border_routers[1].since = now - 3000;
h = render("en", d, "b1");
assert(h.includes('st bad brbadge">Offline since T') && !h.includes("Routed via") && !h.includes("advice"), "offline: red badge, no nodes, no red block");
d = base(); d.border_routers[0].role = "child";
assert(render("en", d, "b0").includes('title="Does not relay traffic"'), "end device tip");
assert(page.includes('USB/IP <span class="okv">') && !page.includes("br_usb:") && page.includes('br_primary_tip:"Primary BBR (multicast)"'), "card: USB/IP Active, short texts");
assert(page.includes('br_remove_confirm:"Delete {n}?"') && page.includes('br_remove_confirm:"Supprimer {n} ?"') && !page.includes("br_remove_active"), "confirmation");

// French
h = render("fr", base(), "b0");
for (const t of ["Réseau Thread", "Préfixe OMR", "Stabilité", "Identité"]) assert(new RegExp(`<summary[^>]*>${t}</summary>`).test(h), "fr " + t);
assert(h.includes("<span>Rôle</span><span>Routeur leader · Primaire</span>") && h.includes("<span>Oui</span>") && h.includes("Actif") && h.includes("Préfixe imposé"), "fr lines");
assert(h.includes("Routées via ce border router (2)") && h.includes("Enfants directs (1)") && h.includes("<span>Supprimer</span>") && h.includes("Imposé depuis")
  && h.includes("Changements en 24 h") && h.includes("Décrochages (7 j)") && h.includes("Identifiants Android & iOS"), "fr texts");
console.log("OK");
