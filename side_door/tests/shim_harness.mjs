// © 2026 Pintjes. All rights reserved. See LICENSE.
// web/shim.js run with node in a pretend page, for test_build.py. Prints what
// reaches the browser and what the app gets back.
// stdin: {"mark": mark of Side Door, "stored": mark kept by the browser,
//         "installed": the app already has a worker, "off": service workers
//         turned off for the app, "flow": "workers", "storage", "cookies" or
//         "router" ("code": a script of the app, run in the page),
//         "protocol": of Home Assistant ("https:" if not said), "jar": the
//         cookies the browser gives to the page, "write": cookies the app
//         writes in JavaScript, "leaves": what the tabs page answers when
//         the app goes to another site}
import fs from "node:fs";
import vm from "node:vm";
import { storageOf } from "./fake_browser.mjs";

let input = "";
for await (const piece of process.stdin) input += piece;
const asked = JSON.parse(input || "{}");

const ORIGIN = "https://ha.test";
const INGRESS = "/api/hassio_ingress/TOKEN";
const BASE = INGRESS + "/app/one/";
const seen = [];
const removed = [];
const started = [];
let reloads = 0;
const registration = (scope, scriptURL) => ({
  scope, scriptURL, active: {},
  unregister() { removed.push(scope); registrations.splice(registrations.indexOf(this), 1); return Promise.resolve(true); },
});
const HOME = registration(ORIGIN + "/", ORIGIN + "/sw-modern.js");
const registrations = [HOME, registration(ORIGIN + INGRESS + "/app/two/")];
if (asked.installed) registrations.push(registration(ORIGIN + BASE, ORIGIN + BASE + "sw.js"));
const kept = {
  caches: { "home-assistant": {}, "side_door/two/v1": {}, ...(asked.installed ? { "side_door/one/old": {} } : {}) },
  databases: { "ha-db": 1, "side_door/two/db": 1, "side_door/one/kept": 2 },
};

class ServiceWorkerContainer {
  register(script, options) {
    const url = new URL(script, ORIGIN + BASE + "page");
    const scope = new URL(options && options.scope !== undefined ? options.scope : "./", url).href;
    seen.push([String(script), options === undefined ? null : options]);
    const made = registration(scope, url.href);
    registrations.push(made);
    return Promise.resolve(made);
  }
  // As the browser: the registration with the longest scope over the address
  getRegistration(address) {
    const url = new URL(address === undefined ? "" : address, ORIGIN + BASE + "page").href;
    const over = registrations.filter((each) => url.startsWith(each.scope));
    return Promise.resolve(over.sort((a, b) => b.scope.length - a.scope.length)[0]);
  }
  getRegistrations() { return Promise.resolve(registrations.slice()); }
  get ready() { return Promise.resolve(HOME); }
  get controller() { return { scriptURL: HOME.scriptURL }; }
}
function storage(values) {
  return {
    getItem: (key) => (key in values ? values[key] : null),
    setItem: (key, value) => { values[key] = String(value); },
    removeItem: (key) => { delete values[key]; },
    key: (index) => Object.keys(values)[index] || null,
    get length() { return Object.keys(values).length; },
  };
}
const stored = asked.stored ? { "side_door_mark/side_door/one/": asked.stored } : {};

function Element() {}
Element.prototype.setAttribute = function () {};
function Document() {}
// The cookies of the page: what the browser gives, and what it is given
const written = [];
if (asked.flow === "cookies") {
  Object.defineProperty(Document.prototype, "cookie", {
    get() { return asked.jar || ""; }, set(value) { written.push(value); }, configurable: true,
  });
}
function XMLHttpRequest() {}
XMLHttpRequest.prototype.open = function () {};
XMLHttpRequest.prototype.send = function () {};
class Blob { constructor(pieces) { this.text = pieces.map((each) => (typeof each === "string" ? each : each.text)).join(""); } }
const blobs = [];
class PageURL extends URL {
  static createObjectURL(blob) { blobs.push(blob.text); return "blob:https://ha.test/" + blobs.length; }
  static revokeObjectURL(address) { revoked.push(String(address)); }
}
const revoked = [];
class Worker { constructor(url, options) { started.push(["Worker", String(url), options || null]); } }
class SharedWorker { constructor(url) { started.push(["SharedWorker", String(url)]); } }

