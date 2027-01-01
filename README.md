<h1 align="center">
        🌉 ZeroBridge
    </h1>
    <p align="center">
        <p align="center">Codex Responses API bridge for OpenAI-compatible Chat Completions endpoints
        </p>
        <p align="center">Small, self-hosted, verified ZeroLang protocol converters with a Python standard-library transport.</p>
        <p align="center">
        <a href="#what-is-zerobridge">Overview</a> |
        <a href="#use-it">Use it</a> |
        <a href="#features">Features</a> |
        <a href="#configuration">Configuration</a> |
        <a href="#tests">Tests</a>
        </p>
    </p>
<h4 align="center">
    <img src="https://img.shields.io/badge/platform-Apple%20Silicon-lightgrey" alt="Apple Silicon">
    <img src="https://img.shields.io/badge/converters-ZeroLang-blue" alt="ZeroLang">
    <img src="https://img.shields.io/badge/Python-standard%20library-green" alt="Python standard library">
    <img src="https://img.shields.io/badge/API-Responses%20SSE-orange" alt="Responses SSE">
</h4>

---

## What is ZeroBridge

ZeroBridge lets Codex use an OpenAI-compatible Chat Completions endpoint through its Responses API:

1. Codex sends a streaming Responses request to a per-session loopback bridge.
2. A ZeroLang converter translates it to Chat Completions, and the bridge sends it to the configured upstream endpoint.
3. ZeroLang response converters translate streamed Chat Completions events (or a buffered JSON response) back into Responses SSE events, including text deltas, tool-call deltas, completed items, and usage. Tool results follow the same path back to the endpoint.

The three packed native converters total about 339 KiB. Python's standard library handles HTTP connections and process lifecycle; no additional Python packages are required.

---

## Why ZeroBridge

- **Verified protocol conversion** — request, buffered response, and streaming response conversion run in packed ZeroLang AArch64 programs.
- **Streaming-first** — Codex sees text and tool-argument deltas while the model is still generating.
- **Full tool round trips** — flat tools, namespaced tools, parallel tool calls, and replayed tool results are translated without losing IDs or arguments.
- **Independent sessions** — each launcher gets its own loopback bridge on an OS-assigned port.
- **Safe failures** — upstream status, timeouts, malformed responses, and unsupported inputs are classified with concise errors and credential-safe logs.
- **No global config changes** — the launcher uses the existing `deepseek` profile in an isolated temporary `CODEX_HOME`.

---

## Features

<details open>
<summary><b>Streaming</b> — incremental Responses SSE</summary>

- Converts Chat Completions SSE into Responses SSE incrementally.
- Emits text deltas, tool-argument deltas, completed text/part/item events, `function_call_arguments.done`, final status, and usage when supplied.
- Handles arbitrary network/SSE boundaries, split UTF-8, multiple events per read, empty chunks, `[DONE]`, timeouts, and client disconnects.
- Never emits `response.completed` for truncated or malformed streams.
- Buffered response conversion remains available for non-SSE upstream JSON responses.

</details>

<details>
<summary><b>Tools</b> — flat, namespaced, and parallel calls</summary>

- Translates flat and namespaced function tools and their schemas.
- Reversible `(namespace, name)` ↔ upstream flat-name mapping with escaping, length limit (64), collision handling, and duplicate validation.
- Groups multiple calls from one assistant turn into one Chat `tool_calls` message and replays tool results with matching call IDs.
- Streamed tool calls accumulate fragmented IDs, names, and arguments by upstream call index (up to 8 concurrent indices).

</details>

<details>
<summary><b>Sessions</b> — isolated per-launcher bridges</summary>

- Each `codex-deepseek.sh` invocation binds `127.0.0.1:0`, writes the selected port to a readiness file, and passes that port to Codex's provider override.
- Multiple sessions can run concurrently without sharing ports or processes.
- Normal exit, startup failure, Ctrl-C, and SIGTERM stop only that launcher's bridge, converters, and Codex child.
- The launcher copies the existing `deepseek` profile into an isolated temporary `CODEX_HOME`, avoiding unrelated global MCP/plugin tools and hooks.

</details>

<details>
<summary><b>Failures and limits</b> — explicit, diagnosable behavior</summary>

- Preserves useful upstream HTTP status categories for authentication, rate-limit, and server failures.
- Distinguishes connection failures, timeouts, truncated/malformed responses, converter failures, and unsupported input.
- Rejects non-streaming Responses requests and non-text content explicitly.
- Request and response bodies are limited to just under 16 MiB.
- Logs identify the failing stage without tokens, prompts, tool arguments, or response bodies.

</details>

---

## Use it

### Requirements

**To run the bridge and launcher:**

