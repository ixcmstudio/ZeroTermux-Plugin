'use strict';
// Resident program: one counter action and one interception of session.open@1.
const { Plugin, PluginFailed, proceed } = require('../../zerotermux');

const zt = new Plugin();

zt.method('action/run', async (params, ctx) => {
  const runs = (await ctx.host.storageGet('runs', 0)) + 1;
  if (runs > 100) throw new PluginFailed(zt.locale.startsWith('zh') ? '计数已满。' : 'The counter is full.');
  await ctx.host.storageSet('runs', runs);
  ctx.status('Counting');
  return { message: `Run ${runs}` };
});

zt.intercept('session.open@1', async (args) => {
  args.variables.HELLO = '1';
  return proceed(args);
});

zt.run().then((code) => { process.exitCode = code; });
