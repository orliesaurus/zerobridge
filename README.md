# ZeroBridge for Codex and spark1

ZeroBridge lets Codex use spark1's Chat Completions endpoint through its Responses API:

1. Codex sends a streaming Responses request to a per-session loopback bridge.
2. A ZeroLang converter translates it to Chat Completions, and the bridge sends it to spark1.
3. ZeroLang response converters translate streamed Chat Completions events (or a buffered JSON response) back into Responses SSE events, including text deltas, tool-call deltas, completed items, and usage. Tool results follow the same path back to spark1.

The three packed native converters total about 339 KiB. Python's standard library handles HTTP connections and process lifecycle; LiteLLM and additional Python packages are not required.

## Use it

You need an Apple Silicon Mac, the Codex CLI, the existing `deepseek` profile, and a Tailscale connection to spark1 (or an explicit upstream URL; see below).

Add this alias to `~/.bashrc`:

```sh
alias codex-deepseek='sh /Users/orlie/Projects/origami/codex-deepseek.sh'
```

Reload your shell configuration with `source ~/.bashrc`, then start an interactive session from the directory you want Codex to work in:

```sh
codex-deepseek
```

For a one-off prompt, pass Codex arguments through the alias:

```sh
codex-deepseek exec --skip-git-repo-check "Summarize this directory"
```

You can also run `sh /Users/orlie/Projects/origami/codex-deepseek.sh` directly without the alias. Each launcher invocation binds its own loopback-only bridge on an OS-assigned port, reports the bound port through a readiness file, passes that port to Codex's provider override, and stops its own bridge and converters when Codex exits. Multiple sessions can run at the same time without sharing ports or processes. The bearer token from the profile is forwarded. The launcher copies the existing `deepseek` profile (`$CODEX_HOME/deepseek.config.toml` or `~/.codex/deepseek.config.toml`) into an isolated temporary `CODEX_HOME` so global MCP/plugin tools and hooks do not leak into the bridge session, and disables Codex `web_search` because the bridge supports text and function tools only. Your global Codex configuration is not modified. The previous LiteLLM launcher is available as `codex-deepseek-litellm.sh` in the parent directory.

### Upstream and model configuration

Upstream URL precedence is:

1. `--upstream` when running `zerobridge/transport.py` directly
2. `ZEROBRIDGE_UPSTREAM` in the environment (inherited by `codex-deepseek.sh`)
3. the default `http://spark1.tailda45c.ts.net:8888/v1`

Invalid upstream URLs (wrong scheme, credentials, query, or fragment) are rejected before Codex starts. The bridge forwards the `model` value from each Responses request to Chat Completions, so the profile's default DeepSeek model is preserved while an explicit Codex model override (for example `codex-deepseek -m my-model`) reaches the upstream. Credentials are forwarded to the upstream and are never logged.

The default `model-catalog.json` contains metadata only for the DeepSeek model slug, so it does not claim DeepSeek metadata for a different model. If you override the model, Codex may warn that metadata is missing and use fallback metadata. To supply appropriate metadata without changing global Codex configuration, create a catalog JSON with an entry for your model slug and point the launcher at it:

```sh
ZEROBRIDGE_MODEL_CATALOG=/path/to/custom-catalog.json codex-deepseek -m my-model
```

Request and response conversion runs in verified, packed ZeroLang AArch64 programs. To rebuild them on Apple Silicon, run `./zerobridge/build.sh` from the parent directory. It uses Node and the ZeroLang checkout at `$HOME/p/zerolang` (override with `ZERO_SOURCE`).

The bridge supports text conversations, flat and namespaced function tools, multiple parallel tool calls, and streamed text/tool-argument output. Non-streaming Responses requests and non-text content (images/audio) are rejected explicitly. Responses are streamed when the upstream returns SSE; a buffered path remains for non-SSE upstream JSON responses. Request and response bodies are limited to just under 16 MiB.

### Session cleanup

Normal exit, startup failure, Ctrl-C, and SIGTERM stop only that launcher's bridge and converters. If the launcher itself is force-killed (for example with `kill -9`), its bridge process may remain. Identify it with:

```sh
ps -axo pid=,pgid=,command= | grep '[z]erobridge/transport.py'
```

Then stop that session's process group (the negative PGID shown by `ps`):

```sh
kill -TERM -<pgid>
```

### Troubleshooting and limits

- `400` responses indicate an unsupported or malformed Responses request: only streaming requests with text content and function/namespace tools are supported. Non-text content, non-streaming requests, malformed JSON, and unsupported tool definitions fail before reaching the upstream.
- Upstream `401`/`403`, `429`, and `5xx` failures are returned with the upstream HTTP status and a concise category. `502` indicates an upstream connection/protocol problem, malformed or truncated response, or converter failure; `504` indicates a timeout.
- The bridge logs the failing stage to stderr without tokens, prompts, tool arguments, or response bodies. If converters are missing, run `./zerobridge/build.sh`.
- The launcher requires the existing profile file at `$CODEX_HOME/deepseek.config.toml` (default `~/.codex/deepseek.config.toml`) and copies it into an isolated temporary `CODEX_HOME`; global Codex plugins, MCP servers, and hooks are not loaded into the bridge session.
- Responses are streamed for SSE upstreams; non-SSE upstream JSON responses use the buffered converter path. Request and response bodies are limited to just under 16 MiB.
- A force-killed launcher may leave its bridge process, temporary `CODEX_HOME` directory, and readiness/log files in `TMPDIR`; stop the bridge process group as shown above and remove the matching `codex-deepseek*` temporary files/directories.

### Tests

Run local checks from the parent directory:

```sh
./zerobridge/build.sh
python3 zerobridge/test_request_convert.py
python3 zerobridge/test_response_convert.py
python3 zerobridge/test_request_convert_native.py
python3 zerobridge/test_codex_proxy.py
python3 zerobridge/test_codex_namespace.py
python3 zerobridge/test_codex_parallel.py
python3 zerobridge/test_streaming.py
python3 zerobridge/test_codex_streaming.py
python3 zerobridge/test_failures.py
python3 zerobridge/test_launcher.py
python3 zerobridge/test_config.py
```

`python3 zerobridge/test_codex_live.py` additionally runs a harmless shell tool call against spark1.

`model-catalog.json` uses the default prompt from [Codex 0.180.0](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/models-manager/prompt.md), with metadata tailored to the DeepSeek model and the bridge's supported inputs. It applies only to this launcher; override it with `ZEROBRIDGE_MODEL_CATALOG` for other models.
