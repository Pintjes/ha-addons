// © 2026 Pintjes. All rights reserved. See LICENSE.
// 2.41.2/2.41.3: the card at the top of the page: the verdict title alone (no sub-text), five tiles of one
// format (label, big value, one line "label: value"; the fifth is the quality) and, under them, one thin bar per
// part of the quality; the prefix changes line of the border router panel.
// The real renderHero() runs against a small fake page. Fictitious values only.
const fs = require("fs");
const page = fs.readFileSync(process.argv[2], "utf8");   // the page, given by run_all.py
const assert = (c, m) => { if (!c) { console.error("FAIL", m); process.exit(1); } };

// the texts of one language, read from the page
const dict = lang => {
  const a = page.search(new RegExp("^\\s*" + lang + ": \\{", "m"));
  const b = lang === "en" ? page.search(/^\s*fr: \{/m) : page.length;
  const d = {};
  for (const m of page.slice(a, b).matchAll(/\b(\w+):"((?:[^"\\]|\\.)*)"/g)) d[m[1]] = m[2].replace(/\\"/g, '"');
  return d;
};
const TEXT = {en: dict("en"), fr: dict("fr")};
const grab = (re, what) => { const m = page.match(re); assert(m, what); return m[0]; };
const code = [grab(/^const F = .*$/m, "F"), grab(/^const P2 = .*$/m, "P2"), grab(/^const NETS = .*$/m, "NETS"), grab(/^const WEIGHTS = .*$/m, "WEIGHTS"),
  grab(/^function bar\(v, v24\) \{[\s\S]*?\n\}/m, "bar"),
  grab(/^function todoGroups\(issues\) \{[\s\S]*?\n\}/m, "todoGroups"), grab(/^function renderHero\(\) \{[\s\S]*?\n\}/m, "renderHero")].join("\n");

function render(lang, D) {
  const out = {};
  const run = new Function("D", "L", "net", "lvl", "esc", "dec", "IC", "$", "q_unused",
    code + "\nrenderHero();");
  const OBJ = {en: {q_lab: ["poor", "to watch", "good", "excellent"], q_parts: {availability: "Availability", radio: "Radio", outages: "Outages", backbone: "Backbone", partition: "Partition"}},
    fr: {q_lab: ["mauvais", "à surveiller", "bon", "excellent"], q_parts: {availability: "Disponibilité", radio: "Radio", outages: "Coupures", backbone: "Ossature", partition: "Partition"}}};
  run(D, k => OBJ[lang][k] || TEXT[lang][k], r => r.network, r => r.advice_level === "low" ? "info" : "warn", s => String(s),
    v => String(Math.round(v * 10) / 10), {ok: "OK", bad: "BAD", warn: "WARN", bulb: "BULB"}, () => out, null);
  return out.innerHTML;
}
const node = (i, o = {}) => Object.assign({id: "0x" + i, name: "Node " + i, network: "thread", available: true}, o);
const base = () => ({
  rows: [node(1), node(2), node(3), node(4, {network: "wifi"})],
  border_routers: [{name: "Hub A", online: true}, {name: "Hub B", online: true}],
  network: {partitions: 1, leader: "Hub A", auto_recovery: true, storm: false, returns_24h: {after: 7, own: 19}},
  anchor: {wanted: "fd00::/64", enforced: true}, quality: null,
});

// normal state
let h = render("en", base());
assert(h.includes("<h3>All good</h3>") && !h.includes("<p>"), "title alone, no sub-text");
assert(h.includes("verdict ok"), "green verdict");
for (const t of ["Nodes", "Border routers", "Partitions", "Automatic recovery"]) assert(h.includes(`<span>${t}</span>`), "tile " + t);
assert(h.includes("4 / 4") && h.includes("2 / 2"), "values");
assert(h.includes("Thread: <b>3</b> · Wi-Fi: <b>1</b>") && !h.includes("Ethernet"), "networks line, Ethernet only when there is one");
assert(h.includes("Leader: <b>Hub A</b>"), "leader line");
assert(h.includes('Fixed prefix: <b><span class="ok">active</span></b>'), "fixed prefix line, green");
assert(h.includes('<span class="ok">Enabled</span>') && h.includes("Recovered in 24 h: <b>7</b>"), "recovery tile");
assert(h.includes('title="Returns in 24 h\nAfter action: 7\nOn their own: 19"'), "tooltip of the recovery tile");
assert(!/tile (bad|warn)/.test(h), "no tile in default");
assert(h.includes("<span>Quality</span>") && h.includes("The score starts after a few minutes.") && !h.includes("mbs"), "quality tile without a score yet");
// nothing of the old card
for (const gone of ["Matter commands", "Back · 24", "Prefix changes", "facts"]) assert(!h.includes(gone), gone);

