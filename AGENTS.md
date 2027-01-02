# AGENTS.md — ZeroBridge quick onboarding

ZeroBridge is a local loopback bridge that lets Codex CLI talk to an OpenAI-compatible Chat Completions endpoint through the Responses API.

## Repository layout

- `src/main.rs` + `Cargo.toml` → `zerobridge` — Rust HTTP/process transport. Owns sockets, SSE framing, validation, error classification, process cleanup, the `--port-file` readiness channel, and catalog-path JSON escaping for the launcher. It does not implement protocol conversion.
- `transport.py` — thin Python compatibility shim used by tests to launch `zerobridge` and expose `BridgeServer`.
- `request_convert_fixture.arm64.hex` + `request_convert.rodata` → `request-convert` — Responses request to Chat Completions conversion. Forwards the request's `model` and always emits `stream:true`.
- `response_convert_fixture.arm64.hex` + `response_convert.rodata` → `response-convert` — buffered Chat Completions JSON to Responses SSE.
- `response_stream_fixture.arm64.hex` + `response_stream.rodata` → `response-stream-convert` — streamed Chat Completions SSE to Responses SSE, including text deltas, multi-index tool calls, fragmented IDs/names/arguments, namespace decoding, and usage.
- `build.sh` — verifies/packs the ZeroLang converters with `xplat-pack` and builds the release Rust transport with Cargo (`--offline`).
- `model-catalog.json` — Codex model metadata for the default DeepSeek model.
- `test_*.py` — local, failure, streaming, launcher, config, and real-Codex tests.
- `codex-deepseek.sh` — launcher script in the repo root. It binds a per-session port `0`, writes a readiness port file, copies the existing `deepseek` profile into an isolated temporary `CODEX_HOME`, disables `web_search`, runs Codex with the per-session provider URL, and cleans up its own bridge/converters/Codex child.
- `TODO.md` and `protocol.md` are intentionally untracked working docs.
- `benchmarks/` — local startup/request benchmark harness and recorded baseline/after results.

## Quick start

Run commands from the parent directory of this repository (so paths start with `zerobridge/`):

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

`python3 zerobridge/test_codex_live.py` hits the default spark1 endpoint and requires network/Tailscale access.

The converter-level guest-helper tests (`test_request_convert_native.py`, `test_upstream_chunk.py`, `test_upstream_tool.py`) can fail with guest-helper exit 71 in environments where the ZeroLang native helper cannot run; this is independent of the Rust transport.

## Architecture and data flow

1. Codex POSTs `/v1/responses` to the loopback bridge.
2. `zerobridge` validates the request (streaming only, text-only content, function/namespace tools, model, bounds) and runs `request-convert`.
3. The bridge forwards the converted Chat Completions request upstream with the client's `Authorization` header.
4. For `text/event-stream` upstream responses, `proxy_stream` frames SSE `data:` payloads as `D<json>\n`, `[DONE]` as `E\n`, and errors as `X\n`, then reads `response-stream-convert` stdout incrementally and writes chunked Responses SSE to Codex.
5. For non-SSE upstream JSON, the bridge buffers the response, validates it, and runs `response-convert`.
6. Truncated/malformed streams never emit `response.completed`; errors before headers return HTTP status; errors after headers close the chunked stream without a terminal chunk.

## Configuration

- Upstream URL precedence: `--upstream` (transport CLI) > `ZEROBRIDGE_UPSTREAM` env > default `http://spark1.tailda45c.ts.net:8888/v1`.
- Model: request conversion forwards the Responses `model` value; the profile's default model is preserved unless overridden.
- Catalog: `ZEROBRIDGE_MODEL_CATALOG` overrides `model-catalog.json`; the default catalog contains only the DeepSeek slug.
- Binding is loopback-only. Never log tokens, prompts, tool arguments, or response bodies.

## ZeroLang rules (important)

Before editing any `.arm64.hex` fixture, read the ZeroLang instructions in `$HOME/p/zerolang/AGENTS.md`, `skills/zerolang/SKILL.md`, and `skills/zerolang-xplat/SKILL.md` (or `$ZERO_SOURCE`).

- Author machine-code bytes directly. Do **not** use an assembler, compiler, code-generating script, macro expansion, or automatic relocation/repair to produce instruction bytes.
- Reuse verified helper routines unchanged where possible; preserve existing branch targets and stack/write-safety discipline.
- For every ZeroLang change run:
  - `node "$ZERO_SOURCE/src/cli.ts" lint-offsets --file zerobridge/<fixture>.arm64.hex --compact`
  - `node "$ZERO_SOURCE/src/cli.ts" xplat-verify --isa aarch64 --file zerobridge/<fixture>.arm64.hex --slots host_exit,host_read,host_write,host_mem_alloc --rodata-hex "$(xxd -p zerobridge/<rodata> | tr -d '\n')" --compact`
  - `./zerobridge/build.sh`
  - relevant converter and integration tests.
- Offsets in `.rodata` are referenced by literal offsets in the machine code; append new literals and update code constants rather than shifting existing data.
- `xplat-pack` also enforces write-safety: functions that write to the output buffer must stay in the entry function's CFG (use branch-dispatched helpers like the existing `append_fragment_common` / `get_usage_common` patterns rather than `bl`/`ret` helpers).

## Testing notes

- Tests use standard-library fake upstreams and real `codex` where needed. The Python `transport.py` shim launches the Rust `zerobridge` binary so existing tests can keep their `BridgeServer` fixture API.
- `test_launcher.py` and `test_config.py` stub `codex` on `PATH` and point `ZEROBRIDGE_UPSTREAM` at local fake upstreams.
- `test_failures.py` and `test_streaming.py` start separate bridge instances with temporary `--timeout` / `--limit` values for boundary cases.
- Launcher tests set `CODEX_HOME` to a temporary source directory containing `deepseek.config.toml`, because the launcher copies that profile into an isolated session home.
- Tests that start converters should finish with no lingering `response-stream-convert` child processes.

## Change checklist

- Keep protocol conversion in ZeroLang; keep Rust limited to transport, validation, lifecycle, and Python limited to tests.
- Preserve loopback-only binding, the `deepseek` profile, and existing defaults.
- Update `README.md` when behavior, configuration, tests, or limits change.
- Do not modify the user's global Codex or Pi configuration.
- Run the full local test matrix before finishing; run `test_codex_live.py` when spark1 is reachable.
