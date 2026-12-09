import { IdentityAdapter, expire, refreshIdentity } from "./identity.js?v=20261210.002";

export const LEGACY_PREFIX = "rss-reader:read:v1:";
const PREFERENCES = "rss-reader:preferences:v1";
const MODES = ["open", "scroll_past", "scroll_center"];
const STORES = ["read_state", "outbox", "bulk_pending", "sync_meta", "legacy"];
const uuid = () => crypto.randomUUID();
const accountNS = subject => `${location.origin}/user/${subject}`;
const guestNS = generation => `${location.origin}/guest/${generation}`;
const key = (namespace, feed_id, guid) => JSON.stringify([namespace, feed_id, guid]);
export const entryIdentity = entry => ({ feed_id: entry.workflowId, guid: entry.guid || "" });
const req = request => new Promise((resolve, reject) => {
  request.onsuccess = () => resolve(request.result); request.onerror = () => reject(request.error);
});
let mode = "open";
function readMode() {
  try { const value = JSON.parse(localStorage.getItem(PREFERENCES)); return MODES.includes(value?.read_mode) ? value.read_mode : "open"; }
  catch { return "open"; }
}
mode = readMode();

class ReadState {
  constructor() {
    this.namespace = ""; this.subject = null; this.pendingSubject = null;
    this.data = Object.fromEntries(STORES.map(store => [store, []]));
    this.listeners = new Set(); this.persistent = true; this.loaded = false;
    this.entries = []; this.feeds = new Set(); this.monotonic = new Map(); this.owner = uuid();
    this.epoch = 0; this.running = false; this.serial = Promise.resolve(); this.error = "";
    try { this.channel = new BroadcastChannel("rss-reader:read:v2"); } catch { /* storage notification remains */ }
    this.channel?.addEventListener("message", () => void this.reload().then(() => this.schedule()));
    window.addEventListener("storage", event => {
      if (event.key === PREFERENCES || event.key === null) { mode = readMode(); this.emit(); }
      if (event.key === null || event.key?.startsWith(LEGACY_PREFIX)) {
        if (event.key?.startsWith(LEGACY_PREFIX)) this.legacyUpdated = true;
        void this.configure(this.entries, this.feeds);
      }
      if (event.key === "rss-reader:read:wake") void this.reload().then(() => this.schedule());
    });
    window.addEventListener("reader:identitychange", () => void this.ready.then(() => this.identify()));
    for (const event of ["online", "focus"]) window.addEventListener(event, () => this.wake(true));
    window.addEventListener("offline", () => this.emit());
    document.addEventListener("visibilitychange", () => { if (!document.hidden) this.wake(); });
    setInterval(() => { if (!document.hidden) this.wake(); }, 30000);
    this.ready = this.initialize();
  }

  async initialize() {
    try {
      this.db = await new Promise((resolve, reject) => {
        const request = indexedDB.open("rss-reader:read:v2", 1);
        request.onupgradeneeded = () => { for (const name of STORES) request.result.createObjectStore(name, { keyPath: "id" }); };
        request.onsuccess = () => resolve(request.result); request.onerror = () => reject(request.error);
        request.onblocked = () => reject(new Error("storage_blocked"));
      });
      this.db.onversionchange = () => { this.db.close(); this.persistent = false; this.emit(); };
    } catch { this.persistent = false; }
    await this.tx(async stores => {
      let instance = await req(stores.sync_meta.get("instance"));
      if (!instance) { instance = { id: "instance", generation: uuid(), device_id: uuid() }; stores.sync_meta.put(instance); }
      this.instance = instance;
    });
    this.namespace = this.instance.activeSubject ? accountNS(this.instance.activeSubject) : guestNS(this.instance.generation);
    this.subject = this.instance.activeSubject || null;
    await this.reload();
    await this.configure([], []);
    await this.finishBulk();
    this.loaded = true; this.emit();
    void this.identify();
    return this;
  }

