# ZeroBridge for Codex and spark1

ZeroBridge lets Codex use spark1's Chat Completions endpoint through its Responses API:

1. Codex sends a Responses request to `localhost:4000`.
2. A ZeroLang converter translates it to Chat Completions, and the bridge sends it to spark1.
3. A second ZeroLang converter translates the answer or tool call back into Responses events. Tool results follow the same path back to spark1.

The two native converters total about 226 KiB. Python's standard library handles HTTP connections; LiteLLM and additional Python packages are not required. A real Codex shell-tool call and final response have been tested through spark1.

## Use it

You need an Apple Silicon Mac, the Codex CLI, the existing `deepseek` profile, and a Tailscale connection to spark1. Port 4000 must be available.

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

You can also run `sh /Users/orlie/Projects/origami/codex-deepseek.sh` directly without the alias. The launcher starts a loopback-only proxy on port 4000, uses the existing `deepseek` Codex profile, and stops the proxy when Codex exits. The model endpoint is `http://spark1.tailda45c.ts.net:8888/v1`; the bearer token from the profile is forwarded. The previous LiteLLM launcher is available as `codex-deepseek-litellm.sh` in the parent directory.

Request and response conversion runs in verified, packed ZeroLang AArch64 programs. To rebuild them on Apple Silicon, run `./zerobridge/build.sh` from the parent directory. It uses Node and the ZeroLang checkout at `$HOME/p/zerolang` (override with `ZERO_SOURCE`).

The bridge is intended for text conversations and ordinary flat function tools such as `exec_command`. It buffers the upstream answer before sending Responses events, requests one tool call per turn, and rejects multiple tool calls in a single upstream answer. Namespaced tools are currently omitted, and image inputs and arbitrary Responses API features are not supported. Request and response bodies are limited to just under 16 MiB. The model ID and endpoint are currently specific to this profile.

Run `python3 zerobridge/test_codex_proxy.py` for the local end-to-end test. `python3 zerobridge/test_codex_live.py` additionally runs a harmless shell tool call against spark1.

`model-catalog.json` uses the default prompt from [Codex 0.180.0](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/models-manager/prompt.md), with metadata tailored to this model and the bridge's supported inputs. It applies only to this launcher.
