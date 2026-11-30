// © 2026 Pintjes
// SPDX-License-Identifier: GPL-3.0-or-later
// What a browser keeps, pretended for the tests of web/shim.js and
// web/worker.js: Cache Storage and IndexedDB, shared by everything at the
// address of Home Assistant. 'kept' is that shared content.
export function storageOf(kept) {
  kept.caches = kept.caches || {};
  kept.databases = kept.databases || {};
  class Cache {
    constructor(files) { this.files = files; }
    put(request, response) { this.files[String(request.url || request)] = response; return Promise.resolve(); }
    add(request) { this.files[String(request)] = "added"; return Promise.resolve(); }
    addAll(list) { list.forEach((each) => { this.files[String(each)] = "added"; }); return Promise.resolve(); }
    match(request) { return Promise.resolve(this.files[String(request.address || request.url || request)]); }
    matchAll() { return Promise.resolve(Object.values(this.files)); }
    delete(request) { const had = String(request) in this.files; delete this.files[String(request)]; return Promise.resolve(had); }
    keys() { return Promise.resolve(Object.keys(this.files)); }
  }
  class CacheStorage {
    open(name) { kept.caches[name] = kept.caches[name] || {}; return Promise.resolve(new Cache(kept.caches[name])); }
    has(name) { return Promise.resolve(name in kept.caches); }
    delete(name) { const had = name in kept.caches; delete kept.caches[name]; return Promise.resolve(had); }
    keys() { return Promise.resolve(Object.keys(kept.caches)); }
    match(request, options) {
      const names = options && options.cacheName ? [options.cacheName] : Object.keys(kept.caches);
      for (const name of names) {
        const found = (kept.caches[name] || {})[String(request.url || request)];
        if (found !== undefined) return Promise.resolve(found);
      }
      return Promise.resolve(undefined);
    }
  }
  class IDBDatabase {
    constructor(name) { this.real = name; }
    get name() { return this.real; }
  }
  class IDBFactory {
    open(name, version) { kept.databases[name] = version || kept.databases[name] || 1; return new IDBDatabase(name); }
    deleteDatabase(name) { delete kept.databases[name]; return {}; }
    databases() { return Promise.resolve(Object.keys(kept.databases).map((name) => ({ name, version: kept.databases[name] }))); }
  }
  return { Cache, CacheStorage, IDBDatabase, IDBFactory };
}
