'use strict';
// SDK tests that need no host: scripted stdin, captured stdout. Run: node --test sdk/node/test/
const test = require('node:test');
const assert = require('node:assert');
const { PassThrough } = require('node:stream');
const { Plugin, PluginFailed, CapabilityError, cancel, returnValue } = require('../zerotermux');

const INIT = {
  jsonrpc: '2.0', id: 1, method: 'initialize',
  params: {
    protocol: 3, mode: 'once', capabilities: ['storage'],
    declarations: [{ region: 'session.open@1', may: ['observe', 'modify-args'] }], host: { locale: 'en' },
  },
};
const call = (id, method, params) => ({ jsonrpc: '2.0', id, method, params });

async function drive(setup, lines, mode = 'once') {
  const stdin = new PassThrough();
  const stdout = new PassThrough();
  const chunks = [];
  stdout.on('data', (c) => chunks.push(c));
  const zt = new Plugin({ stdin, stdout, env: { ZT_MODE: mode } });
  setup(zt);
  const done = zt.run();
  for (const l of lines) stdin.write(`${typeof l === 'string' ? l : JSON.stringify(l)}\n`);
  stdin.end();
  const code = await done;
  stdout.end();
  return { code, msgs: Buffer.concat(chunks).toString().split('\n').filter(Boolean).map((l) => JSON.parse(l)) };
}

test('once call answers and ends', async () => {
  const { code, msgs } = await drive((zt) => zt.method('action/run', async (p, ctx) => {
    ctx.status('hi');
    return { message: p.x };
  }), [INIT, call(2, 'action/run', { x: 'ok' })]);
  assert.strictEqual(code, 0);
  assert.strictEqual(msgs[0].result.protocol, 3);
  assert.deepStrictEqual(msgs[1].params, { for: 2, text: 'hi' });
  assert.deepStrictEqual(msgs[2].result, { message: 'ok' });
});

test('PluginFailed is error -32050', async () => {
  const { msgs } = await drive((zt) => zt.method('action/run', async () => { throw new PluginFailed('Not possible.'); }),
    [INIT, call(2, 'action/run', {})]);
  assert.deepStrictEqual(msgs[1].error, { code: -32050, message: 'Not possible.' });
});

test('garbage lines and unknown methods', async () => {
  const { msgs } = await drive(() => {}, [INIT, 'not json', '[1]', call(2, 'nope', {})]);
  assert.deepStrictEqual(msgs.slice(1).map((m) => m.error.code), [-32700, -32600, -32601]);
});

test('two stages', async () => {
  const setup = (zt) => zt.intercept('session.open@1', async (args, next) => {
    args.variables.A = '1';
    const result = await next(args);
    return returnValue({ ...result, seen: true });
  });
  const params = { invocation: 'i', region: 'session.open@1', args: { variables: {} }, context: {} };
  const before = await drive(setup, [INIT, call(2, 'intercept/before', params)]);
  assert.deepStrictEqual(before.msgs[1].result, { outcome: 'proceed', args: { variables: { A: '1' } } });
  const after = await drive(setup, [INIT, call(2, 'intercept/after',
    { ...params, args: { variables: { A: '1' } }, phase: 'after', result: { ok: 1 } })]);
  assert.deepStrictEqual(after.msgs[1].result, { outcome: 'return', value: { ok: 1, seen: true } });
});

test('before stage can cancel; after stage cannot', async () => {
  const params = { invocation: 'i', region: 'session.open@1', args: {}, context: {} };
  const a = await drive((zt) => zt.intercept('session.open@1', async () => cancel('No')),
    [INIT, call(2, 'intercept/before', params)]);
  assert.deepStrictEqual(a.msgs[1].result, { outcome: 'cancel', reason: 'No' });
  const b = await drive((zt) => zt.intercept('session.open@1', async (args, next) => { await next(); return cancel('late'); }),
    [INIT, call(2, 'intercept/after', { ...params, result: {}, phase: 'after' })]);
  assert.strictEqual(b.msgs[1].error.code, -32603);
});

test('program registrations default to the declaration', async () => {
  const init = { ...INIT, params: { ...INIT.params, mode: 'program' } };
  const { msgs } = await drive((zt) => {
    zt.intercept('session.open@1', async () => undefined);
    zt.onEvent('session.list', () => {});
  }, [init], 'program');
  assert.deepStrictEqual(msgs[0].result.registrations, [{ region: 'session.open@1', behaviors: ['observe', 'modify-args'] }]);
  assert.deepStrictEqual(msgs[0].result.subscriptions, ['session.list']);
});

test('capability check names the missing capability', async () => {
  const zt = new Plugin({ stdin: new PassThrough(), stdout: new PassThrough(), env: {} });
  zt.init = { capabilities: ['storage'] };
  await assert.rejects(zt.host.notify('a', 'b'), (err) => err instanceof CapabilityError && /notify/.test(err.message));
  await assert.rejects(zt.host.subscribe('session.list'), CapabilityError);
});
