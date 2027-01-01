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

You can also run `sh /Users/orlie/Projects/origami/codex-deepseek.sh` directly without the alias. Each launcher invocation binds its own loopback-only bridge on an OS-assigned port, reports the bound port through a readiness file, passes that port to Codex's provider override, and stops its own bridge and converters when Codex exits. Multiple sessions can run at the same time without sharing ports or processes. The default model endpoint is `http://spark1.tailda45c.ts.net:8888/v1`; set `ZEROBRIDGE_UPSTREAM` to override it (CLI `--upstream` takes precedence when running `transport.py` directly). The bearer token from the profile is forwarded. The previous LiteLLM launcher is available as `codex-deepseek-litellm.sh` in the parent directory.

Request and response conversion runs in verified, packed ZeroLang AArch64 programs. To rebuild them on Apple Silicon, run `./zerobridge/build.sh` from the parent directory. It uses Node and the ZeroLang checkout at `$HOME/p/zerolang` (override with `ZERO_SOURCE`).

The bridge supports text conversations, flat and namespaced function tools, multiple parallel tool calls, and streamed text/tool-argument output. Non-streaming Responses requests and non-text content (images/audio) are rejected explicitly. Responses are streamed when the upstream returns SSE; a buffered path remains for non-SSE upstream JSON responses. Request and response bodies are limited to just under 16 MiB. The default model ID is specific to the `deepseek` profile.

### Session cleanup

Normal exit, startup failure, Ctrl-C, and SIGTERM stop only that launcher's bridge and converters. If the launcher itself is force-killed (for example with `kill -9`), its bridge process may remain. Identify it with:

```sh
ps -axo pid=,pgid=,command= | grep '[z]erobridge/transport.py'
```

Then stop that session's process group (the negative PGID shown by `ps`):

```sh
kill -TERM -<pgid>
```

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
```

`python3 zerobridge/test_codex_live.py` additionally runs a harmless shell tool call against spark1.

`model-catalog.json` uses the default prompt from [Codex 0.180.0](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/models-manager/prompt.md), with metadata tailored to this model and the bridge's supported inputs. It applies only to this launcher.
