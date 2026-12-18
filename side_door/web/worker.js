// © 2026 Pintjes. All rights reserved. See LICENSE.
// Side Door, option "inject_script": the part that runs inside the workers of
// an app (service workers, and the plain workers a page starts).
//
// A worker believes, like its page, that the app lives at "/". Side Door puts
// this script in front of the script of a worker (see njs/side_door.js), after
// a line that sets self.__sd_worker:
//   base  path of the app under the ingress path
//   part  prefix of what the app keeps in the browser ("side_door/<app>/")
//   own   full address of the app itself
//   shim  address of the script of the pages (web/shim.js)
// It moves the addresses the worker uses under the path of the app, shows the
// worker addresses without that path, and gives the app its own part of the
// kept files (Cache Storage) and of the databases (IndexedDB), the same part
// as in its pages.
// Named: its own text goes in front of the workers made inside a worker.
(function sideDoorWorker() {
  "use strict";
  var SD = self.__sd_worker;
  if (!SD || !SD.base || self.__sd_worker_done) return;
  self.__sd_worker_done = true;
  var BASE = SD.base;
  var PART = SD.part;
  var real = self.location;
  var origin = real.origin;
  var NativeURL = self.URL;
  var RealRequest = self.Request;
  var realFetch = self.fetch;
  var requestUrl = RealRequest && Object.getOwnPropertyDescriptor(RealRequest.prototype, "url");
  var clientUrl = self.Client && Object.getOwnPropertyDescriptor(self.Client.prototype, "url");

  function under(path) {
    return path === BASE.slice(0, -1) || path.indexOf(BASE) === 0;
  }
  // The mark on the address of a plain worker, as in the pages (web/shim.js)
  var MARKED = /[?&]side_door_as=(worker|module)(?=#|$)/;
  // The module a marked module worker imports first (see njs/side_door.js)
  var BOOT = /[?&]side_door_as=boot(?=#|$)/;
  // The address as the worker sees it
  function show(address) {
    var start = origin + BASE;
    address = String(address).replace(MARKED, "");
    return address.indexOf(start) === 0 ? origin + "/" + address.slice(start.length) : address;
  }
  // A worker started from a "blob:" address has no path: it sees the root
  var shownHref = real.protocol === "blob:" || real.protocol === "data:" ? origin + "/" : show(real.href);
  // The address as the browser must request it
  function fix(value) {
    if (typeof value !== "string" && !(value instanceof NativeURL)) return value;
    var url;
    try {
      url = new NativeURL(String(value), shownHref);
    } catch (error) {
      return value;
    }
    if (url.origin !== origin || !/^https?:$/.test(url.protocol)) return value;
    if (!under(url.pathname)) url.pathname = BASE + url.pathname.slice(1);
    return url.href;
  }
  function wrap(target, name, make) {
    var original = target && target[name];
    if (typeof original === "function") target[name] = make(original);
  }
  function fixFirst(original) {
    return function (first) {
      var args = Array.prototype.slice.call(arguments);
      if (args.length) args[0] = fix(first);
      return original.apply(this, args);
    };
  }
  function shownGetter(type, name) {
    var proto = self[type] && self[type].prototype;
    var found = proto && Object.getOwnPropertyDescriptor(proto, name);
    if (!found || !found.get) return;
    Object.defineProperty(proto, name, {
      get: function () { return show(found.get.call(this)); },
      configurable: true,
      enumerable: found.enumerable
    });
  }

  // Where the worker believes it is ("location" itself is replaced below: what
  // njs/side_door.js asks about it is given back as it is)
  self.__sd_here = function (value) { return value; };
  if (real.protocol !== "blob:" && real.protocol !== "data:") {
    try {
      var parts = new NativeURL(shownHref);
      var fake = { toString: function () { return parts.href; } };
      ["href", "origin", "protocol", "host", "hostname", "port", "pathname", "search", "hash"].forEach(function (key) {
        fake[key] = parts[key];
      });
      Object.defineProperty(self, "location", { value: fake, configurable: true });
    } catch (error) { /* kept as it is */ }
  }
  shownGetter("Request", "url");
  shownGetter("Response", "url");
  shownGetter("Client", "url");
  shownGetter("ServiceWorkerRegistration", "scope");

  // What leaves the worker
  if (realFetch) {
    self.fetch = function (input, init) { return realFetch.call(self, fix(input), init); };
  }
  if (RealRequest && self.Proxy) {
    self.Request = new Proxy(RealRequest, {
      construct: function (target, args, made) {
        if (args.length) args[0] = fix(args[0]);
        return Reflect.construct(target, args, made);
      }
    });
  }
  wrap(self.Response, "redirect", function (original) {
    return function (url, status) {
      return original.call(self.Response, fix(url), status === undefined ? 302 : status);
    };
  });
  wrap(self, "importScripts", function (original) {
    return function () { return original.apply(self, Array.prototype.map.call(arguments, fix)); };
  });
  if (self.XMLHttpRequest) {
    wrap(self.XMLHttpRequest.prototype, "open", function (original) {
      return function (method, url) {
        var args = Array.prototype.slice.call(arguments);
        args[1] = fix(url);
        return original.apply(this, args);
      };
    });
  }
  function wrapAddress(name, change) {
    var Original = self[name];
    if (!Original || !self.Proxy) return;
    self[name] = new Proxy(Original, {
      construct: function (target, args, made) {
        if (args.length) args[0] = change(args[0], args[1]);
        return Reflect.construct(target, args, made);
      }
    });
  }
  ["WebSocket", "EventSource"].forEach(function (name) { wrapAddress(name, function (value) { return fix(value); }); });

  // The channels of the app: its own part, as in its pages
  var channelName = self.BroadcastChannel && Object.getOwnPropertyDescriptor(self.BroadcastChannel.prototype, "name");
  if (channelName && channelName.get) {
    Object.defineProperty(self.BroadcastChannel.prototype, "name", {
      get: function () {
        var name = channelName.get.call(this);
        return name.indexOf(PART) === 0 ? name.slice(PART.length) : name;
      },
      configurable: true,
      enumerable: channelName.enumerable
    });
  }
  wrapAddress("BroadcastChannel", function (name) { return PART + name; });

  // A worker made inside this one: the same as in the pages (web/shim.js)
  function marked(address, kind) {
    var url;
    try {
      url = new NativeURL(address, shownHref);
    } catch (error) {
      return address;
    }
    if (url.origin !== origin || !under(url.pathname)) return address;
    var end = url.href.indexOf("#");
    var head = end < 0 ? url.href : url.href.slice(0, end);
    if (MARKED.test(head)) return url.href;
    return head + (head.indexOf("?") < 0 ? "?" : "&") + "side_door_as=" + kind + url.href.slice(head.length);
  }
  var texts = Object.create(null);
  var wrapped = Object.create(null);
  var createAddress = NativeURL.createObjectURL;
  var revokeAddress = NativeURL.revokeObjectURL;
  if (createAddress && revokeAddress && self.Blob) {
    NativeURL.createObjectURL = function (what) {
      var address = createAddress.apply(this, arguments);
      if (what instanceof self.Blob) texts[address] = what;
      return address;
    };
    NativeURL.revokeObjectURL = function (address) {
      var key = String(address);
      delete texts[key];
      if (wrapped[key]) {
        revokeAddress.call(NativeURL, wrapped[key]);
        delete wrapped[key];
      }
      return revokeAddress.apply(this, arguments);
    };
  }
  // What Side Door puts in front of a script it cannot get through itself
  function inFront() {
    return "self.__sd_worker=" + JSON.stringify(SD) + ";\n(" + String(sideDoorWorker) + ")();\n";
  }
  wrapAddress("Worker", function (value, options) {
    if (typeof value !== "string" && !(value instanceof NativeURL)) return value;
    var text = String(value);
    if (/^data:/i.test(text)) return value;
    if (!/^blob:/i.test(text)) return marked(fix(text), options && options.type === "module" ? "module" : "worker");
    if (!texts[text]) return value;
    if (!wrapped[text]) {
      wrapped[text] = createAddress.call(NativeURL, new self.Blob([inFront(), texts[text]], { type: "text/javascript" }));
    }
    return wrapped[text];
  });

  // The files the app keeps: its own part, as in its pages
  if (self.Cache && self.CacheStorage) {
    ["match", "matchAll", "add", "put", "delete", "keys"].forEach(function (name) {
      wrap(self.Cache.prototype, name, fixFirst);
    });
    // A file kept by its address alone is still found when the browser asks
    // for it as the script of a worker, with the mark
    var unmarked = function (what) {
      if (!requestUrl || !RealRequest || !(what instanceof RealRequest)) return null;
      var address = requestUrl.get.call(what);
      return MARKED.test(address) ? address.replace(MARKED, "") : null;
    };
    var alsoUnmarked = function (original) {
      return function (what) {
        var owner = this;
        var args = Array.prototype.slice.call(arguments);
        var other = unmarked(what);
        var found = original.apply(owner, args);
        if (!other) return found;
        return found.then(function (response) {
          if (response) return response;
          args[0] = other;
          return original.apply(owner, args);
        });
      };
    };
    wrap(self.Cache.prototype, "match", alsoUnmarked);
    wrap(self.Cache.prototype, "addAll", function (original) {
      return function (list) { return original.call(this, Array.from(list, fix)); };
    });
    var storage = self.CacheStorage.prototype;
    ["open", "has", "delete"].forEach(function (name) {
      wrap(storage, name, function (original) {
        return function (cache) { return original.call(this, PART + cache); };
      });
    });
    var realKeys = storage.keys;
    var realMatch = storage.match;
    var own = function (caches) {
      return realKeys.call(caches).then(function (names) {
        return names.filter(function (name) { return name.indexOf(PART) === 0; });
      });
    };
    storage.keys = function () {
      return own(this).then(function (names) {
        return names.map(function (name) { return name.slice(PART.length); });
      });
    };
    storage.match = function (what, options) {
      var caches = this;
      what = fix(what);
      if (options && options.cacheName) {
        return realMatch.call(caches, what, Object.assign({}, options, { cacheName: PART + options.cacheName }));
      }
      return own(caches).then(function (names) {
        return names.reduce(function (before, name) {
          return before.then(function (found) {
            return found || realMatch.call(caches, what, Object.assign({}, options, { cacheName: name }));
          });
        }, Promise.resolve(undefined));
      });
    };
    wrap(storage, "match", alsoUnmarked);
  }

  // The databases of the app: its own part too
  if (self.IDBFactory) {
    var factory = self.IDBFactory.prototype;
    var realOpen = factory.open;
    var realDelete = factory.deleteDatabase;
    var realList = factory.databases;
    factory.open = function (name, version) {
      return version === undefined ? realOpen.call(this, PART + name) : realOpen.call(this, PART + name, version);
    };
    factory.deleteDatabase = function (name) { return realDelete.call(this, PART + name); };
    if (realList) {
      factory.databases = function () {
        return realList.call(this).then(function (list) {
          return list.filter(function (each) { return String(each.name).indexOf(PART) === 0; })
            .map(function (each) { return { name: each.name.slice(PART.length), version: each.version }; });
        });
      };
    }
    var named = self.IDBDatabase && Object.getOwnPropertyDescriptor(self.IDBDatabase.prototype, "name");
    if (named && named.get) {
      Object.defineProperty(self.IDBDatabase.prototype, "name", {
        get: function () {
          var name = named.get.call(this);
          return name.indexOf(PART) === 0 ? name.slice(PART.length) : name;
        },
        configurable: true,
        enumerable: named.enumerable
      });
    }
  }

  // What follows only exists in a service worker.

  // The windows around: only the ones of the app
  if (self.Clients && clientUrl) {
    wrap(self.Clients.prototype, "matchAll", function (original) {
      return function (options) {
        return original.call(this, options).then(function (list) {
          return list.filter(function (client) {
            return under(new NativeURL(clientUrl.get.call(client)).pathname);
          });
        });
      };
    });
    wrap(self.Clients.prototype, "openWindow", fixFirst);
  }
  if (self.WindowClient) wrap(self.WindowClient.prototype, "navigate", fixFirst);
  // The pictures of a notification
  if (self.ServiceWorkerRegistration) {
    wrap(self.ServiceWorkerRegistration.prototype, "showNotification", function (original) {
      return function (title, options) {
        if (options) {
          options = Object.assign({}, options);
          ["icon", "badge", "image"].forEach(function (key) {
            if (options[key]) options[key] = fix(options[key]);
          });
          if (options.actions) {
            options.actions = Array.prototype.map.call(options.actions, function (action) {
              return action && action.icon ? Object.assign({}, action, { icon: fix(action.icon) }) : action;
            });
          }
        }
        return original.call(this, title, options);
      };
    });
  }

  // The answers of a service worker.
  // - It fails or gives nothing: the request goes to the network.
  // - It gives, for a page, HTML that did not go through Side Door (built in
  //   the worker): the page of the network is preferred; without network, the
  //   script of the pages is at least added to that HTML.
  // - It gives the script of a plain worker without Side Door in front (a copy
  //   it keeps was asked as any other file): Side Door is put in front.
  // - The scripts of Side Door itself are never answered by the worker.
  var FIRST = "self.__sd_worker=";
  var FIRST_MODULE = /^import "[^"\n]*side_door_as=boot";/;
  // The first import of a module worker is answered here, before the listeners
  // of the app: it must be there even when the app keeps its files and the
  // network is not
  if (self.FetchEvent && self.addEventListener && requestUrl) {
    var respond = self.FetchEvent.prototype.respondWith;
    self.addEventListener("fetch", function (event) {
      if (!BOOT.test(requestUrl.get.call(event.request))) return;
      event.stopImmediatePropagation();
      respond.call(event, new Response(inFront(), { headers: { "Content-Type": "text/javascript" } }));
    });
  }
  // The text of a module worker: Side Door is imported before what it imports
  function importFirst(address) {
    var path = address.split(/[?#]/)[0];
    return "import " + JSON.stringify("./" + path.slice(path.lastIndexOf("/") + 1) + "?side_door_as=boot") + ";\n";
  }
  function isWorkerScript(request) {
    return request.destination === "worker" || request.destination === "sharedworker" ||
      MARKED.test(requestUrl.get.call(request));
  }
  function checkedScript(request, response) {
    var type = (response.headers && response.headers.get("content-type")) || "";
    var charset = /;\s*charset=["']?([^"';\s]+)/i.exec(type);
    if (!response.ok || !/(java|ecma)script/i.test(type) || (charset && !/^(utf-?8|us-ascii)$/i.test(charset[1]))) {
      return response;
    }
    return response.clone().text().then(function (text) {
      if (text.lastIndexOf(FIRST, 0) === 0 || FIRST_MODULE.test(text)) return response;
      var headers = new self.Headers(response.headers);
      headers.delete("content-length");
      headers.delete("content-encoding");
      var address = requestUrl.get.call(request);
      var first = /[?&]side_door_as=module(?=#|$)/.test(address) ? importFirst(address) : inFront();
      return new Response(first + text, { status: response.status, statusText: response.statusText, headers: headers });
    });
  }
  var TAG = '<script src="' + String(SD.shim || "").replace(/["<>&]/g, "") + '" data-base="' + BASE.replace(/["<>&]/g, "")
    + '" data-own="' + String(SD.own || "").replace(/["<>&]/g, "") + '"></script>';
  function checked(request, response, again) {
    if (isWorkerScript(request)) return checkedScript(request, response);
    var type = (response.headers && response.headers.get("content-type")) || "";
    if (request.mode !== "navigate" || response.type === "opaque" || response.type === "opaqueredirect" ||
        !/^text\/html/i.test(type)) {
      return response;
    }
    return response.clone().text().then(function (text) {
      if (text.indexOf("side_door_shim.js") !== -1) return response;
      return realFetch.call(self, again).then(function (fresh) {
        if (!fresh.ok) throw new Error("not there");
        return fresh;
      }).catch(function () {
        var found = false;
        var html = text.replace(/<head(\s[^>]*)?>/i, function (head) { found = true; return head + TAG; });
        return new Response(found ? html : TAG + text,
          { status: response.status, statusText: response.statusText, headers: response.headers });
      });
    });
  }
  var realRespond = self.FetchEvent && self.FetchEvent.prototype.respondWith;
  if (realRespond && requestUrl) {
    self.FetchEvent.prototype.respondWith = function (answer) {
      var request = this.request;
      var path = "";
      try { path = new NativeURL(requestUrl.get.call(request)).pathname; } catch (error) { /* left empty */ }
      if (/\/side_door_(shim|worker)\.js$/.test(path)) {
        Promise.resolve(answer).catch(function () {});
        return realRespond.call(this, realFetch.call(self, request));
      }
      if (request.method !== "GET") return realRespond.call(this, answer);
      var again = request.clone();
      return realRespond.call(this, Promise.resolve(answer).then(function (response) {
        return response instanceof Response ? checked(request, response, again) : realFetch.call(self, again);
      }, function () { return realFetch.call(self, again); }));
    };
  }
})();
