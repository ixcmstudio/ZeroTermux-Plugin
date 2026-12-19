'use strict';
// ZeroTermux protocol 3 SDK for Node.js (built-in modules only).
//
// One file on purpose: copy it into a plugin package and require it. It speaks
// JSON-RPC 2.0 over stdin/stdout, one message per line: handshake, requests and
// notifications both ways, cancellation, the host API with capability
// pre-checks, and region interception as a resident program (hook/invoke) or a
// one-shot script (intercept/before and intercept/after). Never write to stdout
// yourself, it is the protocol channel: log with zt.host.log or use stderr.
//
//   const { Plugin } = require('./zerotermux');
//   const zt = new Plugin();
//   zt.method('action/run', async (params, ctx) => ({ message: 'Done' }));
//   zt.run();

const readline = require('node:readline');

const PROTOCOL = 3;
const MAX_LINE_BYTES = 1 << 20;
const CODES = {
  PARSE_ERROR: -32700, INVALID_REQUEST: -32600, METHOD_NOT_FOUND: -32601,
  INVALID_PARAMS: -32602, INTERNAL_ERROR: -32603, REQUEST_CANCELLED: -32800,
  CAPABILITY_NOT_GRANTED: -32001, NOT_DECLARED: -32002, NOT_AVAILABLE: -32003,
  NOT_FOUND: -32004, DENIED: -32005, BUSY: -32006, TOO_LARGE: -32007,
  INVALID_STATE: -32008, TIMEOUT: -32009, SUSPENDED: -32010,
  CHAIN_CANCELLED: -32011, CHAIN_FAILED: -32012, PLUGIN_FAILED: -32050,
};

// Host API method -> guarding capability (doc 4.2). Protocol methods have none.
const CAPABILITY_FOR = {
  'environment/get': 'read-environments', 'environment/list': 'read-environments',
  'session/get': 'read-sessions', 'session/list': 'read-sessions',
  'phone/notify': 'notify', 'phone/readClipboard': 'clipboard',
  'phone/writeClipboard': 'clipboard', 'phone/share': 'share', 'phone/open': 'open',
  'phone/pickFile': 'pick-file', 'phone/saveFile': 'save-file', 'phone/vibrate': 'vibrate',
  'secret/get': 'secrets', 'storage/get': 'storage', 'storage/set': 'storage',
  'storage/delete': 'storage', 'storage/list': 'storage', 'plugin/call': 'plugin-calls',
};
const EVENT_CAPABILITY = { 'environment.state': 'read-environments', 'session.list': 'read-sessions' };
// Calls whose process keeps running after the answer in once mode (doc 3.8).
const RESIDENT_METHODS = ['runtime/start', 'service/start', 'status/start', 'ui/load'];

class RpcError extends Error {
  constructor(code, message, data) {
    super(`${message} (${code})`);
    this.name = 'RpcError';
    this.code = code;
    this.rpcMessage = message;
    this.data = data;
  }
}

/** Fails the call with one sentence for the user (error -32050), in zt.locale. */
class PluginFailed extends Error {
  constructor(message) {
    super(message);
    this.name = 'PluginFailed';
  }
}

/** The host cancelled the call; the SDK answers -32800. */
class Cancelled extends Error {
  constructor() {
    super('cancelled');
    this.name = 'Cancelled';
  }
}

/** A host API method was used without its capability in the manifest. */
class CapabilityError extends Error {
  constructor(message) {
    super(message);
    this.name = 'CapabilityError';
  }
}

/** Lets the rest of the chain run; args (a full object) replaces its input, before next only. */
function proceed(args) {
  return args === undefined ? { outcome: 'proceed' } : { outcome: 'proceed', args };
}
/** Gives the result: modifies it after next, replaces the call without it. */
function returnValue(value) {
  return { outcome: 'return', value };
}
/** Cancels the call; reason is one sentence for the user, 1-200 characters. */
function cancel(reason) {
  return reason === undefined ? { outcome: 'cancel' } : { outcome: 'cancel', reason };
}

