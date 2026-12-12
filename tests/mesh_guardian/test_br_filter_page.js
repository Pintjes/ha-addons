// © 2026 Pintjes. All rights reserved. See LICENSE.
// 2.40.26: the border router list says which Thread network it shows (brFilterText), and on a phone
// the buttons with a text of a node panel keep their width. Fictitious values only.
const fs = require("fs");
const page = fs.readFileSync(process.argv[2], "utf8");   // the page, given by run_all.py
const assert = (c, m) => { if (!c) { console.error("FAIL", m); process.exit(1); } };
// the phone rule of the small icon buttons no longer squeezes the buttons of the panel
const narrow = page.indexOf("body.narrow .act { width: 36px; height: 36px; }");
const fix = page.indexOf("body.narrow .sheet-acts .act { width: auto; height: 40px; }");
assert(narrow > 0 && fix > narrow, "narrow rule for the panel buttons, after the icon one");
// brFilterText, run on made-up states
const src = page.slice(page.indexOf("function brFilterText("), page.indexOf("// state of a border router:"));
const T = {brf_nodes: "nodes {net} {n}", brf_pref: "pref {net} {n}", brf_unknown: "unknown {n}", brf_all: "all {n}", brf_nonet: "nonet {n}"};
const F = (k, v) => T[k].replace(/\{(\w+)\}/g, (_, x) => v[x]);
const brFilterText = new Function("F", src + "; return brFilterText;")(F);
assert(brFilterText(null, 2) === "", "no state");
assert(brFilterText({source: "nodes", hidden: 0, networks: 1, no_network: 0, names: ["Net A"]}, 1) === "", "nothing to say");
assert(brFilterText({source: "nodes", hidden: 1, networks: 2, no_network: 0, names: ["Net A"]}, 1) === "nodes Net A 1", "hidden");
assert(brFilterText({source: "preferred", hidden: 1, networks: 2, no_network: 0, names: []}, 1) === "pref ? 1", "preferred");
assert(brFilterText({source: null, hidden: 0, networks: 2, no_network: 0}, 2) === "unknown 2", "unknown");
assert(brFilterText({source: "nodes", hidden: 0, networks: 1, no_network: 1, names: ["Net A"]}, 2) === "nonet 1", "no network");
assert(brFilterText({all: true, source: "nodes", hidden: 0, networks: 2, no_network: 0}, 2) === "all 2", "all networks");
// the words exist in English and French
for (const k of ["brf_nodes", "brf_pref", "brf_unknown", "brf_all", "brf_nonet", "brf_card"])
  assert((page.match(new RegExp(k + ':"', "g")) || []).length === 2, "EN and FR: " + k);
console.log("OK");