// 3 nodes unavailable: red
let d = base(); d.rows = [node(1), node(2, {available: false}), node(3, {available: false}), node(4, {available: false})];
h = render("en", d);
assert(h.includes("<h3>3 nodes unavailable</h3>") && h.includes("verdict bad"), "3 nodes unavailable");
assert(/tile bad"[^>]*><span>Nodes<\/span>/.test(h) && h.includes("1 / 4"), "nodes tile red");
d.rows = [node(1), node(2, {available: false})];
assert(render("en", d).includes("<h3>1 node unavailable</h3>"), "singular");

// 2.41.4: a storm is not in the title; border router offline, partitions: orange
d = base(); d.network.storm = true;
h = render("en", d);
assert(h.includes("<h3>All good</h3>") && !h.includes("storm") && !page.includes("v_storm"), "storm not in the title");
d = base(); d.border_routers[1].online = false; d.network.partitions = 2;
h = render("en", d);
assert(h.includes("<h3>1 border router offline · 2 partitions</h3>") && h.includes("verdict warn"), "offline + partitions");
assert(/tile warn"[^>]*><span>Border routers<\/span>/.test(h) && h.includes("1 / 2"), "border routers tile orange");
assert(/tile warn"[^>]*><span>Partitions<\/span>/.test(h), "partitions tile orange");
// recovery off, no fixed prefix, no returns: grey, inactive, no line
d = base(); d.network.auto_recovery = false; d.network.returns_24h = null; d.anchor = null;
h = render("en", d);
assert(h.includes('<span class="off">Disabled</span>') && h.includes("inactive") && !h.includes("Recovered"), "off / inactive");
// Ethernet shown when there is one
d = base(); d.rows.push(node(5, {network: "ethernet"}));
assert(render("en", d).includes("Ethernet: <b>1</b>"), "ethernet");

// quality: the fifth tile and the five thin bars
const qual = () => Object.assign(base(), {quality: {score: 99.3, score_24h: 97.9, minutes: 60, capped: false, capped_24h: false,
  parts: {availability: 99.9, radio: 98, outages: 100, backbone: 95, partition: 100}, parts_24h: {availability: 99, radio: 97, outages: 99, backbone: 96, partition: 100}}});
h = render("en", qual());
assert(h.includes("<span>Quality · 60 min</span>") && h.includes("99.3 %") && h.includes("▲ +1.4 pts"), "quality tile: label, score, trend");
assert(h.includes("excellent · ") && h.includes("24h: 97.9 %"), "quality line: word and 24 h score");
assert((h.match(/class="tile /g) || []).length === 5, "five tiles");
assert((h.match(/class="mb /g) || []).length === 5 && h.indexOf('class="mbs"') > h.lastIndexOf('class="tile '), "five bars under the tiles");
for (const t of ["Availability", "Radio", "Outages", "Backbone", "Partition"]) assert(h.includes(`<span>${t}</span>`), "bar " + t);
assert(h.includes('<span class="num">99.9 %</span>') && h.includes('title="Now 99.9 % · 24h 99 % · weight 50 %"'), "bar value and its hover");
d = qual(); d.quality.score = 91; d.quality.score_24h = 91.02; d.quality.capped = true; d.quality.capped_24h = true;
h = render("en", d);
assert(h.includes("good · ") && !h.includes("pts</span>") && h.includes("capped: partitioned network") && h.includes("24 h capped at 70 %"), "good, no trend under 0.1, capped notes");
// the tile takes the colour of the situation, on the thresholds of its word: excellent / good neutral, to watch orange, poor red
const qTile = (score) => { const x = qual(); x.quality.score = score; return render("en", x); };
for (const [score, word, cls] of [[99.3, "excellent", ""], [90, "good", ""], [89.9, "to watch", "warn"], [80, "to watch", "warn"], [79.9, "poor", "bad"]]) {
  const t = qTile(score);
  assert(new RegExp(`class="tile ${cls}"[^>]*><span>Quality`).test(t) && t.includes(word + " · "), `quality ${score}: ${word}, tile "${cls}"`);
}
d = qual(); d.quality.minutes = 10;
assert(!render("en", d).includes("24h: 97.9") && !render("en", d).includes("pts</span>"), "no 24 h score and no trend in the first 30 minutes");

// French
h = render("fr", base());
assert(h.includes("<h3>Tout va bien</h3>") && h.includes("Récupération auto.") && h.includes("Thread : <b>3</b> · Wi-Fi : <b>1</b>"), "fr");
assert(h.includes("Leader : <b>Hub A</b>") && h.includes("Préfixe imposé : ") && h.includes(">actif<") && h.includes(">Activée<"), "fr lines");
assert(h.includes("Récupérées en 24 h : <b>7</b>") && h.includes("Retours en 24 h\nAprès action : 7\nSeules : 19"), "fr recovered");
d = base(); d.border_routers[0].online = false; d.network.partitions = 2; d.network.storm = true;
h = render("fr", d);
assert(h.includes("<h3>1 border router hors ligne · 2 partitions</h3>"), "fr title");
d = base(); d.rows[1].available = false; d.rows[2].available = false;
assert(render("fr", d).includes("<h3>2 nodes indisponibles</h3>"), "fr nodes");

// the border router card no longer carries the prefix line; its panel gets the prefix changes of 24 h
assert(!page.includes("function ancLine(") && !page.includes("ancLine("), "no prefix line in the border router card");
assert(page.includes('L("br_pfx_chg")') && page.includes("omr_changes_24h"), "prefix changes in the panel");
assert(TEXT.en.br_pfx_chg === "Changes in 24 h" && TEXT.fr.br_pfx_chg === "Changements en 24 h", "panel texts");
console.log("OK");