const moved = [];
const attributes = { "data-base": BASE, "data-own": "http://app.test/", "data-sw": asked.off ? "off" : null };
const page = {
  URL: PageURL, setTimeout, Element, Document, XMLHttpRequest, ServiceWorkerContainer, Blob, Worker, SharedWorker,
  ...storageOf(kept),
  history: { state: null, pushState(state, title, url) { moved.push(url); }, replaceState() {} },
  navigation: { addEventListener(name, listener) { page.leaves = listener; } },
  addEventListener(name) { if (this !== page && this !== vm.runInContext("globalThis", page)) throw new TypeError("Illegal invocation"); moved.push("listens " + name); },
  location: { origin: ORIGIN, protocol: asked.protocol || "https:", host: "ha.test", pathname: BASE + "page", search: "", hash: "", reload() { reloads += 1; }, assign(url) { moved.push("goes " + url); } },
  localStorage: storage(stored),
  sessionStorage: storage({}),
  document: {
    currentScript: { src: ORIGIN + INGRESS + "/side_door_shim.js", getAttribute: (name) => attributes[name] },
  },
};
page.navigator = { serviceWorker: new ServiceWorkerContainer() };
page.caches = new page.CacheStorage();
page.indexedDB = new page.IDBFactory();
page.window = page;
page.top = page;
if (asked.leaves !== undefined) {
  // In the tabs page, which says whether it takes care of another site
  page.sideAsked = [];
  page.navigator.userActivation = { isActive: true };
  page.top = { location: { origin: ORIGIN, pathname: "/panel", assign(url) { moved.push("top " + url); } } };
  page.parent = { sideDoorLeaves(...said) { page.sideAsked.push(said); return asked.leaves; } };
}
page.document.defaultView = page;
vm.createContext(page);
const source = fs.readFileSync(new URL("../web/shim.js", import.meta.url), "utf8");
vm.runInContext(source.replace('var MARK = "";', "var MARK = " + JSON.stringify(asked.mark || "") + ";")
  .replace('var WORKER_SOURCE = "";', 'var WORKER_SOURCE = "/* WORKER */";'), page);
const wait = (ms) => new Promise((done) => setTimeout(done, ms));
const run = (code) => vm.runInContext("(async function () {" + code + "})()", page);

const container = page.navigator.serviceWorker;
const out = {};
if (asked.flow === "router") {
  page.location.pathname = BASE + (asked.path || "");
  Object.defineProperty(page.location, "href", {
    get() { return ORIGIN + this.pathname; }, set(url) { moved.push("goes " + url); },
  });
  page.location.toString = function () { return this.href; };
  out.result = await run(asked.code);
  out.moved = moved;
} else if (asked.flow === "cookies") {
  out.read = page.document.cookie;
  (asked.write || []).forEach((value) => { page.document.cookie = value; });
  out.written = written;
} else if (asked.flow === "storage") {
  await wait(50);
  out.removed = removed.slice();
  out.reloads = reloads;
  out.stored = stored["side_door_mark/side_door/one/"] || null;
  out.cachesLeft = Object.keys(kept.caches).sort();
  out.refused = await container.register("/sw.js").then(() => null, (error) => error.name + ": " + error.message);
  out.caches = await run("var c = await caches.open('v1'); await c.addAll(['/', '/app.css']);"
    + "for (const name of await caches.keys()) { if (name !== 'v1') await caches.delete(name); }"
    + "return [await caches.keys(), await c.keys(), await caches.has('home-assistant'), await caches.match('/app.css')]");
  out.databases = await run("indexedDB.deleteDatabase('ha-db'); indexedDB.deleteDatabase('db'); var d = indexedDB.open('mine', 3);"
    + "return [d.name, await indexedDB.databases()]");
  await run("new Worker('/w.js'); new Worker('rel.js', {type: 'module'}); new SharedWorker('/s.js');"
    + "new Worker('w.js?v=1#h'); new Worker(new URL('/w.js?side_door_as=worker', location.origin));"
    + "var mine = URL.createObjectURL(new Blob(['APP TEXT'])); new Worker(mine); new Worker(mine, {type: 'module'});"
    + "URL.revokeObjectURL(mine); new Worker(mine); new Worker('blob:https://ha.test/elsewhere'); new Worker('data:text/javascript,x');");
  out.started = started;
  out.blobs = blobs;
  out.revoked = revoked;
  out.keptCaches = Object.keys(kept.caches).sort();
  out.keptDatabases = kept.databases;
  // The storage of the app does not show the mark Side Door keeps
  out.appStorage = await run("localStorage.setItem('a', '1'); return [localStorage.length, localStorage.getItem('side_door_mark/side_door/one/')]");
} else {
  out.noWorkerYet = (await container.getRegistration()) === undefined;
  out.listedBefore = (await container.getRegistrations()).map((each) => each.scope);
  out.controller = container.controller;
  let ready = null;
  container.ready.then((found) => { ready = found.scope; });
  await wait(80);
  out.readyBefore = ready;
  await container.register("/sw.js", { scope: "/", updateViaCache: "none" });
  await container.register("worker.js");
  await container.register(ORIGIN + "/static/sw.js", { scope: "/static/" });
  await container.register(BASE + "done.js", { scope: BASE });
  await wait(700);
  out.readyAfter = ready;
  out.seen = seen;
  out.own = (await container.getRegistration("/")).scope;
  out.listedAfter = (await container.getRegistrations()).map((each) => each.scope);
}
process.stdout.write(JSON.stringify(out));
process.exit(0);
