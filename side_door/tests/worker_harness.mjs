// © 2026 Pintjes. All rights reserved. See LICENSE.
// web/worker.js run with node in a pretend service worker, for test_build.py.
// Prints what reaches the browser and what the worker gets back.
// stdin: {"online": true or false}
import fs from "node:fs";
import vm from "node:vm";
import { storageOf } from "./fake_browser.mjs";

let input = "";
for await (const piece of process.stdin) input += piece;
const asked = JSON.parse(input || "{}");

const ORIGIN = "https://ha.test";
const BASE = "/api/hassio_ingress/TOKEN/app/one/";
const kept = { caches: { "home-assistant": { "/x": "ha" }, "side_door/two/v1": {} }, databases: { "ha-db": 1, "side_door/two/db": 1 } };
const fetched = [];
const imported = [];
const shown = [];

class Request {
  constructor(input, init) {
    this.address = new URL(String(input.address || input), ORIGIN + BASE + "sw.js").href;
    this.mode = (init && init.mode) || "cors";
    this.method = (init && init.method) || "GET";
    this.destination = (init && init.destination) || "";
  }
  get url() { return this.address; }
  clone() { return new Request(this.address, this); }
}
class Headers {
  constructor(from) { this.type = (from && (from["Content-Type"] || from.type)) || "text/plain"; }
  get(name) { return name.toLowerCase() === "content-type" ? this.type : null; }
  delete() {}
}
// What the worker starts, and the texts it gives an address
const started = [];
const blobs = [];
class WorkerURL extends URL {
  static createObjectURL(blob) { blobs.push(blob.text); return "blob:https://ha.test/" + blobs.length; }
  static revokeObjectURL() {}
}
class Blob { constructor(pieces) { this.text = pieces.map((each) => (typeof each === "string" ? each : each.text)).join(""); } }
class Worker { constructor(url) { started.push(String(url)); } }
const listeners = [];
class Response {
  constructor(body, init) {
    this.body = String(body);
    this.status = (init && init.status) || 200;
    this.ok = this.status < 400;
    this.type = "default";
    this.headers = new Headers(init && init.headers);
  }
  get url() { return ORIGIN + BASE + "page"; }
  clone() { return this; }
  text() { return Promise.resolve(this.body); }
  static redirect(url, status) { return { redirectedTo: String(url), status }; }
}
class FetchEvent {
  constructor(request) { this.request = request; }
  respondWith(answer) { this.answer = Promise.resolve(answer); }
}
class Client {
  constructor(address) { this.address = address; }
  get url() { return this.address; }
}
class WindowClient extends Client {
  navigate(url) { shown.push("navigate " + url); return Promise.resolve(this); }
}
class Clients {
  matchAll() { return Promise.resolve([new WindowClient(ORIGIN + "/lovelace"), new WindowClient(ORIGIN + BASE + "page")]); }
  openWindow(url) { shown.push("openWindow " + url); return Promise.resolve(null); }
}
class ServiceWorkerRegistration {
  get scope() { return ORIGIN + BASE; }
  showNotification(title, options) { shown.push(["notification", title, options]); return Promise.resolve(); }
}

const worker = {
  URL: WorkerURL, Headers, Blob, Worker, Proxy, Reflect, Promise, Object, Array, JSON, String, Error,
  addEventListener(name, listener) { listeners.push([name, listener]); },
  Request, Response, FetchEvent, Client, WindowClient, Clients, ServiceWorkerRegistration,
  ...storageOf(kept),
  location: new URL(ORIGIN + BASE + "sw.js"),
  fetch(input) {
    const address = String(input.address || input);
    fetched.push(address);
    if (!asked.online) return Promise.reject(new Error("offline"));
    return Promise.resolve(new Response("NETWORK " + address, { headers: { "Content-Type": "text/html" } }));
  },
  importScripts(...list) { imported.push(...list); },
  __sd_worker: { base: BASE, part: "side_door/one/", own: "http://app.test/", shim: "/api/hassio_ingress/TOKEN/side_door_shim.js" },
};
worker.self = worker;
worker.caches = new worker.CacheStorage();
worker.indexedDB = new worker.IDBFactory();
worker.registration = new ServiceWorkerRegistration();
worker.clients = new Clients();
vm.createContext(worker);
const source = fs.readFileSync(new URL("../web/worker.js", import.meta.url), "utf8");
vm.runInContext(source, worker);
// Put twice in front of a script (a module and what it imports): done once
vm.runInContext(source, worker);

const out = {};
const run = (code) => vm.runInContext("(async function () {" + code + "})()", worker);
out.location = await run("return [location.href, globalThis.__sd_here(location).pathname, registration.scope]");
await run("var quiet = function () {}; await fetch('/api/x').catch(quiet); await fetch('rel').catch(quiet);"
  + "await fetch(location.origin + '/computed').catch(quiet); await fetch('https://other.example/y').catch(quiet);"
  + "importScripts('/lib.js', 'rel.js'); new Request('/r');");