/** Thrown from next() in the before stage of a one-shot script. */
class Suspend {
  constructor(args) {
    this.args = args;
  }
}

function sameJson(a, b) {
  return JSON.stringify(a) === JSON.stringify(b);
}

function withScope(params, scope) {
  return scope === undefined ? params : { ...params, scope };
}

class HostApi {
  constructor(plugin, ctx) {
    this.plugin = plugin;
    this.ctx = ctx;
  }
  /** Sends any request to the host and resolves with its result. */
  call(method, params = {}) { return this.plugin._request(method, params, this.ctx); }
  async environmentGet() { return this.call('environment/get'); }
  async environmentList() { return (await this.call('environment/list')).environments; }
  async sessionGet(session) { return this.call('session/get', { session }); }
  async sessionList() { return (await this.call('session/list')).sessions; }
  async notify(title, body, id) { return this.call('phone/notify', id === undefined ? { title, body } : { title, body, id }); }
  async readClipboard() { return (await this.call('phone/readClipboard')).text; }
  async writeClipboard(text) { await this.call('phone/writeClipboard', { text }); }
  async share({ text, path, title }) {
    await this.call('phone/share', text !== undefined ? { text } : (title === undefined ? { path } : { path, title }));
  }
  async open(uri) { return (await this.call('phone/open', { uri })).opened; }
  /** Resolves {path, name}, or null when the user cancelled. */
  async pickFile() {
    const res = await this.call('phone/pickFile');
    return res.cancelled ? null : res;
  }
  async saveFile(path, name, mimeType) {
    const params = { path };
    if (name !== undefined) params.name = name;
    if (mimeType !== undefined) params.mimeType = mimeType;
    return this.call('phone/saveFile', params);
  }
  async vibrate(ms) { await this.call('phone/vibrate', { ms }); }
  async secret(name) { return (await this.call('secret/get', { name })).value; }
  async storageGet(key, fallback = null, scope) {
    const res = await this.call('storage/get', withScope({ key }, scope));
    return res.exists === false ? fallback : res.value;
  }
  async storageSet(key, value, scope) { await this.call('storage/set', withScope({ key, value }, scope)); }
  async storageDelete(key, scope) { return (await this.call('storage/delete', withScope({ key }, scope))).deleted; }
  async storageList(prefix, scope) {
    return (await this.call('storage/list', withScope(prefix === undefined ? {} : { prefix }, scope))).keys;
  }
  async pluginCall(plugin, operation, args) {
    const params = { plugin, operation };
    if (args !== undefined) params.args = args;
    return (await this.call('plugin/call', params)).result;
  }
  uiUpdate(view, fields = {}) { return this.call('ui/update', { ...fields, view }); }
  surfaceUpdate(region, value, scope) {
    return this.call('surface/update', scope === undefined ? { region, value } : { region, value, scope });
  }
  async regionRegister(region, behaviors, sessions) {
    const params = { region, behaviors: [...behaviors] };
    if (sessions !== undefined) params.sessions = [...sessions];
    return (await this.call('region/register', params)).status;
  }
  async regionUnregister(region) { return (await this.call('region/unregister', { region })).removed; }
  subscribe(...events) { return this.call('event/subscribe', { events }); }
  async unsubscribe(...events) { await this.call('event/unsubscribe', { events }); }
  log(level, message, data) {
    this.plugin._notify('log/write', data === undefined ? { level, message } : { level, message, data });
  }
}

