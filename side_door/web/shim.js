// © 2026 Pintjes. All rights reserved. See LICENSE.
// Side Door, option "inject_script".
//
// An app that builds its addresses in JavaScript believes it lives at "/".
// Behind the ingress it lives under a longer path (data-base on this script).
// This script, loaded before the app, moves the addresses the app builds
// under that path, and shows the app an address bar without it.
(function () {
  "use strict";
  var me = document.currentScript;
  var base = me && me.getAttribute("data-base");
  if (!base || window.__sd_loc) return;
  // run.py sets MARK in the copy nginx serves: it changes with the version of
  // Side Door and with its configuration (see "Side Door changed" below)
  var MARK = "";
  // Option "service_worker: off" of the app
  var workersOff = me.getAttribute("data-sw") === "off";
  var real = window.location;
  var origin = real.origin;
  var realTop = window.top;
  // When the app is a tab of the Side Door panel: the address of that panel,
  // ready to receive the page the app must open (see the tabs page of run.py)
  var panel = null;
  var tab = /\/app\/([^\/]+)\/$/.exec(base);
  if (tab && realTop !== window) {
    try {
      panel = realTop.location.origin + realTop.location.pathname + "?app=" + tab[1] + "&sd_path=";
    } catch (error) { /* the panel is on another site */ }
  }

  // The tabs page around the app, also for a frame inside the app
  var shell = null;
  try {
    shell = window.parent.__sd_shell || window.parent;
    Object.defineProperty(window, "__sd_shell", { value: shell });
  } catch (error) { /* the panel is on another site */ }

  // The panel around the app is on the same site. An app that looks at its
  // parent must not take it for its own shell: it sees itself as the top page.
  try {
    Object.defineProperty(window, "parent", { value: window, configurable: true, writable: true });
  } catch (error) { /* kept as it is */ }
  try {
    Object.defineProperty(window, "frameElement", { value: null, configurable: true });
  } catch (error) { /* kept as it is */ }

  function under(path) {
    return path === base.slice(0, -1) || path.indexOf(base) === 0;
  }
  // The path as the app sees it
  function shown(path) {
    return under(path) ? "/" + path.slice(base.length) : path;
  }
  function shownHref() {
    return origin + shown(real.pathname) + real.search + real.hash;
  }
  // The address as the browser must request it
  function fix(value) {
    if (value === undefined || value === null || value === "") return value;
    var url;
    try {
      url = new URL(String(value), shownHref());
    } catch (error) {
      return value;
    }
    if (url.host !== real.host) return value; // another site, mailto:, data:, blob:
    if (!under(url.pathname)) url.pathname = base + url.pathname.slice(1);
    return url.href;
  }

  function elsewhere(value) {
    try {
      return new URL(String(value), shownHref()).host !== real.host;
    } catch (error) {
      return false;
    }
  }
  function schemeOf(value) {
    try {
      return new URL(String(value), shownHref()).protocol;
    } catch (error) {
      return "http:";
    }
  }
  // An app that sends the browser to another site (a login service) tells it
  // where to come back. That address is the one the app sees; it becomes,
  // plain or encoded, the address of the panel followed by the page to open.
  // Coming back straight to the app would be refused: Home Assistant only
  // lets its own pages reach an app, not a page arriving from another site.
  function withReturnAddress(text) {
    var back = panel || origin + base;
    [[origin + "/", back], [encodeURIComponent(origin + "/"), encodeURIComponent(back)]]
      .forEach(function (pair) {
        text = text.split(pair[1]).join(pair[0]).split(pair[0]).join(pair[1]);
      });
    return text;
  }
  // Going to a page. Another site is opened in the whole window, not in the
  // panel: login pages refuse to be shown inside another page. What is not a
  // page of a site (blob:, data:, mailto:) is opened by the app itself.
  function go(how, value) {
    if (!/^https?:$/.test(schemeOf(value))) {
      real[how](String(value));
      return;
    }
    if (!elsewhere(value)) {
      real[how](fix(value));
      return;
    }
    var address = withReturnAddress(String(value));
    if (realTop !== window) {
      try {
        // Where the window has no Back button, the tabs page asks first
        var active = window.navigator.userActivation;
        if (tab && shell && shell.sideDoorLeaves && shell.sideDoorLeaves(tab[1], address, !!(active && active.isActive))) return;
      } catch (error) { /* no tabs page: the site is opened */ }
      try {
        realTop.location[how](address);
        return;
      } catch (error) { /* the panel is on another site: stay in the frame */ }
    }
    real[how](address);
  }

  // The address bar. The add-on replaces "window.location" and
  // "document.location" in the scripts of the app by this object.
  var fake = {
    get href() { return shownHref(); },
    set href(value) { go("assign", value); },
    get pathname() { return shown(real.pathname); },
    set pathname(value) { real.pathname = base + String(value).replace(/^\//, ""); },
    get search() { return real.search; },
    set search(value) { real.search = value; },
    get hash() { return real.hash; },
    set hash(value) { real.hash = value; },
    get protocol() { return real.protocol; },
    get host() { return real.host; },
    get hostname() { return real.hostname; },
    get port() { return real.port; },
    get origin() { return origin; },
    get ancestorOrigins() { return real.ancestorOrigins; },
    assign: function (value) { go("assign", value); },
    replace: function (value) { go("replace", value); },
    reload: function () { real.reload(); },
    toString: function () { return shownHref(); }
  };
  [window, document].forEach(function (target) {
    Object.defineProperty(target, "__sd_loc", {
      get: function () { return fake; },
      set: function (value) { go("assign", value); },
      configurable: true
    });
  });

  // The address bar read another way (see routerAddresses in njs/side_door.js):
  // what the app calls "location" is replaced when it is the one of the browser,
  // and given back as it is when it is something of its own
  var ownPath = false;
  Object.defineProperty(window, "__sd_here", {
    value: function (value) { return value === real && !ownPath ? fake : value; }
  });
  // A page that works out by itself the path it is served under: from there on
  // its scripts see the real address, which is the one they expect
  Object.defineProperty(window, "__sd_own", {
    value: function (value) { ownPath = true; return value; }
  });
  // The address of the page, as the address bar: an app that finds them
  // different loads its page again, without end
  ["URL", "documentURI"].forEach(function (name) {
    Object.defineProperty(document, name, {
      get: function () { return ownPath ? real.href : shownHref(); },
      configurable: true
    });
  });
  // The window, with the address bar of the app. Its functions only work when
  // called on the window itself; what is made with "new" is left as it is.
  if (window.Proxy) {
    var view = new Proxy({}, {
      get: function (target, name) {
        if (name === "location") return ownPath ? real : fake;
        var value = window[name];
        return typeof value === "function" && !value.prototype ? value.bind(window) : value;
      },
      set: function (target, name, value) {
        if (name === "location") go("assign", value);
        else window[name] = value;
        return true;
      },
      has: function (target, name) { return name in window; }
    });
    Object.defineProperty(document, "__sd_view", { value: view });
  } else {
    Object.defineProperty(document, "__sd_view", { value: window });
  }

  // Navigation inside the app
  ["pushState", "replaceState"].forEach(function (name) {
    var original = history[name];
    history[name] = function (state, title, url) {
      return original.call(this, state, title, url === undefined || url === null ? url : fix(url));
    };
  });

  // What nothing above can catch ("location = '/x'" among others): the browser
  // says where the page is about to go. The data of a form would be lost: left.
  if (window.navigation && window.navigation.addEventListener) {
    window.navigation.addEventListener("navigate", function (event) {
      var to = event.destination && event.destination.url;
      if (!to || !event.cancelable || event.hashChange || event.formData || event.downloadRequest !== null) return;
      if (event.navigationType !== "push" && event.navigationType !== "replace") return;
      if (elsewhere(to) || !/^https?:$/.test(schemeOf(to)) || under(new URL(to).pathname)) return;
      event.preventDefault();
      real[event.navigationType === "replace" ? "replace" : "assign"](fix(to));
    });
  }

  // What the app sends back. The add-on moved the addresses of the app in
  // what it received; when the app sends that text back (a page it edits, its
  // settings), the addresses are put back as the app wrote them, so that its
  // data never keeps the address of Home Assistant. Plain, as JSON writes it
  // ("\/") and as a form encodes it.
  var own = (me && me.getAttribute("data-own")) || origin + "/";
  var BACK_PAIRS = [[origin + base, own], [base, "/"]];
  var WRITINGS = [
    function (text) { return text; },
    function (text) { return text.replace(/\//g, "\\/"); },
    encodeURIComponent
  ];
  function unfix(text) {
    if (typeof text !== "string" || text.length < base.length - 2) return text;
    BACK_PAIRS.forEach(function (pair) {
      WRITINGS.forEach(function (writing) {
        var from = writing(pair[0]);
        if (text.indexOf(from) !== -1) text = text.split(from).join(writing(pair[1]));
      });
    });
    return text;
  }
  function unfixBody(body) {
    if (typeof body === "string") return unfix(body);
    if (window.URLSearchParams && body instanceof URLSearchParams) {
      var params = new URLSearchParams();
      body.forEach(function (value, key) { params.append(key, unfix(value)); });
      return params;
    }
    if (window.FormData && body instanceof FormData) {
      var form = new FormData();
      body.forEach(function (value, key) { form.append(key, typeof value === "string" ? unfix(value) : value); });
      return form;
    }
    return body;
  }

  // Requests
  if (window.fetch) {
    var originalFetch = window.fetch;
    window.fetch = function (input, init) {
      if (typeof input === "string" || input instanceof URL) {
        input = fix(input);
      } else if (input && input.url) {
        var fixed = fix(input.url);
        if (fixed !== input.url) input = new Request(fixed, input);
      }
      if (init && init.body !== undefined && init.body !== null) {
        var body = unfixBody(init.body);
        if (body !== init.body) init = Object.assign({}, init, { body: body });
      }
      return originalFetch.call(this, input, init);
    };
  }
  // A request prepared before it is sent. Its address is corrected when it is
  // made: made again later with its data, a browser refuses to send it over
  // HTTP/1.1
  if (window.Request && window.Proxy && window.Reflect) {
    window.Request = new Proxy(window.Request, {
      construct: function (target, args, made) {
        if (typeof args[0] === "string" || args[0] instanceof URL) args[0] = fix(args[0]);
        if (args[1] && args[1].body !== undefined && args[1].body !== null) {
          var body = unfixBody(args[1].body);
          if (body !== args[1].body) args[1] = Object.assign({}, args[1], { body: body });
        }
        return Reflect.construct(target, args, made);
      }
    });
  }
  // Calls that take an address first: a farewell message, the script of an
  // audio or paint worklet
  [[window.Navigator, "sendBeacon"], [window.Worklet, "addModule"]].forEach(function (pair) {
    var proto = pair[0] && pair[0].prototype;
    var original = proto && proto[pair[1]];
    if (!original) return;
    proto[pair[1]] = function (url) {
      var args = Array.prototype.slice.call(arguments);
      args[0] = fix(url);
      return original.apply(this, args);
    };
  });
  var originalOpen = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function (method, url) {
    var args = Array.prototype.slice.call(arguments);
    args[1] = fix(url);
    return originalOpen.apply(this, args);
  };
  var originalSend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.send = function (body) {
    return arguments.length ? originalSend.call(this, unfixBody(body)) : originalSend.call(this);
  };
  ["WebSocket", "EventSource"].forEach(function (name) {
    var Original = window[name];
    if (!Original) return;
    var Wrapped = function (url, more) {
      return arguments.length > 1 ? new Original(fix(url), more) : new Original(fix(url));
    };
    Wrapped.prototype = Original.prototype;
    ["CONNECTING", "OPEN", "CLOSING", "CLOSED"].forEach(function (key) {
      if (key in Original) Wrapped[key] = Original[key];
    });
    window[name] = Wrapped;
  });

  // A new window or tab the app opens on one of its own pages
  if (window.open) {
    var originalWindowOpen = window.open;
    window.open = function (url) {
      var args = Array.prototype.slice.call(arguments);
      if (url !== undefined && url !== null && url !== "" && !elsewhere(url)) args[0] = fix(url);
      return originalWindowOpen.apply(this, args);
    };
  }

  // Service workers (only there over HTTPS or on this computer). The script
  // and the scope an app asks for are moved under its path. The browser gives
  // every registration of the origin, the one of Home Assistant included: the
  // app only sees its own, so that an app that removes "all" its workers does
  // not remove the one of Home Assistant. What runs inside a worker is
  // adapted by web/worker.js, which Side Door puts in front of its script.
  var workers = window.ServiceWorkerContainer && window.ServiceWorkerContainer.prototype;
  var mine = function (address) { return String(address).indexOf(origin + base) === 0; };
  var originalGetRegistrations = null;
  if (workers && workers.register) {
    var originalRegister = workers.register;
    workers.register = function (script, options) {
      if (workersOff) {
        var refused = "Service workers are turned off for this app (Side Door, service_worker: off)";
        return Promise.reject(window.DOMException ? new DOMException(refused, "SecurityError") : new Error(refused));
      }
      if (typeof script === "string" || script instanceof URL) script = fix(script);
      if (options && options.scope !== undefined) {
        options = Object.assign({}, options, { scope: fix(options.scope) });
      }
      return originalRegister.call(this, script, options);
    };
    var originalGetRegistration = workers.getRegistration;
    if (originalGetRegistration) {
      workers.getRegistration = function (url) {
        var found = url === undefined ? originalGetRegistration.call(this)
          : originalGetRegistration.call(this, fix(url));
        return found.then(function (registration) {
          return registration && mine(registration.scope) ? registration : undefined;
        });
      };
    }
    originalGetRegistrations = workers.getRegistrations;
    if (originalGetRegistrations) {
      workers.getRegistrations = function () {
        return originalGetRegistrations.call(this).then(function (list) {
          return list.filter(function (registration) { return mine(registration.scope); });
        });
      };
    }
    var controller = Object.getOwnPropertyDescriptor(workers, "controller");
    if (controller && controller.get) {
      Object.defineProperty(workers, "controller", {
        get: function () {
          var worker = controller.get.call(this);
          return worker && mine(worker.scriptURL) ? worker : null;
        },
        configurable: true,
        enumerable: controller.enumerable
      });
    }
    // "ready" would give at once the worker of Home Assistant, which covers
    // the whole origin: it waits for one of the app instead
    var ready = Object.getOwnPropertyDescriptor(workers, "ready");
    if (ready && ready.get && originalGetRegistration) {
      var awaited = null;
      Object.defineProperty(workers, "ready", {
        get: function () {
          var container = this;
          awaited = awaited || new Promise(function (resolve, reject) {
            var pause = 50;
            (function look() {
              originalGetRegistration.call(container).then(function (registration) {
                if (registration && mine(registration.scope) && registration.active) {
                  resolve(registration);
                  return;
                }
                pause = Math.min(pause * 2, 5000);
                setTimeout(look, pause);
              }, reject);
            })();
          });
          return awaited;
        },
        configurable: true,
        enumerable: ready.enumerable
      });
    }
  }

  // The workers of the app this browser knows
  function ownWorkers() {
    if (!originalGetRegistrations || !navigator.serviceWorker) return Promise.resolve([]);
    return originalGetRegistrations.call(navigator.serviceWorker).then(function (list) {
      return list.filter(function (registration) { return mine(registration.scope); });
    });
  }
  function removeWorkers() {
    return ownWorkers().then(function (list) {
      return Promise.all(list.map(function (registration) { return registration.unregister(); }));
    });
  }
  // Turned off: a worker installed before is removed
  if (workersOff) removeWorkers().catch(function () {});

  // Plain workers (Worker, SharedWorker). Their script is asked under the path
  // of the app, where Side Door puts web/worker.js in front of it. What the
  // browser says with a request is not enough to know it is the script of a
  // worker: over plain HTTP it says nothing, and a service worker that asks for
  // the script again (the one of Home Assistant does) makes it say something
  // else. The address of the worker is therefore marked.
  var MARKED = /[?&]side_door_as=(worker|module)(?=#|$)/;
  function marked(address, kind) {
    var url;
    try {
      url = new URL(address, shownHref());
    } catch (error) {
      return address;
    }
    if (url.host !== real.host || !under(url.pathname)) return address;
    // Added to the text of the address: what the app wrote in it stays as it is
    var end = url.href.indexOf("#");
    var head = end < 0 ? url.href : url.href.slice(0, end);
    if (MARKED.test(head)) return url.href;
    return head + (head.indexOf("?") < 0 ? "?" : "&") + "side_door_as=" + kind + url.href.slice(head.length);
  }

  // A worker made from a text of the page ("blob:") never goes through Side
  // Door. Another one is made, in one text: web/worker.js, then the text of the
  // app. Nothing is loaded from it, which the policy of the app could refuse,
  // and the app may give up its own address right after, as before.
  // run.py puts the text of web/worker.js here, in the copy nginx serves
  var WORKER_SOURCE = "";
  var texts = Object.create(null); // "blob:" address of the app -> its text
  var wrapped = Object.create(null); // the same -> the address with Side Door
  var NativeURL = window.URL;
  var createAddress = NativeURL && NativeURL.createObjectURL;
  var revokeAddress = NativeURL && NativeURL.revokeObjectURL;
  if (createAddress && revokeAddress && window.Blob) {
    NativeURL.createObjectURL = function (what) {
      var address = createAddress.apply(this, arguments);
      if (what instanceof window.Blob) texts[address] = what;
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
  function workerAddress(value, options) {
    if (typeof value !== "string" && !(NativeURL && value instanceof NativeURL)) return value;
    var text = String(value);
    // A "data:" worker has no address in common with its page: left alone
    if (/^data:/i.test(text)) return value;
    if (!/^blob:/i.test(text)) return marked(fix(text), options && options.type === "module" ? "module" : "worker");
    if (!WORKER_SOURCE || !texts[text]) return value;
    // The same address for the same text: a shared worker stays one
    if (!wrapped[text]) {
      var settings = { base: base, part: part, own: own, shim: me.src };
      wrapped[text] = createAddress.call(NativeURL, new Blob(["self.__sd_worker=" + JSON.stringify(settings) + ";\n",
        WORKER_SOURCE, "\n", texts[text]], { type: "text/javascript" }));
    }
    return wrapped[text];
  }
  ["Worker", "SharedWorker"].forEach(function (name) {
    var Original = window[name];
    if (!Original || !window.Proxy || !window.Reflect) return;
    try {
      window[name] = new Proxy(Original, {
        construct: function (target, args, made) {
          if (args.length) args[0] = workerAddress(args[0], args[1]);
          return Reflect.construct(target, args, made);
        }
      });
    } catch (error) { /* kept as it is */ }
  });

  // A list of pictures: "/a.png 1x, /b.png 2x"
  function fixPictures(value) {
    if (typeof value !== "string") return value;
    return value.replace(/(^\s*|\s[\d.]+[wxh]\s*,\s*|,\s+)(\/(?!\/)[^\s,]*)/g, function (all, before, path) {
      return before + (under(path.split(/[?#]/)[0]) ? path : base + path.slice(1));
    });
  }
  // Addresses the app puts on elements it creates
  [
    [window.HTMLScriptElement, "src"], [window.HTMLImageElement, "src"],
    [window.HTMLLinkElement, "href"], [window.HTMLAnchorElement, "href"],
    [window.HTMLIFrameElement, "src"], [window.HTMLSourceElement, "src"],
    [window.HTMLMediaElement, "src"], [window.HTMLFormElement, "action"],
    [window.HTMLButtonElement, "formAction"], [window.HTMLInputElement, "formAction"],
    [window.HTMLVideoElement, "poster"], [window.HTMLObjectElement, "data"],
    [window.HTMLEmbedElement, "src"], [window.HTMLTrackElement, "src"],
    [window.HTMLAreaElement, "href"], [window.HTMLBaseElement, "href"],
    [window.HTMLImageElement, "srcset", fixPictures], [window.HTMLSourceElement, "srcset", fixPictures]
  ].forEach(function (pair) {
    var proto = pair[0] && pair[0].prototype;
    var found = proto && Object.getOwnPropertyDescriptor(proto, pair[1]);
    if (!found || !found.set) return;
    Object.defineProperty(proto, pair[1], {
      get: found.get,
      set: function (value) { found.set.call(this, (pair[2] || fix)(value)); },
      configurable: true,
      enumerable: found.enumerable
    });
  });
  // The storage of the browser (localStorage, sessionStorage) is the one of
  // Home Assistant: an app that empties it at log out would log you out of
  // Home Assistant too. Each app gets its own part of it instead: it only
  // sees, changes and empties what it wrote itself.
  var part = "side_door/" + (tab ? tab[1] : "app") + "/";
  function ownPart(real) {
    function keys() {
      var found = [];
      for (var i = 0; i < real.length; i++) {
        var key = real.key(i);
        if (key !== null && key.indexOf(part) === 0) found.push(key.slice(part.length));
      }
      return found;
    }
    var methods = {
      getItem: function (key) { return real.getItem(part + String(key)); },
      setItem: function (key, value) { real.setItem(part + String(key), String(value)); },
      removeItem: function (key) { real.removeItem(part + String(key)); },
      clear: function () { keys().forEach(function (key) { real.removeItem(part + key); }); },
      key: function (index) { var all = keys(); return index >= 0 && index < all.length ? all[index] : null; }
    };
    return new Proxy({}, {
      get: function (target, name) {
        if (name === "length") return keys().length;
        if (Object.prototype.hasOwnProperty.call(methods, name)) return methods[name];
        if (typeof name === "symbol") return undefined;
        return methods.getItem(name) === null ? undefined : methods.getItem(name);
      },
      set: function (target, name, value) {
        if (typeof name !== "symbol") methods.setItem(name, value);
        return true;
      },
      has: function (target, name) {
        return name === "length" || Object.prototype.hasOwnProperty.call(methods, name) ||
          (typeof name !== "symbol" && methods.getItem(name) !== null);
      },
      deleteProperty: function (target, name) {
        if (typeof name !== "symbol") methods.removeItem(name);
        return true;
      },
      ownKeys: function () { return keys(); },
      getOwnPropertyDescriptor: function (target, name) {
        var value = typeof name === "symbol" ? null : methods.getItem(name);
        return value === null ? undefined : { value: value, writable: true, enumerable: true, configurable: true };
      }
    });
  }
  // The files an app keeps (Cache Storage) and its databases (IndexedDB) are
  // shared by everything at the address of Home Assistant too. Each app gets
  // its own part, the same as in its workers (web/worker.js): an app that
  // empties "all" caches or databases only empties its own.
  var ownCaches = null;
  var deleteCache = null;
  if (window.CacheStorage && window.Cache) {
    var address = function (value) { return typeof value === "string" || value instanceof URL ? fix(value) : value; };
    ["match", "matchAll", "add", "put", "delete", "keys"].forEach(function (name) {
      var original = Cache.prototype[name];
      if (!original) return;
      Cache.prototype[name] = function (first) {
        var args = Array.prototype.slice.call(arguments);
        if (args.length) args[0] = address(first);
        return original.apply(this, args);
      };
    });
    var originalAddAll = Cache.prototype.addAll;
    Cache.prototype.addAll = function (list) { return originalAddAll.call(this, Array.from(list, address)); };
    var storageOfCaches = CacheStorage.prototype;
    var openCache = storageOfCaches.open;
    var hasCache = storageOfCaches.has;
    var listCaches = storageOfCaches.keys;
    var matchCaches = storageOfCaches.match;
    deleteCache = storageOfCaches["delete"];
    storageOfCaches.open = function (name) { return openCache.call(this, part + name); };
    storageOfCaches.has = function (name) { return hasCache.call(this, part + name); };
    storageOfCaches["delete"] = function (name) { return deleteCache.call(this, part + name); };
    ownCaches = function (caches) {
      return listCaches.call(caches).then(function (names) {
        return names.filter(function (name) { return name.indexOf(part) === 0; });
      });
    };
    storageOfCaches.keys = function () {
      return ownCaches(this).then(function (names) {
        return names.map(function (name) { return name.slice(part.length); });
      });
    };
    storageOfCaches.match = function (what, options) {
      var caches = this;
      what = address(what);
      if (options && options.cacheName) {
        return matchCaches.call(caches, what, Object.assign({}, options, { cacheName: part + options.cacheName }));
      }
      return ownCaches(caches).then(function (names) {
        return names.reduce(function (before, name) {
          return before.then(function (found) {
            return found || matchCaches.call(caches, what, Object.assign({}, options, { cacheName: name }));
          });
        }, Promise.resolve(undefined));
      });
    };
  }
  if (window.IDBFactory) {
    var factory = IDBFactory.prototype;
    var openDatabase = factory.open;
    var deleteDatabase = factory.deleteDatabase;
    var listDatabases = factory.databases;
    factory.open = function (name, version) {
      return version === undefined ? openDatabase.call(this, part + name) : openDatabase.call(this, part + name, version);
    };
    factory.deleteDatabase = function (name) { return deleteDatabase.call(this, part + name); };
    if (listDatabases) {
      factory.databases = function () {
        return listDatabases.call(this).then(function (list) {
          return list.filter(function (each) { return String(each.name).indexOf(part) === 0; })
            .map(function (each) { return { name: each.name.slice(part.length), version: each.version }; });
        });
      };
    }
    var named = window.IDBDatabase && Object.getOwnPropertyDescriptor(IDBDatabase.prototype, "name");
    if (named && named.get) {
      Object.defineProperty(IDBDatabase.prototype, "name", {
        get: function () {
          var name = named.get.call(this);
          return name.indexOf(part) === 0 ? name.slice(part.length) : name;
        },
        configurable: true,
        enumerable: named.enumerable
      });
    }
  }

  // The messages between pages go to everything at the address of Home
  // Assistant too: each app has its own channels, shared with its workers
  // (web/worker.js)
  if (window.BroadcastChannel && window.Proxy && window.Reflect) {
    var channelName = Object.getOwnPropertyDescriptor(BroadcastChannel.prototype, "name");
    if (channelName && channelName.get) {
      Object.defineProperty(BroadcastChannel.prototype, "name", {
        get: function () {
          var name = channelName.get.call(this);
          return name.indexOf(part) === 0 ? name.slice(part.length) : name;
        },
        configurable: true,
        enumerable: channelName.enumerable
      });
    }
    window.BroadcastChannel = new Proxy(window.BroadcastChannel, {
      construct: function (target, args, made) {
        if (args.length) args[0] = part + args[0];
        return Reflect.construct(target, args, made);
      }
    });
  }

  // Side Door changed (its version or its configuration) since this app was
  // last opened in this browser: what the workers of the app kept was
  // rewritten another way, and would be served as it is. Its workers and its
  // kept files are removed, and the page is loaded again, once. Its databases
  // and its storage are data of the user: they are left alone.
  try {
    var markKey = "side_door_mark/" + part;
    var seen = window.localStorage.getItem(markKey);
    if (MARK && seen !== MARK) {
      window.localStorage.setItem(markKey, MARK);
      var jobs = [removeWorkers()];
      if (ownCaches && window.caches) {
        jobs.push(ownCaches(window.caches).then(function (names) {
          return Promise.all(names.map(function (name) { return deleteCache.call(window.caches, name); }));
        }));
      }
      Promise.all(jobs).then(function (done) {
        if (done[0].length) real.reload();
      }, function () {});
    }
  } catch (error) { /* no storage: nothing is checked */ }

  ["localStorage", "sessionStorage"].forEach(function (name) {
    try {
      var real = window[name];
      if (real) Object.defineProperty(window, name, { value: ownPart(real), configurable: true });
    } catch (error) { /* storage not available: left as it is */ }
  });

  // Cookies the app writes in JavaScript. A path the app gives ("path=/")
  // is moved under the path of the app, as for the cookies of its answers;
  // a domain it gives is dropped (it is not the one of Home Assistant).
  // Home Assistant opened in plain HTTP: "Secure" and "Partitioned" are
  // dropped, "SameSite=None" becomes "Lax", as for the cookies of its answers.
  // A name in "__Secure-" (plain HTTP) or "__Host-" (always) is kept by the
  // browser under a name of Side Door, and read by the app under its own name
  // (see njs/side_door.js).
  var plainHttp = location.protocol === "http:";
  var cookieProperty = Object.getOwnPropertyDescriptor(Document.prototype, "cookie");
  if (cookieProperty && cookieProperty.set) {
    Object.defineProperty(document, "cookie", {
      get: function () {
        var list = [];
        String(cookieProperty.get.call(document)).split(";").forEach(function (cookie) {
          var marked = /^\s*side_door\.(__(secure|host)-)/i.exec(cookie);
          if (marked) {
            if (!plainHttp && marked[2].toLowerCase() === "secure") return;
            cookie = cookie.replace(/^(\s*)side_door\./i, "$1");
          }
          list.push(cookie.trim());
        });
        return list.join("; ");
      },
      set: function (value) {
        value = String(value)
          .replace(/;\s*domain=[^;]*/ig, "")
          .replace(/(;\s*path=)([^;]*)/i, function (all, start, path) {
            path = path.trim();
            return start + (path.charAt(0) === "/" && !under(path) ? base + path.slice(1) : path);
          });
        if (plainHttp) {
          value = value
            .replace(/;\s*(secure|partitioned)(?=\s*(;|$))/ig, "")
            .replace(/;\s*samesite=none/ig, "; SameSite=Lax");
        }
        var prefix = /^\s*__(secure|host)-/i.exec(value);
        if (prefix && (plainHttp || prefix[1].toLowerCase() === "host")) {
          value = "side_door." + value.replace(/^\s+/, "");
        }
        cookieProperty.set.call(document, value);
      },
      configurable: true
    });
  }

  // The address of a drawing (SVG): "#icon" is in the page itself and stays
  function fixDrawing(value) {
    return /^\/(?!\/)/.test(String(value)) ? fix(value) : value;
  }
  var DRAWN = /^(use|image|a|script)$/;
  var originalSetAttributeNS = Element.prototype.setAttributeNS;
  if (originalSetAttributeNS) {
    Element.prototype.setAttributeNS = function (space, name, value) {
      if (/^(xlink:)?href$/.test(String(name)) && DRAWN.test(this.tagName)) value = fixDrawing(value);
      return originalSetAttributeNS.call(this, space, name, value);
    };
  }
  var originalSetAttribute = Element.prototype.setAttribute;
  Element.prototype.setAttribute = function (name, value) {
    var lower = String(name).toLowerCase();
    if (lower === "srcset" && /^(IMG|SOURCE)$/.test(this.tagName)) {
      value = fixPictures(String(value));
    } else if ((lower === "href" || lower === "xlink:href") && DRAWN.test(this.tagName)) {
      value = fixDrawing(value);
    } else if (((lower === "src" || lower === "href") &&
         /^(SCRIPT|IMG|LINK|A|IFRAME|SOURCE|VIDEO|AUDIO|TRACK|EMBED|AREA|BASE)$/.test(this.tagName)) ||
        (lower === "data" && this.tagName === "OBJECT") ||
        (lower === "action" && this.tagName === "FORM") ||
        (lower === "formaction" && /^(BUTTON|INPUT)$/.test(this.tagName)) ||
        (lower === "poster" && this.tagName === "VIDEO")) {
      value = fix(value);
    }
    return originalSetAttribute.call(this, name, value);
  };

  // HTML the app inserts as a block (innerHTML, outerHTML, insertAdjacentHTML):
  // the paths starting with "/" in its address attributes are moved, as the
  // add-on does in the pages it relays
  var IN_HTML = /(\s(?:href|xlink:href|src|action|formaction|poster|data)\s*=\s*)(["'])(\/(?!\/)[^"']*)/gi;
  var PICTURES = /(\ssrcset\s*=\s*)("[^"]*"|'[^']*')/gi;
  function fixHtml(text) {
    if (typeof text !== "string" || text.indexOf("=") === -1) return text;
    return text.replace(IN_HTML, function (all, start, quote, path) {
      return start + quote + (under(path.split(/[?#]/)[0]) ? path : base + path.slice(1));
    }).replace(PICTURES, function (all, start, list) {
      return start + list.charAt(0) + fixPictures(list.slice(1, -1)) + list.charAt(0);
    });
  }
  ["innerHTML", "outerHTML"].forEach(function (name) {
    var found = Object.getOwnPropertyDescriptor(Element.prototype, name);
    if (!found || !found.set) return;
    Object.defineProperty(Element.prototype, name, {
      get: found.get,
      set: function (value) { found.set.call(this, fixHtml(value)); },
      configurable: true,
      enumerable: found.enumerable
    });
  });
  var originalInsert = Element.prototype.insertAdjacentHTML;
  if (originalInsert) {
    Element.prototype.insertAdjacentHTML = function (where, text) {
      return originalInsert.call(this, where, fixHtml(text));
    };
  }
})();