  async tx(callback) {
    if (this.db && this.persistent) {
      const transaction = this.db.transaction(STORES, "readwrite");
      const done = new Promise((resolve, reject) => { transaction.oncomplete = resolve; transaction.onabort = () => reject(transaction.error); transaction.onerror = () => {}; });
      try {
        const result = await callback(Object.fromEntries(STORES.map(name => [name, transaction.objectStore(name)])));
        await done; return result;
      } catch (error) {
        try { transaction.abort(); } catch { /* already aborted */ }
        await done.catch(() => {});
        this.persistent = false; this.error = "storage_unavailable";
      }
    }
    // Session fallback is explicit in the UI and never reported/uploaded as durable.
    const draft = structuredClone(this.data);
    const request = result => {
      const stub = {}; queueMicrotask(() => { stub.result = result; stub.onsuccess?.(); }); return stub;
    };
    const stores = Object.fromEntries(STORES.map(name => [name, {
      get: id => request(draft[name].find(row => row.id === id)),
      getAll: () => request(draft[name]),
      put: row => { draft[name] = draft[name].filter(value => value.id !== row.id); draft[name].push(structuredClone(row)); },
      delete: id => { draft[name] = draft[name].filter(row => row.id !== id); },
    }]));
    const result = await callback(stores); this.data = draft; return result;
  }

  async reload() {
    if (this.db && this.persistent) {
      const transaction = this.db.transaction(STORES, "readonly");
      const values = await Promise.all(STORES.map(name => req(transaction.objectStore(name).getAll()))).catch(() => null);
      if (values) this.data = Object.fromEntries(STORES.map((name, index) => [name, values[index]]));
      else { this.persistent = false; this.error = "storage_unavailable"; }
    }
    this.instance = this.data.sync_meta.find(row => row.id === "instance") || this.instance;
    this.emit();
  }