/** What a handler knows about the call it serves. */
class Context {
  constructor(plugin, id, method, params) {
    this.plugin = plugin;
    this.id = id;
    this.method = method;
    this.params = params;
    this.deadlineMs = params.deadlineMs;
    this.phase = params.phase;
    this.cancelled = false;
    this.host = new HostApi(plugin, this);
    this._onCancel = new Set();
  }
  /** The initialize params: host, plugin, environment, capabilities, limits. */
  get initialize() { return this.plugin.init; }
  /** Throws Cancelled when the host has cancelled this call. */
  checkCancelled() { if (this.cancelled) throw new Cancelled(); }
  /** Progress from 0 to 1, or null for indeterminate. */
  progress(value) { this.plugin._notify('run/progress', { for: this.id, value }); }
  status(text) { this.plugin._notify('run/status', { for: this.id, text }); }
  /** Asks the app to open an address once the user confirms. */
  open(uri) { this.plugin._notify('run/open', { for: this.id, uri }); }
}

class Plugin {
  constructor({ stdin = process.stdin, stdout = process.stdout, env = process.env } = {}) {
    this.stdin = stdin;
    this.stdout = stdout;
    this.env = env;
    this.mode = env.ZT_MODE || 'program';
    this.init = {};
    this.host = new HostApi(this, null);
    this.suspended = new Set();
    this._methods = new Map();
    this._resident = new Set(RESIDENT_METHODS);
    this._intercepts = new Map();
    this._notificationRegions = new Map();
    this._notifications = new Map();
    this._events = [];
    this._shutdownHooks = [];
    this._pending = new Map();
    this._nextId = 0;
    this._inflight = new Map();
    this._chain = Promise.resolve();
    this._serving = new Set();
    this._closed = false;
  }

  get capabilities() { return this.init.capabilities || []; }
  get locale() { return (this.init.host && this.init.host.locale) || this.env.ZT_LOCALE || 'en'; }

  /** Handler for a contribution call such as action/run: fn(params, ctx) resolves the result object. */
  method(name, fn, { resident = false } = {}) {
    this._methods.set(name, fn);
    if (resident) this._resident.add(name);
    return this;
  }

  /**
   * Wraps a region the same way in both process forms. fn(args, next, ctx): call
   * next() or next(newArgs) to run the rest of the chain and get its result;
   * return undefined, proceed(), returnValue() or cancel(). A resident program
   * runs it on hook/invoke. A one-shot script runs it once per stage: before
   * next the stage ends and the chain runs; in the after stage the function runs
   * again from the top with next resolving the real result, so code before next
   * must be safe to repeat. Pass {before, after} instead of fn to split it:
   * before(args, ctx), after(args, result, ctx).
   * options.behaviors limits what a program registers (default: all the manifest
   * allows); options.sessions restricts it to those session ids.
   */
  intercept(region, fn, options = {}) {
    this._intercepts.set(region, { fn, options });
    return this;
  }

  /** Notification region: fn(args, result, ctx). It cannot change anything. */
  notification(region, fn) {
    this._notificationRegions.set(region, fn);
    return this;
  }

  /** Any host notification (for example ui/closed): fn(params), called in order. */
  onNotification(method, fn) {
    if (!this._notifications.has(method)) this._notifications.set(method, []);
    this._notifications.get(method).push(fn);
    return this;
  }

  /** One event of event/notify: fn(data). Subscribed at the handshake. */
  onEvent(event, fn) {
    this._events.push(event);
    return this.onNotification('event/notify', (p) => (p.event === event ? fn(p.data) : undefined));
  }

  /** stream/chunk of a region: fn(session, seq, Buffer). */
  onStream(region, fn) {
    return this.onNotification('stream/chunk', (p) => (
      p.region === region ? fn(p.session, p.seq, Buffer.from(p.bytes || '', 'base64')) : undefined));
  }

  /** Cleanup run when the host sends shutdown. */
  onShutdown(fn) {
    this._shutdownHooks.push(fn);
    return this;
  }

  // ---- transport ----------------------------------------------------

  _send(message) {
    const line = JSON.stringify({ jsonrpc: '2.0', ...message });
    if (Buffer.byteLength(line) > MAX_LINE_BYTES) throw new RpcError(CODES.TOO_LARGE, 'message exceeds the 1 MiB line limit');
    this.stdout.write(`${line}\n`);
  }

