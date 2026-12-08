// 2.41.0: the page shows the verdict, the devices and short advice, nothing technical.
// (a) the columns, (b) no radio figure or technical word in what the page draws, (c) the advice text,
// (d) the button "Fix this prefix" stays (in an advice card), (e) on a phone the buttons with a text of
// a node panel keep their width. Fictitious values only.
const fs = require("fs");
const page = fs.readFileSync(process.argv[2], "utf8");   // the page, given by run_all.py
const assert = (c, m) => { if (!c) { console.error("FAIL", m); process.exit(1); } };
// (a) six columns: node, status, power, last contact, advice, actions
const cols = page.slice(page.indexOf("const COLS = ["), page.indexOf("function sorter()"));
assert(JSON.stringify([...cols.matchAll(/\{k:"(\w+)"/g)].map(m => m[1])) === JSON.stringify(["node", "status", "bat", "last", "adv", "act"]), "columns: " + cols);
for (const gone of ['id="brs"', 'id="anchor"', "colmenu", "colset", "openBr(", "renderBrs", "renderAnchor", "chart("])
  assert(!page.includes(gone), "removed from the page: " + gone);
// (b) what the page draws (after its texts and its icons) holds no radio figure
const code = page.slice(page.indexOf("// ------------------------------------------------------------ formatting"));
for (const word of ["LQI", "dBm", "OMR", "partition"])
  assert(!code.replace(/anc_btn[^\n]*/g, "").includes(word), "technical word in the code of the page: " + word);
// the node table and the panel read no radio value
const draw = code.slice(code.indexOf("function renderList()"), code.indexOf("// ------------------------------------------------------------ actions on one node")) +
  code.slice(code.indexOf("async function openNode("), code.indexOf("// ------------------------------------------------------------ pairing codes"));
assert(!/rssi|lqi|rtt_|\.route\b|neighbors/.test(draw), "a radio value is drawn");
// (c) the advice as one short text: title, then what to do; a title that ends with "?" is not followed by a dot
const src = page.slice(page.indexOf("const adviceMore"), page.indexOf("// a silent node is only shown"));
const adviceText = new Function(src + "; return adviceText;")();
assert(adviceText({}) === "", "no advice");
assert(adviceText({advice: "Find a new link", advice_more: "It hears Lamp better than its parent."}) === "Find a new link. It hears Lamp better than its parent.", "title and sentence");
assert(adviceText({advice: "Check its power", advice_more: null}) === "Check its power.", "title alone");
assert(adviceText({advice: "Power cut in Hall?", advice_more: "3 other mains nodes dropped together."}) === "Power cut in Hall? 3 other mains nodes dropped together.", "question");
// (d) "Fix this prefix": the button of an advice card, with its words in English and French
assert(page.includes('id="ancSet" data-p="${esc(prop)}"') && page.includes('anc_btn:"Fix this prefix"') && page.includes('anc_btn:"Imposer ce préfixe"'), "fix this prefix");
assert(page.includes('closest("#ancSet")') && page.includes('fetch("api/anchor"'), "its handler");
// the quality of the network: one word, no figure
const hero = page.slice(page.indexOf("function renderHero()"), page.indexOf("// \"Fix this prefix\""));
assert(hero.includes('L("q_lab")[k]') && !hero.includes("q.score)") && !hero.includes("dec(") && !hero.includes("%"), "quality in one word");
// (e) the phone rule of the small icon buttons no longer squeezes the buttons of the panel
const narrow = page.indexOf("body.narrow .act { width: 36px; height: 36px; }");
const fix = page.indexOf("body.narrow .sheet-acts .act { width: auto; height: 40px; }");
assert(narrow > 0 && fix > narrow, "narrow rule for the panel buttons, after the icon one");
console.log("OK");
