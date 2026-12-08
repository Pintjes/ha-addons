// 2.41.2: the card at the top of the page: the verdict title alone (no sub-text) and four tiles of one
// format (label, big value, one line "label: value"); the prefix changes line of the border router panel.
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
const code = [grab(/^const F = .*$/m, "F"), grab(/^const P2 = .*$/m, "P2"), grab(/^const NETS = .*$/m, "NETS"),
  grab(/^function todoGroups\(issues\) \{[\s\S]*?\n\}/m, "todoGroups"), grab(/^function renderHero\(\) \{[\s\S]*?\n\}/m, "renderHero")].join("\n");

function render(lang, D) {
  const out = {};
  const run = new Function("D", "L", "net", "lvl", "esc", "dec", "IC", "$", "q_unused",
    code + "\nrenderHero();");
  run(D, k => TEXT[lang][k], r => r.network, r => r.advice_level === "low" ? "info" : "warn", s => String(s),
    v => String(v), {ok: "OK", bad: "BAD", warn: "WARN", bulb: "BULB"}, () => out, null);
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
// nothing of the old card
for (const gone of ["Matter commands", "Back · 24", "Prefix changes", "facts"]) assert(!h.includes(gone), gone);

// 3 nodes unavailable: red
let d = base(); d.rows = [node(1), node(2, {available: false}), node(3, {available: false}), node(4, {available: false})];
h = render("en", d);
assert(h.includes("<h3>3 nodes unavailable</h3>") && h.includes("verdict bad"), "3 nodes unavailable");
assert(/tile bad"[^>]*><span>Nodes<\/span>/.test(h) && h.includes("1 / 4"), "nodes tile red");
d.rows = [node(1), node(2, {available: false})];
assert(render("en", d).includes("<h3>1 node unavailable</h3>"), "singular");

// storm, border router offline, partitions: orange
d = base(); d.network.storm = true;
h = render("en", d);
assert(h.includes("<h3>Thread storm</h3>") && h.includes("verdict warn"), "storm");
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

// French
h = render("fr", base());
assert(h.includes("<h3>Tout va bien</h3>") && h.includes("Récupération auto.") && h.includes("Thread : <b>3</b> · Wi-Fi : <b>1</b>"), "fr");
assert(h.includes("Leader : <b>Hub A</b>") && h.includes("Préfixe imposé : ") && h.includes(">actif<") && h.includes(">Activée<"), "fr lines");
assert(h.includes("Récupérées en 24 h : <b>7</b>") && h.includes("Retours en 24 h\nAprès action : 7\nSeules : 19"), "fr recovered");
d = base(); d.border_routers[0].online = false; d.network.partitions = 2; d.network.storm = true;
h = render("fr", d);
assert(h.includes("<h3>Tempête Thread · 1 border router hors ligne · 2 partitions</h3>"), "fr title");
d = base(); d.rows[1].available = false; d.rows[2].available = false;
assert(render("fr", d).includes("<h3>2 nodes indisponibles</h3>"), "fr nodes");

// the border router card no longer carries the prefix line; its panel gets the prefix changes of 24 h
assert(!page.includes("function ancLine(") && !page.includes("ancLine("), "no prefix line in the border router card");
assert(page.includes('L("br_pfx_chg")') && page.includes("omr_changes_24h"), "prefix changes in the panel");
assert(TEXT.en.br_pfx_chg === "Prefix changes in 24 h" && TEXT.fr.br_pfx_chg === "Changements de préfixe en 24 h", "panel texts");
console.log("OK");