  _notify(method, params) {
    this._send(params === undefined ? { method } : { method, params });
  }

  _request(method, params, ctx) {
    try {
      this._checkCapability(method, params);
    } catch (err) {
      return Promise.reject(err);
    }
    const id = ++this._nextId;
    return new Promise((resolve, reject) => {
      const entry = { resolve, reject, method };
      this._pending.set(id, entry);
      if (ctx && method !== 'hook/next') {
        // The host ignores a cancel of hook/next (doc 2.5): keep waiting there.
        const cancelNow = () => {
          if (!this._pending.delete(id)) return;
          this._notify('$/cancel', { id });
          reject(new Cancelled());
        };
        ctx._onCancel.add(cancelNow);
        entry.cleanup = () => ctx._onCancel.delete(cancelNow);
        if (ctx.cancelled) return cancelNow();
      }
      try {
        this._send({ id, method, params });
      } catch (err) {
        this._pending.delete(id);
        reject(err);
      }
    });
  }

  _checkCapability(method, params) {
    if (!this.init.capabilities) return;
    if (method === 'event/subscribe') {
      for (const event of params.events || []) {
        const cap = EVENT_CAPABILITY[event];
        if (cap && !this.capabilities.includes(cap)) throw new CapabilityError(`event ${event} needs capability ${cap} in plugin.json`);
      }
    }
    const needed = CAPABILITY_FOR[method];
    if (needed && !this.capabilities.includes(needed)) throw new CapabilityError(`${method} needs capability ${needed} in plugin.json`);
  }

  // ---- main loop ----------------------------------------------------

  /** Serves the host until it sends exit or closes stdin. Resolves the exit code. */
  run() {
    return new Promise((resolve) => {
      this._finish = resolve;
      const rl = readline.createInterface({ input: this.stdin, crlfDelay: Infinity });
      this._rl = rl;
      rl.on('line', (line) => this._onLine(line));
      rl.on('close', () => this._close(true));
    });
  }

  // wait: let answers already under way finish (closed stdin is a polite exit, doc 2.9);
  // an explicit exit does not wait because the host kills the tree soon after.
  _close(wait = false) {
    if (this._closed) return;
    this._closed = true;
    // Release stdin so a one-shot process can end once its answer is written.
    if (this._rl) this._rl.close();
    if (typeof this.stdin.pause === 'function') this.stdin.pause();
    for (const [, entry] of this._pending) entry.reject(new RpcError(CODES.INTERNAL_ERROR, 'host closed the channel'));
    this._pending.clear();
    // Let queued notification handlers and answers finish before the process ends.
    const serving = wait ? Promise.allSettled([...this._serving]) : Promise.resolve();
    serving.then(() => this._chain).then(() => this._finish(0));
  }

  _onLine(raw) {
    const line = raw.trim();
    if (!line) return;
    if (Buffer.byteLength(line) > MAX_LINE_BYTES) {
      this._send({ id: null, error: { code: CODES.INVALID_REQUEST, message: 'line too long' } });
      return;
    }
    let msg;
    try {
      msg = JSON.parse(line);
    } catch {
      this._send({ id: null, error: { code: CODES.PARSE_ERROR, message: 'not JSON' } });
      return;
    }
    if (msg === null || typeof msg !== 'object' || Array.isArray(msg) || msg.jsonrpc !== '2.0') {
      this._send({ id: null, error: { code: CODES.INVALID_REQUEST, message: 'not JSON-RPC 2.0' } });
      return;
    }
    if (msg.method === undefined) {
      const entry = this._pending.get(msg.id);
      if (!entry) return;
      this._pending.delete(msg.id);
      if (entry.cleanup) entry.cleanup();
      if (msg.error) entry.reject(new RpcError(msg.error.code, msg.error.message, msg.error.data));
      else entry.resolve(msg.result);
    } else if (msg.id !== undefined) {
      this._onRequest(msg);
    } else {
      this._onNotification(msg.method, msg.params || {});
    }
  }