  emit() {
    this.reads = new Set(this.data.read_state.filter(row => row.namespace === this.namespace).map(row => key(this.namespace, row.feed_id, row.guid)));
    this.overlay = new Set(this.data.bulk_pending.filter(row => row.namespace === this.namespace).flatMap(row => row.keys.map(item => key(this.namespace, item.feed_id, item.guid))));
    for (const listener of this.listeners) listener();
    clearTimeout(this.bulkTimer);
    const remaining = this.pending ? this.remaining(this.pending) : 0;
    if (this.pending) this.bulkTimer = setTimeout(() => void this.finishBulk(), Math.max(1, remaining));
  }
  subscribe(listener) { this.listeners.add(listener); return () => this.listeners.delete(listener); }
  get pending() { return this.data.bulk_pending.find(row => row.namespace === this.namespace); }
  remaining(batch) {
    if (!this.monotonic.has(batch.id)) this.monotonic.set(batch.id, performance.now() + Math.min(6000, Math.max(0, batch.deadline_wall - Date.now())));
    return Math.max(0, this.monotonic.get(batch.id) - performance.now());
  }
  get automaticPaused() { return !this.loaded || !!this.pending || !!this.pendingSubject; }
  get mode() { return mode; }
  setMode(value) {
    mode = MODES.includes(value) ? value : "open";
    try { localStorage.setItem(PREFERENCES, JSON.stringify({ read_mode: mode })); }
    catch { this.persistent = false; }
    this.emit();
  }
  isRead(entry) {
    const { feed_id, guid } = entryIdentity(entry), id = key(this.namespace, feed_id, guid);
    if (this.reads?.has(id) || this.overlay?.has(id)) return true;
    if (!this.persistent && !this.subject) {
      try { return localStorage.getItem(entry.readKey) === "1"; } catch { /* unavailable */ }
    }
    return false;
  }
  async changed() {
    await this.reload();
    this.channel?.postMessage({ type: "changed" });
    try { localStorage.setItem("rss-reader:read:wake", uuid()); } catch { /* BroadcastChannel may still work */ }
    this.schedule();
  }
  mutate(callback) {
    const next = this.serial.then(callback);
    this.serial = next.catch(() => {}); return next;
  }
  async insert(stores, namespace, item, reason, guestId = null) {
    if (!item.guid) return;
    const id = key(namespace, item.feed_id, item.guid);
    if (!await req(stores.read_state.get(id))) {
      stores.read_state.put({ ...item, id, namespace });
      if (namespace.includes("/user/")) stores.outbox.put({ id, namespace, feed_id: item.feed_id, guid: item.guid, op_id: uuid(),
        reason, guestId, status: "pending", attempt: 0, next_retry: 0, created: Date.now() });
    }
  }
  mark(entry, reason = "open") {
    const namespace = this.namespace;
    return this.mutate(async () => {
      await this.ready;
      if (this.pendingSubject) return;
      await this.tx(stores => this.insert(stores, namespace || this.namespace, entryIdentity(entry), reason));
      await this.changed();
    });
  }
  bulk(entries) {
    const namespace = this.namespace;
    const keys = [...new Map(entries.filter(item => !this.isRead(item) && item.guid).map(item => [item.key, entryIdentity(item)])).values()];
    return this.mutate(async () => {
      if (!keys.length || this.pendingSubject || namespace !== this.namespace) return;
      await this.ready; await this.finishBulk(true);
      if (this.pendingSubject || namespace !== this.namespace) return;
      const batch = { id: uuid(), namespace, keys, created_wall: Date.now(), deadline_wall: Date.now() + 6000 };
      this.monotonic.set(batch.id, performance.now() + 6000);
      await this.tx(async stores => {
        // Another tab may have started a batch while this one was being prepared.
        for (const previous of await req(stores.bulk_pending.getAll())) if (previous.namespace === namespace) {
          for (const item of previous.keys) await this.insert(stores, namespace, item, "bulk");
          stores.bulk_pending.delete(previous.id);
        }
        stores.bulk_pending.put(batch);
      });
      await this.changed(); return batch;
    });
  }
  async finishBulk(force = false) {
    const namespace = this.namespace;
    await this.tx(async stores => {
      for (const batch of await req(stores.bulk_pending.getAll())) {
        if (batch.namespace !== namespace || (!force && this.remaining(batch) > 0)) continue;
        for (const item of batch.keys) await this.insert(stores, batch.namespace, item, "bulk");
        stores.bulk_pending.delete(batch.id);
      }
    });
    await this.changed();
  }
  undo() {
    const batch = this.pending;
    return this.mutate(async () => {
      if (!batch) return;
      if (this.remaining(batch) <= 0) return this.finishBulk();
      await this.tx(async stores => {
        const current = await req(stores.bulk_pending.get(batch.id));
        if (current && this.remaining(current) > 0) stores.bulk_pending.delete(batch.id);
      });
      await this.changed();
    });
  }
  async beforeLogin() {
    await this.ready;
    while (this.pending) {
      await new Promise(resolve => setTimeout(resolve, Math.min(200, this.remaining(this.pending) + 1)));
      if (this.pending && this.remaining(this.pending) <= 0) await this.finishBulk();
    }
  }