- Apple Silicon Mac (the checked-in converters are packed for `darwin-aarch64`)
- Python 3 standard library
- Codex CLI
- The existing `deepseek` profile at `$CODEX_HOME/deepseek.config.toml` (default `~/.codex/deepseek.config.toml`)
- Network access to an OpenAI-compatible Chat Completions endpoint (default spark1, or an explicit upstream URL; see [Configuration](#configuration))

**To rebuild converters or run the converter-level tests:**

- Node.js
- A ZeroLang checkout at `$HOME/p/zerolang` (override with `ZERO_SOURCE`)
- The ZeroLang CLI sources used by `build.sh` and tests (`src/cli.ts`); a standalone `zero` binary on `PATH` is not required

Prebuilt converter binaries are committed, so end users do not need Node.js or ZeroLang unless they are rebuilding the converters or running the converter tests.

Add this alias to `~/.bashrc`, replacing `/path/to/zerobridge` with the repository root:

```sh
alias codex-deepseek='sh /path/to/zerobridge/codex-deepseek.sh'
```

Reload your shell configuration with `source ~/.bashrc`.

<table>
<thead>
<tr>
<th>Mode</th>
<th>Command</th>
<th>Use case</th>
</tr>
</thead>
<tbody>
<tr>
<td><strong>Interactive session</strong></td>
<td><code>codex-deepseek</code></td>
<td>Start an interactive Codex session from the current directory.</td>
</tr>
<tr>
<td><strong>One-off prompt</strong></td>
<td><code>codex-deepseek exec --skip-git-repo-check "Summarize this directory"</code></td>
<td>Pass Codex arguments through the alias.</td>
</tr>
<tr>
<td><strong>Direct bridge</strong></td>
<td><code>python3 zerobridge/transport.py --port 0 --port-file /tmp/zb-port</code></td>
<td>Run the loopback bridge directly for development or testing.</td>
</tr>
</tbody>
</table>

You can also run `sh /path/to/zerobridge/codex-deepseek.sh` directly without the alias. Each launcher invocation binds its own loopback-only bridge on an OS-assigned port, reports the bound port through a readiness file, passes that port to Codex's provider override, and stops its own bridge and converters when Codex exits. Multiple sessions can run at the same time without sharing ports or processes. The bearer token from the profile is forwarded. The launcher copies the existing `deepseek` profile (`$CODEX_HOME/deepseek.config.toml` or `~/.codex/deepseek.config.toml`) into an isolated temporary `CODEX_HOME` so global MCP/plugin tools and hooks do not leak into the bridge session, and disables Codex `web_search` because the bridge supports text and function tools only. Your global Codex configuration is not modified.

---

## Configuration

### Upstream URL precedence

1. `--upstream` when running `zerobridge/transport.py` directly
2. `ZEROBRIDGE_UPSTREAM` in the environment (inherited by `codex-deepseek.sh`)
3. the default endpoint `http://spark1.tailda45c.ts.net:8888/v1`

Invalid upstream URLs (wrong scheme, credentials, query, or fragment) are rejected before Codex starts.

### Model forwarding

The bridge forwards the `model` value from each Responses request to Chat Completions, so the profile's default DeepSeek model is preserved while an explicit Codex model override (for example `codex-deepseek -m my-model`) reaches the upstream. Credentials are forwarded to the upstream and are never logged.

### Model catalog

The default `model-catalog.json` contains metadata only for the DeepSeek model slug, so it does not claim DeepSeek metadata for a different model. If you override the model, Codex may warn that metadata is missing and use fallback metadata. To supply appropriate metadata without changing global Codex configuration, create a catalog JSON with an entry for your model slug and point the launcher at it:

```sh
ZEROBRIDGE_MODEL_CATALOG=/path/to/custom-catalog.json codex-deepseek -m my-model
```

`model-catalog.json` uses the default prompt from [Codex 0.180.0](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/models-manager/prompt.md), with metadata tailored to the DeepSeek model and the bridge's supported inputs. It applies only to this launcher; override it with `ZEROBRIDGE_MODEL_CATALOG` for other models.

---

## Session cleanup

Normal exit, startup failure, Ctrl-C, and SIGTERM stop only that launcher's bridge and converters. If the launcher itself is force-killed (for example with `kill -9`), its bridge process may remain. Identify it with:

```sh
ps -axo pid=,pgid=,command= | grep '[z]erobridge/transport.py'
```

Then stop that session's process group (the negative PGID shown by `ps`):

```sh
kill -TERM -<pgid>
```

A force-killed launcher may also leave temporary `codex-deepseek*` files/directories in `TMPDIR`; remove those matching temporary paths after stopping the bridge.

---

## Troubleshooting and limits

- `400` responses indicate an unsupported or malformed Responses request: only streaming requests with text content and function/namespace tools are supported. Non-text content, non-streaming requests, malformed JSON, and unsupported tool definitions fail before reaching the upstream.
- Upstream `401`/`403`, `429`, and `5xx` failures are returned with the upstream HTTP status and a concise category. `502` indicates an upstream connection/protocol problem, malformed or truncated response, or converter failure; `504` indicates a timeout.
- The bridge logs the failing stage to stderr without tokens, prompts, tool arguments, or response bodies.
- If converters are missing, run `./zerobridge/build.sh` from the parent directory.
- The launcher requires the existing profile file at `$CODEX_HOME/deepseek.config.toml` (default `~/.codex/deepseek.config.toml`) and copies it into an isolated temporary `CODEX_HOME`; global Codex plugins, MCP servers, and hooks are not loaded into the bridge session.
- Responses are streamed for SSE upstreams; non-SSE upstream JSON responses use the buffered converter path. Request and response bodies are limited to just under 16 MiB.

---

## Tests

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

`python3 zerobridge/test_codex_live.py` additionally runs a harmless shell tool call against the default spark1 endpoint.

### ZeroLang converters

Request and response conversion runs in verified, packed ZeroLang AArch64 programs. The source fixtures and `.rodata` files are in this repository; `./zerobridge/build.sh` verifies and packs them into `request-convert`, `response-convert`, and `response-stream-convert` using Node and the ZeroLang checkout at `$HOME/p/zerolang` (override with `ZERO_SOURCE`). ZeroLang code is authored directly as machine-code bytes; see [AGENTS.md](AGENTS.md) and the ZeroLang project at `$HOME/p/zerolang` before editing converters. Contributors changing converters should also run `xplat-verify` and `lint-offsets` as described in [AGENTS.md](AGENTS.md).