  _respond(id, result, error) {
    if (error) this._send({ id, error });
    else this._send({ id, result: result === undefined ? null : result });
  }

  _onNotification(method, params) {
    if (method === '$/cancel') {
      const ctx = this._inflight.get(params.id);
      if (ctx) {
        ctx.cancelled = true;
        for (const fn of [...ctx._onCancel]) fn();
      }
      return;
    }
    if (method === 'exit') {
      this._close();
      return;
    }
    if (method === 'host/changed') this.init.host = { ...(this.init.host || {}), ...params };
    else if (method === 'region/suspended') this.suspended.add(params.region);
    else if (method === 'region/resumed') this.suspended.delete(params.region);
    else if (method === 'region/notify') {
      const fn = this._notificationRegions.get(params.region);
      if (fn) this._queue(() => fn(params.args, params.result));
    }
    for (const fn of this._notifications.get(method) || []) this._queue(() => fn(params));
  }

  // Notification handlers run one at a time, in arrival order.
  _queue(job) {
    this._chain = this._chain.then(job).catch((err) => {
      process.stderr.write(`zerotermux: notification handler failed: ${err && err.stack || err}\n`);
    });
  }

  _onRequest(msg) {
    const { id, method } = msg;
    const params = msg.params === undefined ? {} : msg.params;
    if (params === null || typeof params !== 'object' || Array.isArray(params)) {
      this._respond(id, undefined, { code: CODES.INVALID_PARAMS, message: 'params must be an object' });
    } else if (method === 'initialize') {
      this._handleInitialize(id, params);
    } else if (method === 'shutdown') {
      this._queue(async () => {
        for (const hook of this._shutdownHooks) await hook();
        this._respond(id, null);
      });
    } else {
      const ctx = new Context(this, id, method, params);
      this._inflight.set(id, ctx);
      const job = this._serve(ctx).finally(() => this._serving.delete(job));
      this._serving.add(job);
    }
  }

  _handleInitialize(id, params) {
    if (params.protocol !== PROTOCOL) {
      this._respond(id, undefined, { code: CODES.INVALID_PARAMS, message: 'protocol 3 required' });
      return;
    }
    this.init = params;
    this.mode = params.mode || this.mode;
    const result = { protocol: PROTOCOL, client: { name: 'zt-node', version: '0.1.0' } };
    if (this.mode === 'program') {
      const registrations = this._registrations(params);
      if (registrations.length) result.registrations = registrations;
      if (this._events.length) result.subscriptions = [...new Set(this._events)].sort();
    }
    this._respond(id, result);
  }

  _registrations(params) {
    const may = new Map((params.declarations || []).map((d) => [d.region, d.may || []]));
    const regs = [];
    for (const [region, { options }] of this._intercepts) {
      const reg = { region, behaviors: [...(options.behaviors || may.get(region) || [])] };
      if (options.sessions) reg.sessions = [...options.sessions];
      regs.push(reg);
    }
    for (const region of this._notificationRegions.keys()) regs.push({ region, behaviors: ['observe'] });
    return regs;
  }

  async _serve(ctx) {
    try {
      const result = await this._invoke(ctx);
      ctx.checkCancelled();
      this._respond(ctx.id, result);
    } catch (err) {
      this._respondError(ctx.id, err);
    } finally {
      this._inflight.delete(ctx.id);
      if (this.mode === 'once' && !this._resident.has(ctx.method)) this._queue(() => this._close());
    }
  }

  _respondError(id, err) {
    if (err instanceof Cancelled) this._respond(id, undefined, { code: CODES.REQUEST_CANCELLED, message: 'cancelled' });
    else if (err instanceof PluginFailed) this._respond(id, undefined, { code: CODES.PLUGIN_FAILED, message: err.message });
    else if (err instanceof RpcError) {
      const error = { code: err.code, message: err.rpcMessage };
      if (err.data !== undefined) error.data = err.data;
      this._respond(id, undefined, error);
    } else {
      process.stderr.write(`${err && err.stack || err}\n`);
      this._respond(id, undefined, { code: CODES.INTERNAL_ERROR, message: `${err && err.name}: ${err && err.message}` });
    }
  }

