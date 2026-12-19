'use strict';
// One-shot script: a two-stage intercept of environment.start@1.
// The "before" stage changes the arguments (modify-args): before the call to next()
// the process ends that stage with the new arguments, and the host runs the rest of
// the chain. The "after" stage runs the function again from the top, and next()
// resolves the real result; this example only observes it and writes a log line,
// so it declares no modify-result.
const { Plugin } = require('../../zerotermux');

const zt = new Plugin();

zt.intercept('environment.start@1', async (args, next, ctx) => {
  args.variables.ONCE = '1'; // repeated in the after stage, so keep it idempotent
  const result = await next(args);
  ctx.host.log('info', 'environment started', { result });
  return undefined;
});

zt.run().then((code) => { process.exitCode = code; });
