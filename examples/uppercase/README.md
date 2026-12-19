# Highlight errors (example)

A schema 3 example that is not published to the plugin market. A resident Python program rewrites the word `error` to `ERROR` in the session output with `session.output@1` and `modify-args`.

| Part | Where | What it shows |
| --- | --- | --- |
| Program | `contributes.program`, `bin/main.sh`, `main.py` | Started when the region is registered (`activation: ["region:session.output@1"]`) |
| Rewrite | `@zt.intercept("session.output@1", behaviors=["modify-args"])` | Answers `hook/invoke` with `proceed` and a new `args.bytes`; a streaming region has no `next` |
| Declaration | `intercepts` | `may: ["modify-args"]`, `experimental: true` |

## What the AI assistant and MCP see

Only the user's screen changes. The host keeps the original output: the AI assistant, MCP clients, the remote web page, `session.output@1` observers and "show original output" all read the text before the rewrite (6.9, E5). The rewrite also cannot cause clipboard writes or terminal replies, because side effects come from the original output. The replacement keeps the byte length, so cursor columns do not move. A word split across two chunks is not matched.

## Install on a device

```sh
python3 tools/pack.py examples/uppercase
```

Then use "Install from file" in the plugin page of the development build. The program needs `python3` (declared under `requires`). The host accepts streaming rewrites only when its `streamLinkBudgetMs` limit is set.

## Run it with the host simulator

```sh
python3 tools/hostsim.py examples/uppercase --steps examples/uppercase/steps.json --command sh
```

The step sends one chunk, `compile: error: missing semicolon`. What the run shows:

- The program starts, completes the handshake and answers the `hook/invoke`.
- The simulator does not rewrite: its region catalog offers only `observe` for `session.output@1`, so the trace records `failed` with `beyond-registration`, and `streamLinkBudgetMs` is null as in the host's current limits. The chunk is passed on unchanged.
- The rewrite itself was checked by calling `rewrite` directly with the same bytes: the result is `compile: ERROR: missing semicolon`.

The rewrite on screen needs the development build of the app.