  async _invoke(ctx) {
    if (ctx.method === 'hook/invoke') return this._hookInvoke(ctx);
    if (ctx.method === 'intercept/before') return this._stage(ctx, 'before');
    if (ctx.method === 'intercept/after') return this._stage(ctx, 'after');
    const fn = this._methods.get(ctx.method);
    if (!fn) throw new RpcError(CODES.METHOD_NOT_FOUND, `method not found: ${ctx.method}`);
    const out = await fn(ctx.params, ctx);
    return out === undefined ? {} : out;
  }

  // ---- interception -------------------------------------------------

  static _outcome(out, called) {
    if (out === undefined || out === null) return { outcome: 'proceed' };
    if (typeof out === 'object' && typeof out.outcome === 'string') {
      if (called && out.outcome === 'proceed' && 'args' in out) {
        throw new Error('proceed(args) after next(): arguments only change before the chain runs');
      }
      return out;
    }
    throw new TypeError('an intercept handler returns undefined, proceed(), returnValue() or cancel()');
  }

  async _hookInvoke(ctx) {
    const p = ctx.params;
    const entry = this._intercepts.get(p.region);
    if (!entry || typeof entry.fn !== 'function') throw new RpcError(CODES.METHOD_NOT_FOUND, `no handler for ${p.region}`);
    let called = false;
    const next = async (args) => {
      called = true;
      const body = args === undefined ? { invocation: p.invocation } : { invocation: p.invocation, args };
      return (await ctx.host.call('hook/next', body)).result;
    };
    const out = await entry.fn(p.args, next, ctx);
    return Plugin._outcome(out, called);
  }

  async _stage(ctx, stage) {
    const p = ctx.params;
    if (stage === 'after' && this._notificationRegions.has(p.region)) {
      await this._notificationRegions.get(p.region)(p.args, p.result, ctx);
      return { outcome: 'proceed' };
    }
    const entry = this._intercepts.get(p.region);
    if (!entry) throw new RpcError(CODES.METHOD_NOT_FOUND, `no handler for ${p.region}`);
    const original = structuredClone(p.args); // the handler may edit its copy in place
    let out;
    if (typeof entry.fn === 'object' && entry.fn !== null) { // {before, after}
      const split = entry.fn[stage];
      if (!split) return { outcome: 'proceed' };
      out = stage === 'before' ? await split(p.args, ctx) : await split(p.args, p.result, ctx);
      return Plugin._stageOutcome(out, stage, stage === 'after');
    }
    const next = stage === 'before'
      ? async (args) => { throw new Suspend(args); }
      : async () => {
        if (p.error) throw new RpcError(CODES.CHAIN_FAILED, (p.error && p.error.message) || 'host failed');
        return p.result;
      };
    try {
      out = await entry.fn(structuredClone(original), next, ctx);
    } catch (err) {
      if (err instanceof Suspend) {
        return err.args !== undefined && !sameJson(err.args, original)
          ? { outcome: 'proceed', args: err.args } : { outcome: 'proceed' };
      }
      throw err;
    }
    return Plugin._stageOutcome(out, stage, stage === 'after');
  }

  static _stageOutcome(out, stage, called) {
    const res = Plugin._outcome(out, called);
    if (stage === 'after' && res.outcome === 'cancel') throw new Error('an after stage cannot cancel; use the before stage');
    return res;
  }
}

module.exports = {
  Plugin, Context, HostApi, PluginFailed, RpcError, Cancelled, CapabilityError,
  proceed, returnValue, cancel, CODES, CAPABILITY_FOR, PROTOCOL,
};