  async configure(entries, feeds = this.feeds) {
    this.entries = entries; this.feeds = new Set(feeds);
    const legacy = [];
    try { for (const raw of Object.keys(localStorage)) if (raw.startsWith(LEGACY_PREFIX) && localStorage.getItem(raw) === "1") legacy.push(raw); }
    catch { /* Migration stays available if storage becomes readable later. */ }
    await this.tx(async stores => {
      const instance = await req(stores.sync_meta.get("instance")) || this.instance;
      if (!instance) return;
      for (const raw of legacy) {
        const checkpoint = await req(stores.legacy.get(raw));
        if (checkpoint?.resolved) continue;
        const encoded = raw.slice(LEGACY_PREFIX.length), colon = encoded.indexOf(":");
        let feed_id, identity;
        try {
          if (colon < 1) throw new Error();
          feed_id = decodeURIComponent(encoded.slice(0, colon)); identity = decodeURIComponent(encoded.slice(colon + 1));
        } catch { stores.legacy.put({ id: raw, resolved: false, malformed: true }); continue; }
        const namespace = checkpoint?.namespace || guestNS(instance.generation);
        const candidates = entries.filter(item => item.workflowId === feed_id);
        const exact = candidates.find(item => item.guid === identity);
        let guid = exact?.guid;
        if (!guid && this.feeds.has(feed_id) && /^urn:rss-pipeline:[a-fA-F0-9]{64}$/.test(identity)) guid = identity;
        if (!guid) {
          const matches = candidates.filter(item => item.link === identity || item.title + ":" + (item.published || "") === identity);
          if (matches.length === 1) guid = matches[0].guid;
        }
        if (guid) await this.insert(stores, namespace, { feed_id, guid }, "guest_import");
        stores.legacy.put({ id: raw, namespace, feed_id, identity, resolved: !!guid });
      }
    });
    await this.changed();
  }

