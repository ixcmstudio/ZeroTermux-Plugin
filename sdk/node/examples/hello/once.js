'use strict';
// One-shot script: the same intercept() writing, split into two stages by the SDK.
// Before the call to next() the process ends the "before" stage with the new
// arguments; the host runs the rest of the chain and starts the script again for
// the "after" stage, where next() resolves the real result.
const { Plugin, returnValue } = require('../../zerotermux');

const zt = new Plugin();

zt.intercept('environment.start@1', async (args, next) => {
  args.variables.ONCE = '1'; // repeated in the after stage, so keep it idempotent
  const result = await next(args);
  result.tagged = true;
  return returnValue(result);
});

zt.run().then((code) => { process.exitCode = code; });