out.requestUrl = await run("return new Request('/r').url");
out.instance = await run("return new Request('/r') instanceof Request");
out.redirect = await run("return Response.redirect('/login').redirectedTo");
out.caches = await run("var c = await caches.open('v1'); await c.addAll(['/', '/app.css']); await c.put('/k', 'K');"
  + "for (const name of await caches.keys()) { if (name !== 'v1') await caches.delete(name); }"
  + "return [await caches.keys(), await c.keys(), await caches.match('/k'), await caches.match('/k', {cacheName: 'v1'}), await caches.has('home-assistant')]");
out.databases = await run("indexedDB.deleteDatabase('ha-db'); var d = indexedDB.open('mine', 3); return [d.name, await indexedDB.databases()]");
out.clients = await run("return (await clients.matchAll()).map(function (c) { return c.url })");
await run("await clients.openWindow('/open'); await (await clients.matchAll())[0].navigate('/go');"
  + "await registration.showNotification('T', {icon: '/i.png', badge: 'b.png', actions: [{action: 'a', icon: '/a.png'}, {action: 'b'}]});");
// The answers
const answer = async (address, mode, make, destination) => {
  const event = new worker.FetchEvent(new Request(address, { mode, destination }));
  const before = fetched.length;
  vm.runInContext("(" + make + ")", worker)(event);
  const response = await event.answer;
  return [response.body, fetched.slice(before)];
};
const html = "new Response('<html><head></head><body>BUILT</body></html>', {headers: {'Content-Type': 'text/html'}})";
out.fails = await answer(ORIGIN + BASE + "data", "cors", "function (e) { e.respondWith(Promise.reject(new Error('boom'))) }").catch((error) => "ERROR " + error.message);
out.nothing = await answer(ORIGIN + BASE + "data", "cors", "function (e) { e.respondWith(undefined) }").catch((error) => "ERROR " + error.message);
out.kept = await answer(ORIGIN + BASE + "data", "cors", "function (e) { e.respondWith(new Response('FROM WORKER')) }");
out.builtPage = await answer(ORIGIN + BASE + "page", "navigate", "function (e) { e.respondWith(" + html + ") }").catch((error) => "ERROR " + error.message);
out.relayedPage = await answer(ORIGIN + BASE + "page", "navigate", "function (e) { e.respondWith(new Response('<head><script src=\"/x/side_door_shim.js\"></script></head>OK', {headers: {'Content-Type': 'text/html'}})) }");
out.builtNotAPage = await answer(ORIGIN + BASE + "frag", "cors", "function (e) { e.respondWith(" + html + ") }");
out.ownScript = await answer(ORIGIN + "/api/hassio_ingress/TOKEN/side_door_shim.js", "no-cors", "function (e) { e.respondWith(new Response('OLD COPY')) }").catch((error) => "ERROR " + error.message);
// The script of a worker given by the worker of the app
const script = (text) => "function (e) { e.respondWith(new Response('" + text + "', {headers: {'Content-Type': 'text/javascript'}})) }";
out.keptScript = (await answer(ORIGIN + BASE + "w.js?side_door_as=worker", "same-origin", script("APP"), "worker"))[0];
out.keptModule = (await answer(ORIGIN + BASE + "m/main.js?v=1&side_door_as=module", "same-origin", script("APP"), "worker"))[0];
out.relayedScript = (await answer(ORIGIN + BASE + "w.js?side_door_as=worker", "same-origin", script("self.__sd_worker={};APP"), "worker"))[0];
out.otherScript = (await answer(ORIGIN + BASE + "lib.js", "no-cors", script("APP"), "script"))[0];
// The first import of a module worker: answered before the listeners of the app
const boot = listeners.filter((each) => each[0] === "fetch")[0][1];
const asked_ = (address) => {
  const event = new worker.FetchEvent(new Request(address, {}));
  let stopped = false;
  event.stopImmediatePropagation = () => { stopped = true; };
  boot(event);
  return event.answer ? event.answer.then((response) => [stopped, response.body]) : Promise.resolve([stopped, null]);
};
out.boot = await asked_(ORIGIN + BASE + "m/main.js?side_door_as=boot");
out.notBoot = await asked_(ORIGIN + BASE + "m/main.js");
// A file kept by its address alone, asked as the script of a worker
out.foundAgain = await run("var c = await caches.open('v1'); await c.put('/w.js', 'KEPT W');"
  + "var asked = new Request('/w.js?side_door_as=worker'); return [await c.match(asked), await caches.match(asked), asked.url]");
// A worker made inside this one
await run("new Worker('/inner.js'); new Worker('m.js', {type: 'module'}); var mine = URL.createObjectURL(new Blob(['INNER TEXT'])); new Worker(mine); new Worker('data:text/javascript,x');");
out.started = started;
out.inner = blobs[blobs.length - 1];
out.fetched = fetched.slice(0, 4);
out.imported = imported;
out.shown = shown;
out.keptCaches = Object.keys(kept.caches).sort();
out.keptFiles = Object.keys(kept.caches["side_door/one/v1"] || {}).sort();
out.keptDatabases = kept.databases;
process.stdout.write(JSON.stringify(out));
process.exit(0);