  get meta() { return this.data.sync_meta.find(row => row.id === accountNS(this.pendingSubject || this.subject)) || {}; }
  get guests() { return this.data.read_state.filter(row => row.namespace.includes("/guest/") && !row.claimedBy && (!row.reservedBy || row.reservedBy === (this.pendingSubject || this.subject))); }
  status() {
    const operations = this.data.outbox.filter(row => row.namespace === accountNS(this.pendingSubject || this.subject));
    return { mode, persistent: this.persistent, count: this.reads?.size || 0, pending: operations.filter(row => row.status !== "failed").length,
      failed: operations.filter(row => row.status === "failed").length, failures: operations.filter(row => row.status === "failed").map(row => row.code),
      guests: this.guests.length, unresolved: this.data.legacy.filter(row => !row.resolved).length,
      legacyUpdated: !!this.legacyUpdated,
      lastSuccess: this.meta.lastSuccess, error: this.error, busy: this.running, mergeRequired: !!this.pendingSubject,
      identity: this.subject || this.pendingSubject ? IdentityAdapter.current().status : "anonymous", offline: navigator.onLine === false,
      expired: !!this.subject && IdentityAdapter.current().status !== "authenticated" };
  }
  async activate(subject) {
    await this.tx(async stores => {
      const instance = await req(stores.sync_meta.get("instance"));
      stores.sync_meta.put({ ...instance, activeSubject: subject });
    });
    this.namespace = accountNS(subject); this.subject = subject; this.pendingSubject = null;
    await this.changed();
  }
  async identify() {
    const identity = IdentityAdapter.current();
    if (!identity.session && identity.status === "anonymous") return;
    if (identity.status === "expired") { this.epoch++; this.error = "session_expired"; this.emit(); return; }
    if (identity.status !== "authenticated") {
      // A missing cookie on cold start is expiration, not permission to copy or
      // discard a cached account. Only explicit logout creates a new guest.
      if (this.subject && !identity.explicitLogout) { this.error = "session_expired"; this.emit(); return; }
      if (!this.subject && !this.pendingSubject) return;
      await this.leaveBulk();
      this.epoch++; this.subject = null; this.pendingSubject = null; this.error = "";
      await this.tx(async stores => {
        const instance = await req(stores.sync_meta.get("instance"));
        if (instance.activeSubject) { instance.generation = uuid(); delete instance.activeSubject; stores.sync_meta.put(instance); }
        this.namespace = guestNS(instance.generation);
      });
      await this.changed(); return;
    }
    if (this.subject === identity.subject && !this.pendingSubject) { this.wake(); return; }
    if (this.deferredSubject === identity.subject || this.identifying === identity.subject) return;
    await this.leaveBulk();
    const epoch = ++this.epoch, subject = identity.subject, namespace = accountNS(subject);
    this.identifying = subject;
    if (this.subject && this.subject !== subject) { this.namespace = guestNS(this.instance.generation); this.subject = null; }
    this.pendingSubject = subject; this.error = ""; this.emit();
    try {
      await this.pull(subject, epoch);
      if (epoch !== this.epoch) return;
      const meta = this.data.sync_meta.find(row => row.id === namespace);
      if (!this.guests.some(guest => !meta?.choices?.includes(guest.namespace))) await this.activate(subject);
      else { this.emit(); window.dispatchEvent(new Event("reader:mergeavailable")); }
    } catch (error) {
      this.error = error.code || "network"; this.emit();
      if (error.status === 401) expire();
      else if (error.code === "identity_context_changed") void refreshIdentity().catch(() => {});
      else if (epoch === this.epoch) { clearTimeout(this.identifyTimer); this.identifyTimer = setTimeout(() => void this.identify(), 2000); }
    } finally { if (this.identifying === subject) this.identifying = null; }
  }
  async leaveBulk() {
    const namespace = this.namespace;
    await this.tx(async stores => {
      for (const batch of await req(stores.bulk_pending.getAll())) if (batch.namespace === namespace) {
        if (this.remaining(batch) <= 0) for (const item of batch.keys) await this.insert(stores, namespace, item, "bulk");
        stores.bulk_pending.delete(batch.id);
      }
    });
  }
  async chooseMerge(merge) {
    const subject = this.pendingSubject || this.subject;
    if (!subject || IdentityAdapter.current().subject !== subject || IdentityAdapter.current().status !== "authenticated") return;
    const namespace = accountNS(subject);
    const guests = [...this.guests];
    await this.tx(async stores => {
      const meta = await req(stores.sync_meta.get(namespace)) || { id: namespace };
      if (merge) for (const guest of guests) {
        const current = await req(stores.read_state.get(guest.id));
        if (!current || current.claimedBy || (current.reservedBy && current.reservedBy !== subject)) continue;
        const id = key(namespace, guest.feed_id, guest.guid);
        if (await req(stores.read_state.get(id))) {
          const queued = await req(stores.outbox.get(id));
          if (!queued) stores.read_state.put({ ...current, claimedBy: subject });
          else { stores.read_state.put({ ...current, reservedBy: subject }); queued.guestIds = [...new Set([...(queued.guestIds || []), guest.id])]; stores.outbox.put(queued); }
        } else {
          await this.insert(stores, namespace, guest, "guest_import", guest.id);
          stores.read_state.put({ ...current, reservedBy: subject });
        }
      }
      stores.sync_meta.put({ ...meta, choices: [...new Set([...(meta.choices || []), ...guests.map(guest => guest.namespace)])],
        import_id: merge ? meta.import_id || uuid() : meta.import_id });
      const instance = await req(stores.sync_meta.get("instance"));
      stores.sync_meta.put({ ...instance, activeSubject: subject });
    });
    this.namespace = namespace; this.subject = subject; this.pendingSubject = null;
    await this.changed(); this.wake();
  }
  cancelMerge() {
    this.deferredSubject = this.pendingSubject;
    this.pendingSubject = null;
    this.namespace = guestNS(this.instance.generation); this.subject = null;
    this.emit();
  }

