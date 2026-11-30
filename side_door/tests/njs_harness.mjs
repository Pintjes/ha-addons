// © 2026 Pintjes
// SPDX-License-Identifier: GPL-3.0-or-later
// One answer of an app run through njs/side_door.js with node, for
// test_build.py. In the add-on, nginx runs this file with njs: test_live.py
// checks that.
//
// stdin:  {"source": text written by run.script(), "status", "variables",
//          "asked": headers of the request, "headers": answer of the app,
//          "chunks": its body in pieces, "uri": path asked}
// stdout: {"headers": answer sent to the browser, "body", "warnings"}
let input = "";
for await (const piece of process.stdin) input += piece;
const asked = JSON.parse(input);
const module = await import("data:text/javascript;base64," + Buffer.from(asked.source, "utf8").toString("base64"));
const sent = [];
const warnings = [];
const r = {
  status: asked.status,
  variables: asked.variables,
  uri: asked.uri || "/app/one/w.js",
  headersIn: asked.asked || {},
  headersOut: asked.headers,
  error: (text) => { throw new Error(text); },
  warn: (text) => warnings.push(text),
  sendBuffer: (data) => sent.push(Buffer.from(data)),
};
// What nginx sends to the app as "Cookie" (js_set), from the request alone
const cookie = module.default.appCookies(r);
// Who may reach the app, and which tabs page (js_set)
const allowed = module.default.allowed(r);
const tabs = module.default.tabsPage(r);
// What these two said, apart from what the answer of the app makes the script say
const said = warnings.splice(0);
module.default.headers(r);
asked.chunks.forEach((chunk, n) => {
  module.default.body(r, Buffer.from(chunk, "utf8"), { last: n === asked.chunks.length - 1 });
});
process.stdout.write(JSON.stringify({ headers: r.headersOut, body: Buffer.concat(sent).toString("utf8"), warnings, cookie, allowed, tabs, said }));
