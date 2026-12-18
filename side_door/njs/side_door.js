// © 2026 Pintjes. All rights reserved. See LICENSE.
// Side Door: what nginx changes in the answers of the apps.
//
// run.py copies this file and puts the apps of the configuration in APPS:
//   { "<number>": { path, base, own, rewrite, inject, prefixes } }
//   path      path of the app under the ingress path ("/" or "/app/<id>/")
//   base      path of the app on its own server ("/" most of the time)
//   own       full address of the app ("http://192.168.1.10:8000/")
//   rewrite   move the paths of the app under the ingress path
//   inject    load the script that moves the addresses built in JavaScript
//   prefixes  texts found right before a path of the app
//   workers   false when the service workers of the app are turned off
var APPS = {};
//   users     names of the accounts, besides the administrators, the app is
//             shared with (lower case)
// run.py also sets USERS: { "<name>": "<tabs page of that account>" }
var USERS = {};
// run.py also sets WORKER: the text of web/worker.js, put in front of the
// script of a worker of an app
var WORKER = '';
// What a service worker turned off is given instead of its script: a worker
// that removes itself
var NO_WORKER = "self.addEventListener('install',function(){self.skipWaiting();});"
    + "self.addEventListener('activate',function(e){e.waitUntil(self.registration.unregister());});\n";
// run.py also sets MARK: it changes with the version of the add-on and with
// its configuration. It is put in the ETag of the answers, so that a browser
// never reuses a page or a script rewritten another way.
var MARK = '';

// Answers that are texts and may hold addresses
var TEXTS = {
    'text/html': 'html',
    'text/css': 'css',
    'application/javascript': 'js',
    'text/javascript': 'js',
    'application/x-javascript': 'js',
    'application/json': 'json',
    'application/graphql-response+json': 'json',
    'application/manifest+json': 'json'
};
// A bigger answer is relayed as it is
var LARGEST = 32 * 1024 * 1024;

// Kept for the whole answer (one copy of this script runs per request)
var nonce = '';
var kind = null;
var chunks = [];
var size = 0;
var injected = false;
var isPage = false;
var inComment = false;
var prefixed = false;
// Where the page is: '' in its tags, 'code' in a script, 'map' in an import map
var inScript = '';

function app(r) {
    return APPS[r.variables.sd_app];
}

// Who is looking, as Home Assistant says it. The panel is open to every
// account: what each one reaches is decided here. The Supervisor sets these
// headers itself and drops the ones a browser would send. Without them, nobody
// is let in.
function administrator(r) {
    return String(r.headersIn['X-Remote-User-Groups'] || '').split(',').some(function (group) {
        return group.trim() === 'system-admin';
    });
}

function userName(r) {
    return String(r.headersIn['X-Remote-User-Name'] || '').trim().toLowerCase();
}

// js_set, before an app is relayed: "1" lets the request through. Anything
// else, an error of this script included, refuses it.
function allowed(r) {
    if (administrator(r)) {
        return '1';
    }
    var a = app(r);
    var name = userName(r);
    return a && name && a.users && a.users.indexOf(name) !== -1 ? '1' : '';
}

// js_set: the tabs page of who is looking (its file), empty when there is none
function tabsPage(r) {
    if (administrator(r)) {
        return 'index.html';
    }
    var name = userName(r);
    if (name && Object.prototype.hasOwnProperty.call(USERS, name)) {
        return USERS[name];
    }
    if (!r.headersIn['X-Remote-User-Groups']) {
        r.warn('side_door: refused, Home Assistant did not say the groups of the user (Supervisor 2026.10.4 or later is needed)');
    }
    return '';
}

// The kind of worker a script is asked for ('serviceworker', 'worker',
// 'sharedworker'), or null: said by the browser with the request, or by the
// mark on the address
function workerKind(r) {
    var asked = r.headersIn || {};
    var kind = String(asked['Sec-Fetch-Dest'] || '').toLowerCase();
    if (kind === 'serviceworker' || kind === 'worker' || kind === 'sharedworker') {
        return kind;
    }
    if (String(asked['Service-Worker'] || '').toLowerCase() === 'script') {
        return 'serviceworker';
    }
    // The mark web/shim.js puts on the address of a plain worker: the browser
    // says nothing over plain HTTP, and says something else when a service
    // worker (the one of Home Assistant) asked for the script again
    return /^(worker|module|boot)$/.test(r.variables.arg_side_door_as || '') ? 'worker' : null;
}