  async request(subject, path, options = {}) {
    const controller = new AbortController(), timeout = setTimeout(() => controller.abort(), 12000);
    try {
      const response = await fetch("/reader/api/read-state" + path, { ...options, credentials: "same-origin", cache: "no-store", signal: controller.signal,
        headers: { "X-Reader-Subject": subject, ...(options.body ? { "Content-Type": "application/json" } : {}) } });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        const retry = response.headers.get("Retry-After");
        throw Object.assign(new Error(data.detail || "同步暂不可用"), { status: response.status, code: data.code,
          op_id: data.op_id,
          retryAfter: retry ? Math.max(0, Number(retry) * 1000 || Date.parse(retry) - Date.now()) : 0 });
      }
      return data;
    } finally { clearTimeout(timeout); }
  }
  async pull(subject, epoch) {
    const namespace = accountNS(subject);
    let resets = 0;
    while (epoch === this.epoch) {
      const meta = this.data.sync_meta.find(row => row.id === namespace) || { id: namespace };
      let page;
      try { page = await this.request(subject, meta.cursor ? `?cursor=${encodeURIComponent(meta.cursor)}&limit=500` : "?limit=500"); }
      catch (error) {
        if (error.code === "cursor_reset_required" && resets++ === 0) {
          await this.tx(async stores => { const current = await req(stores.sync_meta.get(namespace)) || meta; delete current.cursor; stores.sync_meta.put(current); });
          await this.reload(); continue;
        }
        throw error;
      }
      await this.tx(async stores => {
        for (const item of page.reads) {
          const id = key(namespace, item.feed_id, item.guid);
          if (!await req(stores.read_state.get(id))) stores.read_state.put({ ...item, id, namespace });
        }
        const current = await req(stores.sync_meta.get(namespace)) || { id: namespace };
        if (current.cursor === meta.cursor) stores.sync_meta.put({ ...current, cursor: page.next_cursor, lastSuccess: Date.now() });
      });
      await this.changed();
      if (!page.has_more) return;
    }
  }
  wake(early = false) {
    if (early) this.early = true;
    this.schedule(0);
  }
  schedule(delay) {
    if (!this.loaded || !this.persistent || this.running || document.hidden || navigator.onLine === false) return;
    const identity = IdentityAdapter.current(), subject = identity.subject;
    if (identity.status !== "authenticated" || this.pendingSubject || subject !== this.subject) return;
    const ops = this.data.outbox.filter(row => row.namespace === this.namespace && row.status !== "failed");
    const now = Date.now(), meta = this.meta;
    if (delay === undefined) {
      const available = ops.filter(op => Math.max(op.next_retry || 0, op.leaseUntil || 0, op.retryFloor || 0) <= now);
      delay = available.length >= 100 ? 0 : ops.length ? Math.max(0, Math.min(...ops.map(op => Math.max(op.created + 1000, op.next_retry || 0, op.leaseUntil || 0, op.retryFloor || 0))) - now) : 30000;
    }
    if (meta.retryAt > now && !this.early) delay = Math.max(delay, meta.retryAt - now);
    if (meta.retryFloor > now) delay = Math.max(delay, meta.retryFloor - now);
    const at = now + delay;
    if (this.syncTimer && this.scheduledAt <= at) return;
    clearTimeout(this.syncTimer); this.scheduledAt = at;
    this.syncTimer = setTimeout(() => { this.syncTimer = null; void this.sync(); }, Math.min(2147483647, delay));
  }
  async sync() {
    if (this.running || !this.persistent || this.pendingSubject) return;
    const identity = IdentityAdapter.current(), subject = this.subject, namespace = this.namespace, epoch = this.epoch;
    if (identity.status !== "authenticated" || identity.subject !== subject || document.hidden || navigator.onLine === false) return;
    this.running = true; this.emit();
    let claimed = [];
    const early = this.early; this.early = false;
    try {
      if (this.meta.retryFloor > Date.now()) return;
      await this.pull(subject, epoch);
      if (epoch !== this.epoch) return;
      if (this.meta.retryFloor > Date.now()) return;
      await this.tx(async stores => {
        const rows = (await req(stores.outbox.getAll())).filter(row => row.namespace === namespace && row.status !== "failed")
          .sort((a, b) => a.created - b.created);
        for (const row of rows) {
          if (claimed.length >= (this.batchLimit || 100)) break;
          if (row.leaseUntil > Date.now() || row.retryFloor > Date.now() || (!early && row.next_retry > Date.now())) continue;
          const op = { ...row, status: "inflight", leaseOwner: this.owner, leaseUntil: Date.now() + 20000 };
          stores.outbox.put(op); claimed.push(op);
        }
      });
      if (claimed.length) {
        const operations = claimed.map(({ op_id, feed_id, guid, reason }) => ({ op_id, feed_id, guid, reason }));
        const reply = await this.request(subject, "/operations", { method: "POST", body: JSON.stringify({ device_id: this.instance.device_id, operations }) });
        await this.tx(async stores => {
          for (const op of claimed) {
            const ack = reply.results.find(result => result.op_id === op.op_id);
            const current = await req(stores.outbox.get(op.id));
            if (!current || current.op_id !== op.op_id) continue;
            if (["inserted", "already_read"].includes(ack?.status)) {
              stores.outbox.delete(op.id);
              for (const id of [current.guestId, ...(current.guestIds || [])].filter(Boolean)) {
                const guest = await req(stores.read_state.get(id));
                if (guest) stores.read_state.put({ ...guest, claimedBy: subject });
              }
            } else stores.outbox.put({ ...current, status: ack?.status === "rejected" ? "failed" : "pending", code: ack?.code || "missing_ack", leaseUntil: 0, next_retry: Date.now() + 1000 });
          }
        });
        await this.changed();
        await this.pull(subject, epoch);
      }
      if (epoch === this.epoch) this.error = "";
      await this.tx(async stores => {
        const meta = await req(stores.sync_meta.get(namespace)) || { id: namespace };
        stores.sync_meta.put({ ...meta, attempt: 0, retryAt: 0, retryFloor: 0 });
      });
    } catch (error) {
      const code = error.code || "network";
      if (epoch === this.epoch) this.error = code;
      const permanent = [400, 403].includes(error.status);
      if (error.status === 413) this.batchLimit = Math.max(1, Math.floor(claimed.length / 2));
      await this.tx(async stores => {
        const meta = await req(stores.sync_meta.get(namespace)) || { id: namespace };
        const attempt = (meta.attempt || 0) + 1;
        const wait = Math.max(error.retryAfter || 0, Math.min(60000, 1000 * 2 ** Math.min(attempt - 1, 6)) * (0.8 + Math.random() * 0.4));
        const retryAt = Date.now() + wait;
        stores.sync_meta.put({ ...meta, attempt, retryAt, retryFloor: error.status === 429 ? retryAt : 0 });
        for (const op of claimed) {
          const current = await req(stores.outbox.get(op.id));
          if (!current || current.op_id !== op.op_id || current.leaseOwner !== this.owner) continue;
          stores.outbox.put({ ...current, leaseUntil: 0, status: permanent || error.code === "op_id_payload_mismatch" && error.op_id === op.op_id || (error.status === 413 && claimed.length === 1) ? "failed" : "pending",
            code, attempt: current.attempt + 1, next_retry: retryAt, retryFloor: error.status === 429 ? retryAt : 0 });
        }
      });
      if (error.status === 401 && IdentityAdapter.current().subject === subject) expire();
      if (error.code === "identity_context_changed") { this.epoch++; void refreshIdentity().then(() => this.identify()).catch(() => {}); }
    } finally {
      this.running = false; await this.changed();
    }
  }
  async retry() {
    await this.tx(async stores => {
      for (const op of await req(stores.outbox.getAll())) if (op.namespace === this.namespace && op.code !== "op_id_payload_mismatch") stores.outbox.put({ ...op,
        // A rejected receipt is final; an explicit retry after fixing access is
        // a new operation. Unacknowledged network retries keep the original ID.
        op_id: op.status === "failed" ? uuid() : op.op_id, status: "pending", next_retry: 0 });
    });
    await this.changed();
    if (this.pendingSubject) await this.identify();
    else this.wake(true);
  }
}

export const readState = new ReadState();