// What comes before the script of a worker: the line that tells it the app,
// then web/worker.js
function inFront(r, a, ingress) {
    var settings = {
        base: ingress, part: partOf(a.path), own: a.own,
        shim: (r.variables.sd_prefix || '') + '/side_door_shim.js', mark: MARK
    };
    return 'self.__sd_worker=' + JSON.stringify(settings).replace(/</g, '\\u003c') + ';\n' + WORKER + '\n';
}

// The part of the storage of the browser of an app: as in web/shim.js
function partOf(path) {
    var tab = /\/app\/([^\/]+)\/$/.exec(path);
    return 'side_door/' + (tab ? tab[1] : 'app') + '/';
}

function textKind(r) {
    var type = r.headersOut['Content-Type'] || '';
    return TEXTS[type.split(';')[0].trim().toLowerCase()] || null;
}

// The kind of text of an answer the add-on may rewrite, or null. Left alone:
// an answer the app compressed anyway (its bytes are not text), and a piece
// of an answer (206), whose addresses may be cut in two.
function rewritable(r, a) {
    if (!a || !(a.rewrite || a.inject) || r.status === 206) {
        return null;
    }
    var encoding = String(r.headersOut['Content-Encoding'] || '').trim().toLowerCase();
    if (encoding && encoding !== 'identity') {
        return null;
    }
    // A text the app says is not in UTF-8 (ISO-8859-1, Windows-1252...) would
    // lose its accented letters: relayed as it is
    var charset = /;\s*charset=["']?([^"';\s]+)/i.exec(String(r.headersOut['Content-Type'] || ''));
    if (charset && !/^(utf-?8|us-ascii)$/i.test(charset[1])) {
        return null;
    }
    return textKind(r);
}

function escapeRegExp(text) {
    return text.replace(/[.*+?^${}()|[\]\\\/]/g, '\\$&');
}

function replaceAll(text, from, to) {
    return text.indexOf(from) === -1 ? text : text.split(from).join(to);
}

// Whether the end of a text is also its start ("//" or "a/a/"): such a text
// can be found again inside a place where it was found
function overlaps(text) {
    for (var size = 1; size < text.length; size++) {
        if (text.slice(0, size) === text.slice(text.length - size)) {
            return true;
        }
    }
    return false;
}

// Every path of the app right after a prefix, moved under the ingress path.
// With the base "/", "prefix//host..." is another site: left as it is.
// Cut with split, not a regular expression with a function: in njs, the cost
// of that grows with the square of the text (a script of 8 MB on one line
// held nginx for more than a minute).
function movePaths(text, prefix, base, ingress) {
    var from = prefix + base;
    if (text.indexOf(from) === -1) {
        return text;
    }
    if (base !== '/') {
        return text.split(from).join(prefix + ingress);
    }
    if (overlaps(from)) {
        // A rare prefix of the configuration: the regular expression finds
        // what split would miss
        return text.replace(new RegExp(escapeRegExp(from) + '(?!\\/)', 'g'), function () { return prefix + ingress; });
    }
    var pieces = text.split(from);
    var out = [pieces[0]];
    for (var i = 1; i < pieces.length; i++) {
        out.push(pieces[i].charAt(0) === '/' ? from : prefix + ingress, pieces[i]);
    }
    return out.join('');
}

// The paths of a page that the prefixes miss: attributes without quotes, in
// capitals or with spaces, every picture of a "srcset", the page a "refresh"
// goes to, the addresses of an import map. A path already moved stays as it
// is. Scripts are left alone: "data=/x/" is a regular expression there.
function pageAddresses(text, base, ingress) {
    var moved = ingress.indexOf(base) === 0 ? escapeRegExp(ingress.slice(base.length)) : '';
    var not = [base === '/' ? '\\/' : '', moved].filter(function (each) { return each; }).join('|');
    var path = escapeRegExp(base) + (not ? '(?!' + not + ')' : '');
    var to = '$1' + ingress.replace(/\$/g, '$$$$');
    var attribute = new RegExp('(\\s(?:href|src|action|formaction|poster|data)\\s*=\\s*["\']?)' + path, 'gi');
    var refresh = new RegExp('(\\scontent\\s*=\\s*["\']?\\s*[\\d.]+\\s*[;,]\\s*url\\s*=\\s*["\']?)' + path, 'gi');
    var picture = new RegExp('(^\\s*|\\s[\\d.]+[wxh]\\s*,\\s*|,\\s+)' + path, 'g');
    var quoted = new RegExp('(")' + path, 'g');

    function pictures(html) {
        if (!/srcset/i.test(html)) {
            return html;
        }
        var find = /\s(?:image)?srcset\s*=\s*(?:"([^"]*)"|'([^']*)')/gi;
        var out = [];
        var from = 0;
        for (var found = find.exec(html); found; found = find.exec(html)) {
            var list = found[1] || found[2] || '';
            var start = found.index + found[0].length - 1 - list.length;
            out.push(html.slice(from, start), list.replace(picture, to));
            from = start + list.length;
        }
        return out.join('') + html.slice(from);
    }

    var parts = [];
    while (text) {
        if (inScript) {
            var end = text.search(/<\/script/i);
            var inside = end === -1 ? text : text.slice(0, end);
            parts.push(inScript === 'map' ? inside.replace(quoted, to) : inside);
            if (end === -1) {
                break;
            }
            text = text.slice(end);
            inScript = '';
        }
        var open = /<script\b[^>]*>/i.exec(text);
        var cut = open ? open.index + open[0].length : text.length;
        parts.push(pictures(text.slice(0, cut).replace(attribute, to).replace(refresh, to)));
        text = text.slice(cut);
        if (open) {
            inScript = /\stype\s*=\s*["']?importmap/i.test(open[0]) ? 'map' : 'code';
        }
    }
    return parts.join('');
}

// The script of Side Door, put before anything of the app: first in <head>, or
// before the first tag of a page that has no <head>. A piece of HTML an app
// asks for itself (no doctype, no <html>) only gets it in a <head>.
function withScript(text, tag) {
    var from = 0;
    if (inComment) {
        from = text.indexOf('-->');
        if (from === -1) {
            return text;
        }
        inComment = false;
    }
    var find = /<!--|<!doctype\b|<([a-z][a-z0-9]*)\b[^>]*>/gi;
    find.lastIndex = from;
    for (var found = find.exec(text); found; found = find.exec(text)) {
        var name = (found[1] || '').toLowerCase();
        if (found[0] === '<!--') {
            var end = text.indexOf('-->', found.index + 4);
            if (end === -1) {
                inComment = true;
                return text;
            }
            find.lastIndex = end;
        } else if (!name || name === 'html') {
            isPage = true;
        } else if (name === 'head' || isPage) {
            var at = found.index + (name === 'head' ? found[0].length : 0);
            injected = true;
            return text.slice(0, at) + tag + text.slice(at);
        }
    }
    return text;
}

// The other ways a script reads the address bar, the routers of single-page
// apps above all:
// - "location.pathname" or "e.location.href", without "window." in front.
//   "location" may also be a variable of the app: __sd_here (web/shim.js,
//   web/worker.js) only replaces the address bar of the browser, and gives
//   anything else back as it is. Only what shows or changes the path is
//   touched. The new text starts with a name, never with "(": a line before it
//   may have no semicolon.
// - "window = document.defaultView" as a default value (React Router): the
//   window then seen has the address bar of the app. The same for
//   "{history, location} = window" (Vue Router).
// - "read(base,location)": handed over whole, as the last argument of a call.
//   What is followed by "{" or "=>" is the definition of a function.
function routerAddresses(text) {
    return text
        .replace(/([\w$]\(|,)location\)(?!\s*(\{|=>))/g, '$1globalThis.__sd_here(location))')
        .replace(/(\bnew URL\([^()\n]{1,200},\s+)location(\s*\))/g, '$1globalThis.__sd_here(location)$2')
        .replace(/(\{[\w$\s:,]{0,200}\blocation\b[\w$\s:,]{0,200}\}\s*=\s*)window(?![\w$.([])/g, '$1document.__sd_view')
        .replace(/(^|[^\w$.'"\/-])([A-Za-z_$][\w$]*\.)?location(?=\s*\??\.\s*(pathname|href|assign|replace)(?![\w$]))/g,
            '$1globalThis.__sd_here($2location)')
        .replace(/(\bwindow\s*(:\s*[\w$]+\s*)?=\s*)document\.defaultView(?![\w$.([])/g, '$1document.__sd_view')
        .replace(/(\bvoid 0\s*(===?\s*[\w$.]+\s*)?\?\s*)document\.defaultView(?![\w$.([])/g, '$1document.__sd_view');
}

// The texts of an answer, with the addresses of the app moved
function rewrite(r, a, type, text) {
    var ingress = (r.variables.sd_prefix || '') + a.path;
    if (a.rewrite) {
        // A path of the app right after a known text. Upper and lower case
        // are told apart: 'src="/' must not catch 'imgSrc="/' in a script.
        // "//host/..." is another site, not a path: left as it is.
        a.prefixes.forEach(function (prefix) {
            text = movePaths(text, prefix, a.base, ingress);
        });
        if (type === 'html') {
            text = pageAddresses(text, a.base, ingress);
        }
        // Full addresses of the app itself, as some apps write them in their
        // answers. They stay full addresses: an app may refuse a bare path.
        var full = (r.variables.sd_public || '') + ingress;
        text = replaceAll(text, a.own, full);
        text = replaceAll(text, a.own.replace(/\//g, '\\/'), full);
    }
    if (type === 'html') {
        text = metaPolicies(text);
    }
    if (type === 'html' || type === 'js') {
        // An app may check the fingerprint of its scripts before running them
        // (Subresource Integrity). A rewritten script no longer has the
        // fingerprint the app knows, and would be refused: the check is dropped.
        if (type === 'html') {
            text = text.replace(/\sintegrity=("[^"]*"|'[^']*')/g, '');
        }
        text = text.replace(/\.integrity\s*=(?!=)/g, '.sdIntegrity=');
    }
    if (a.inject && (type === 'html' || type === 'js')) {
        // The app sees an address bar without the ingress path, and itself
        // as the top page (see web/shim.js)
        text = text.replace(/\bwindow\.location(?![\w$])/g, 'window.__sd_loc')
            .replace(/\bdocument\.location(?![\w$])/g, 'document.__sd_loc')
            .replace(/\bwindow\.(top|parent)(?![\w$])/g, 'window.self');
        if (type === 'js') {
            text = routerAddresses(text);
        }
        if (type === 'html') {
            // A page that works out by itself the path it is served under
            // (SvelteKit) needs no help: its scripts see the real address
            text = text.replace(/(\bnew URL\(\s*("[^"\n]{0,200}"|'[^'\n]{0,200}')\s*,\s*)location(\s*\)\.pathname)/g,
                '$1globalThis.__sd_own(location)$3');
            // data-own: the address of the app itself, so that the script can
            // put it back in what the app sends (see web/shim.js)
            var tag = '<script src="' + (r.variables.sd_prefix || '') + '/side_door_shim.js" data-base="'
                + ingress + '" data-own="' + a.own.replace(/["<>&]/g, '') + '"'
                + (a.workers === false ? ' data-sw="off"' : '')
                + (nonce ? ' nonce="' + nonce + '"' : '') + '></script>';
            // Once per page: the page may come in several pieces
            if (!injected) {
                text = withScript(text, tag);
            }
        }
        // The script of a worker: web/worker.js comes first (once: the script
        // may come in several pieces), after the line that tells it the app
        if (type === 'js' && WORKER && !prefixed && workerKind(r)) {
            prefixed = true;
            // What a module imports runs before the module itself: a module
            // worker imports Side Door first, from its own address
            if (r.variables.arg_side_door_as === 'module') {
                var name = r.uri.slice(r.uri.lastIndexOf('/') + 1);
                text = 'import ' + JSON.stringify('./' + encodeURIComponent(name) + '?side_door_as=boot') + ';\n' + text;
            } else {
                text = inFront(r, a, ingress) + text;
            }
        }
    }
    return text;
}

// The cookie of the ingress of Home Assistant: it belongs to the session of
// who is looking, and is none of the business of the apps. They neither get it
// nor set one of that name.
// (also written as a cookie without a name, which a browser would send back
// as that text)
var HA_COOKIE = /^\s*(=\s*)?ingress_session\s*(=|$)/;

// Names a browser keeps only for a cookie marked "Secure" ("__Secure-"), or
// also with "Path=/" and no "Domain" ("__Host-"). Side Door moves the path of
// every cookie under the path of the app, and drops "Secure" when Home
// Assistant is opened in plain HTTP: such a cookie is given to the browser
// under a name of Side Door (the same, behind PREFIXED_MARK), and to the app
// under its own name again.
var PREFIXED = /^\s*(__(secure|host)-)/i;
var PREFIXED_MARK = 'side_door.';
var MARKED = /^\s*side_door\.(__(secure|host)-)/i;

// Whether a cookie of this name is given to the browser under a name of Side
// Door: one in "__Host-" always, one in "__Secure-" in plain HTTP only.
function needsMark(cookie, plain) {
    var prefix = PREFIXED.exec(cookie);
    return !!prefix && (plain || prefix[2].toLowerCase() === 'host');
}

// The cookies of the request as an app gets them (js_set): all but the one of
// Home Assistant, those Side Door renamed under their own names again. One in
// "__Secure-" renamed in plain HTTP is not passed on over HTTPS: there the
// browser keeps the one of the app. Empty: nginx sends no Cookie header at all.
function appCookies(r) {
    var plain = r.variables.sd_plain === '1';
    var list = [];
    String(r.headersIn.Cookie || '').split(';').forEach(function (cookie) {
        if (HA_COOKIE.test(cookie)) {
            return;
        }
        var marked = MARKED.exec(cookie);
        if (marked) {
            if (!plain && marked[2].toLowerCase() === 'secure') {
                return;
            }
            cookie = cookie.replace(/^(\s*)side_door\./i, '$1');
        }
        list.push(cookie);
    });
    return list.join(';').trim();
}

// The cookies of an app, made acceptable for the browser:
// - "Domain=": the domain the app names (its own) is not the one of Home
//   Assistant, and the browser would refuse the cookie. Without it, the cookie
//   belongs to the address of Home Assistant, which is the one in use.
// - Home Assistant opened in plain HTTP: a browser refuses, on a plain HTTP
//   page, a cookie marked "Secure", and one marked "Partitioned" or
//   "SameSite=None" without "Secure". Over HTTPS these marks are left alone.
// - A name in "__Secure-" (plain HTTP) or "__Host-" (always) is renamed (see
//   PREFIXED): the browser would refuse the cookie.
// - "Path=" outside the path of the app (a path nginx did not move: "rewrite"
//   off, or an app under a folder that names "/"): moved under it, as in
//   web/shim.js. Otherwise the browser would send the cookie to every other app.
function cookies(r, plain, a) {
    var list = r.headersOut['Set-Cookie'];
    if (!list) {
        return;
    }
    if (!Array.isArray(list)) {
        list = [list];
    }
    list = list.filter(function (cookie) { return !HA_COOKIE.test(cookie); });
    if (!list.length) {
        delete r.headersOut['Set-Cookie'];
        return;
    }
    var ingress = a ? (r.variables.sd_prefix || '') + a.path : '';
    r.headersOut['Set-Cookie'] = list.map(function (cookie) {
        cookie = cookie.replace(/;\s*domain=[^;]*/ig, '');
        if (ingress) {
            cookie = cookie.replace(/(;\s*path=)([^;]*)/ig, function (all, start, path) {
                return start + cookiePath(path.trim(), ingress, a.base);
            });
        }
        if (plain) {
            cookie = cookie
                .replace(/;\s*(secure|partitioned)(?=\s*(;|$))/ig, '')
                .replace(/;\s*samesite=none/ig, '; SameSite=Lax');
        }
        if (needsMark(cookie, plain)) {
            cookie = PREFIXED_MARK + cookie.replace(/^\s+/, '');
        }
        return cookie;
    });
}

// The path of a cookie of the app, never outside the path of the app: kept
// when it is under it; a path of the app on its own server is moved under it;
// any other path starting with "/" becomes the path of the app. A value that
// does not start with "/" is left: the browser ignores it and uses the folder
// of the page, which is under the path of the app.
function cookiePath(path, ingress, base) {
    if (path.charAt(0) !== '/' || path === ingress.slice(0, -1) || path.indexOf(ingress) === 0) {
        return path;
    }
    if (path.indexOf(base) === 0) {
        return ingress + path.slice(base.length);
    }
    return ingress;
}

function withoutFrameAncestors(policy) {
    return policy.split(';').filter(function (rule) {
        return !/^\s*frame-ancestors(\s|$)/i.test(rule);
    }).join(';');
}

// The same rule in a policy written in the page. The browser ignores it there
// (and says so in its console). A policy written with "&...;" codes is left as
// it is: they hold ";" themselves. Such a policy only applies to what follows
// it: the script the add-on injects comes first, and is not held by it.
function metaPolicies(text) {
    return text.replace(/<meta\b[^>]*>/gi, function (tag) {
        if (!/\shttp-equiv\s*=\s*["']?content-security-policy(?=["'\s\/>])/i.test(tag)) {
            return tag;
        }
        return tag.replace(/(\scontent\s*=\s*)("[^"]*"|'[^']*')/i, function (all, start, quoted) {
            if (quoted.indexOf('&') !== -1) {
                return all;
            }
            var quote = quoted.charAt(0);
            return start + quote + withoutFrameAncestors(quoted.slice(1, -1)) + quote;
        });
    });
}

// The rules of one policy that say which scripts may be loaded by a tag: where
// they are in 'rules' and their sources, or null when nothing limits them
function scriptSources(rules) {
    var names = ['script-src-elem', 'script-src', 'default-src'];
    for (var i = 0; i < names.length; i++) {
        for (var n = 0; n < rules.length; n++) {
            var words = rules[n].trim().split(/\s+/);
            if (words[0].toLowerCase() === names[i]) {
                return { at: n, sources: words.slice(1) };
            }
        }
    }
    return null;
}

function nonceOf(sources) {
    for (var i = 0; i < sources.length; i++) {
        var found = /^'nonce-([A-Za-z0-9+\/_=-]+)'$/i.exec(sources[i]);
        if (found) {
            return found[1];
        }
    }
    return '';
}

function newNonce() {
    try {
        return Buffer.from(crypto.getRandomValues(new Uint8Array(18))).toString('base64');
    } catch (error) {
        return '';
    }
}

// One policy, made to let the injected script load, and nothing else: left as
// it is when it already does. Returns [policy, true when it was changed].
function admitScript(r, policy) {
    var rules = policy.split(';');
    var found = scriptSources(rules);
    if (!found) {
        return [policy, false];
    }
    var words = found.sources.map(function (word) { return word.toLowerCase(); });
    // No script at all: the app has no script of its own either
    if (!words.length || (words.length === 1 && words[0] === "'none'")) {
        return [policy, false];
    }
    if (nonce && found.sources.some(function (word) { return word.slice(1) === 'nonce-' + nonce + "'"; })) {
        return [policy, false];
    }
    // "strict-dynamic": only a nonce or a fingerprint lets a script load
    var strict = words.indexOf("'strict-dynamic'") !== -1;
    if (!strict && (words.indexOf("'self'") !== -1 || words.indexOf('*') !== -1)) {
        return [policy, false];
    }
    // With a nonce or a fingerprint in the policy, or "strict-dynamic", the
    // browser already ignores 'unsafe-inline': one more nonce takes nothing
    // from the app. Without them it would: the address of the script is then
    // added, and only that one file.
    var guarded = strict || words.some(function (word) { return /^'(nonce|sha256|sha384|sha512)-/.test(word); });
    var home = r.variables.sd_public || '';
    var added = '';
    if (!guarded && /^https?:\/\/[A-Za-z0-9.:\[\]_-]+$/.test(home)) {
        added = home + (r.variables.sd_prefix || '') + '/side_door_shim.js';
    } else if (guarded || words.indexOf("'unsafe-inline'") === -1) {
        nonce = nonce || newNonce();
        added = nonce ? "'nonce-" + nonce + "'" : '';
    }
    if (!added) {
        r.warn('side_door: the Content-Security-Policy of the app does not let the injected script load');
        return [policy, false];
    }
    rules[found.at] = rules[found.at].replace(/\s*$/, ' ' + added);
    return [rules.join(';'), true];
}

// The security policy of a page (Content-Security-Policy). The page is shown
// inside the Home Assistant panel: the rule that says who may show it
// ("frame-ancestors") is taken out, like X-Frame-Options. The rest is kept.
// When the policy only runs the scripts that carry its pass ("nonce"), the
// pass is noted for the script the add-on injects. In a page that gets that
// script, a policy that would refuse it is completed for it alone ('admit').
// Returns true when a policy was completed.
function framePolicy(r, admit) {
    var found = ['Content-Security-Policy', 'Content-Security-Policy-Report-Only'].map(function (name) {
        var policy = r.headersOut[name];
        var text = !policy ? '' : Array.isArray(policy) ? policy.join(', ') : String(policy);
        // Several policies may come in one header, separated by commas
        return { name: name, policies: text ? text.split(',') : [] };
    });
    // The pass of the app, taken from what rules its scripts: the policy that
    // applies first, then the one that only reports
    found.forEach(function (header) {
        header.policies.forEach(function (policy) {
            var rule = scriptSources(policy.split(';'));
            nonce = nonce || (rule ? nonceOf(rule.sources) : '');
        });
    });
    var completed = false;
    found.forEach(function (header) {
        if (!header.policies.length) {
            return;
        }
        var kept = header.policies.map(withoutFrameAncestors).filter(function (policy) { return policy.trim(); });
        if (admit && header.name === 'Content-Security-Policy') {
            kept = kept.map(function (policy) {
                var result = admitScript(r, policy);
                completed = completed || result[1];
                return result[0];
            });
        }
        if (kept.length) {
            r.headersOut[header.name] = kept.join(',');
        } else {
            delete r.headersOut[header.name];
        }
    });
    return completed;
}

// How far the service worker of an app may reach (Service-Worker-Allowed):
// never outside the path of the app, since it would then see the pages of Home
// Assistant. A path of the app is moved under that path; anything else is
// dropped, and the worker keeps the scope of its own folder.
function workerScope(r, a) {
    var allowed = r.headersOut['Service-Worker-Allowed'];
    if (!allowed || !a) {
        return;
    }
    var value = String(allowed).trim();
    var ingress = (r.variables.sd_prefix || '') + a.path;
    var rest = null;
    if (value.indexOf(ingress) === 0) {
        rest = value.slice(ingress.length);
    } else if (value.indexOf(a.own) === 0) {
        rest = value.slice(a.own.length);
    } else if (value.indexOf(a.base) === 0 && value.indexOf('//') !== 0) {
        rest = value.slice(a.base.length);
    } else if (value.charAt(0) === '/' && a.base.indexOf(value) === 0) {
        rest = ''; // wider than the app: the whole app
    }
    // "..", plain or encoded, and "\" would climb out of the path
    if (rest === null || /(\.|%2e){2}|\\|%5c|,/i.test(rest)) {
        delete r.headersOut['Service-Worker-Allowed'];
    } else {
        r.headersOut['Service-Worker-Allowed'] = ingress + rest;
    }
}

function headers(r) {
    try {
        // First: nothing that fails afterwards may leave the cookies as the
        // app wrote them
        var a = app(r);
        cookies(r, r.variables.sd_plain === '1', a);
        var type = rewritable(r, a);
        var completed = framePolicy(r, type === 'html' && a.inject);
        workerScope(r, a);
        // A permanent redirection is never kept by the browser: it would
        // still be followed after the address of the app has been corrected
        if (r.status === 301 || r.status === 308) {
            r.headersOut['Cache-Control'] = 'no-store';
        }
        // What the browser keeps is tied to this version and configuration:
        // nginx only lets through the ETags that carry the same mark
        var etag = r.headersOut['ETag'];
        if (etag) {
            r.headersOut['ETag'] = 'W/"' + MARK + '-' + etag.replace(/^W\//, '').replace(/^"|"$/g, '') + '"';
        }
        if (!type) {
            return;
        }
        // The text will change: so will its length, and its date says nothing
        delete r.headersOut['Content-Length'];
        delete r.headersOut['Last-Modified'];
        if (a.inject && (type === 'html' || type === 'js')) {
            // Checked again at each visit: turning the option on or off takes
            // effect without emptying the cache of the browser
            r.headersOut['Cache-Control'] = 'no-cache';
            delete r.headersOut['Expires'];
            // The script of a worker is not the same text as that script asked
            // any other way: never answered "not changed" from one to the other
            if (type === 'js' && workerKind(r)) {
                delete r.headersOut['ETag'];
            }
        }
        if (completed) {
            // A page whose policy was completed is asked in full each time: an
            // answer "not changed" could bring back the policy of the app alone
            // over the page kept by the browser, or another nonce than its own
            r.headersOut['Cache-Control'] = 'no-store';
            delete r.headersOut['ETag'];
        }
    } catch (error) {
        r.error('side_door headers: ' + error);
    }
}

function body(r, data, flags) {
    var a = app(r);
    if (kind === null) {
        kind = rewritable(r, a) || 'as it is';
    }
    if (kind === 'as it is') {
        r.sendBuffer(data, flags);
        return;
    }
    // Service workers turned off for this app: the script asked for a service
    // worker is replaced by a worker that removes itself (see web/shim.js)
    if (kind === 'js' && a.inject && a.workers === false && workerKind(r) === 'serviceworker') {
        r.sendBuffer(prefixed ? '' : NO_WORKER, flags);
        prefixed = true;
        return;
    }
    // The first import of a module worker: Side Door alone, in place of the
    // script of the app asked a second time
    if (kind === 'js' && a.inject && WORKER && r.variables.arg_side_door_as === 'boot') {
        r.sendBuffer(prefixed ? '' : inFront(r, a, (r.variables.sd_prefix || '') + a.path), flags);
        prefixed = true;
        return;
    }
    // Kept as pieces (a copy of each, once) until a line ends: a long line
    // (a script on one line) is not copied again at each piece
    chunks.push(Buffer.from(data));
    size += data.length;
    if (size > LARGEST) {
        // A line too long to be text: relayed as it is from here on
        r.sendBuffer(Buffer.concat(chunks), flags);
        chunks = [];
        size = 0;
        kind = 'as it is';
        return;
    }
    // Sent as it comes, up to the last complete line: an answer that keeps
    // coming (a stream of data) reaches the browser without waiting for its
    // end. What the add-on changes never spans two lines, and a line break
    // never falls inside a UTF-8 character.
    var newline = data.lastIndexOf(10);
    if (newline === -1 && !flags.last) {
        return;
    }
    var whole = chunks.length === 1 ? chunks[0] : Buffer.concat(chunks);
    var cut = flags.last ? whole.length : whole.length - data.length + newline + 1;
    // The end of the answer is always passed on, even when it comes empty
    var ready = whole.slice(0, cut);
    var rest = whole.slice(cut);
    chunks = rest.length ? [rest] : [];
    size = rest.length;
    try {
        // Only a text in UTF-8 is rewritten. A text in another encoding read
        // as UTF-8 would lose its accented letters: from there on it is
        // relayed as it is. Read then written back, a UTF-8 text gives the
        // same bytes; any other does not.
        var text = ready.toString('utf8');
        if (Buffer.compare(Buffer.from(text, 'utf8'), ready) !== 0) {
            kind = 'as it is';
            r.sendBuffer(Buffer.concat([ready, rest]), flags);
            chunks = [];
            return;
        }
        r.sendBuffer(rewrite(r, a, kind, text), flags);
    } catch (error) {
        r.error('side_door body: ' + error);
        kind = 'as it is';
        r.sendBuffer(Buffer.concat([ready, rest]), flags);
        chunks = [];
    }
}

export default { headers, body, appCookies, allowed, tabsPage };
