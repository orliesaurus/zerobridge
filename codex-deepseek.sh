#!/bin/sh
set -eu

script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
log_file=$(mktemp "${TMPDIR:-/tmp}/codex-deepseek.XXXXXX")
port_file=$(mktemp "${TMPDIR:-/tmp}/codex-deepseek-port.XXXXXX")
codex_home=$(mktemp -d "${TMPDIR:-/tmp}/codex-deepseek-home.XXXXXX")
proxy_pid=
codex_pid=
cleaned=0

cleanup() {
  if [ "$cleaned" -eq 1 ]; then
    return
  fi
  cleaned=1
  if [ -n "$codex_pid" ]; then
    kill "$codex_pid" 2>/dev/null || true
    wait "$codex_pid" 2>/dev/null || true
    codex_pid=
  fi
  if [ -n "$proxy_pid" ]; then
    /usr/bin/python3 -c 'import os, signal, sys
try:
    os.killpg(int(sys.argv[1]), signal.SIGTERM)
except (ProcessLookupError, PermissionError):
    pass' "$proxy_pid" 2>/dev/null || true
    kill "$proxy_pid" 2>/dev/null || true
    wait "$proxy_pid" 2>/dev/null || true
    proxy_pid=
  fi
  rm -f "$log_file" "$port_file"
  rm -rf "$codex_home"
  log_file=
  port_file=
  codex_home=
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

if [ ! -x "$script_dir/request-convert" ] \
  || [ ! -x "$script_dir/response-convert" ] \
  || [ ! -x "$script_dir/response-stream-convert" ]; then
  "$script_dir/build.sh"
fi

printf '%s\n' 'Starting ZeroLang DeepSeek proxy...'
/usr/bin/python3 -c 'import os, sys; os.setsid(); os.execv(sys.executable, [sys.executable, sys.argv[1], "--port", "0", "--port-file", sys.argv[2]])' \
  "$script_dir/transport.py" "$port_file" >"$log_file" 2>&1 &
proxy_pid=$!

attempt=0
port=
while :; do
  if [ -s "$port_file" ]; then
    port=$(cat "$port_file" 2>/dev/null || true)
    case "$port" in
      ''|*[!0-9]*) port= ;;
    esac
    if [ -n "$port" ] && [ "$port" -ge 1 ] && [ "$port" -le 65535 ]; then
      break
    fi
    port=
  fi
  if ! kill -0 "$proxy_pid" 2>/dev/null; then
    printf '%s\n' 'DeepSeek proxy failed to start:' >&2
    cat "$log_file" >&2
    exit 1
  fi
  attempt=$((attempt + 1))
  if [ "$attempt" -ge 150 ]; then
    printf '%s\n' 'Timed out waiting for DeepSeek proxy:' >&2
    cat "$log_file" >&2
    exit 1
  fi
  sleep 0.1
done

source_codex_home=${CODEX_HOME:-"$HOME/.codex"}
profile_file="$source_codex_home/deepseek.config.toml"
if [ ! -f "$profile_file" ]; then
  printf '%s\n' "DeepSeek profile not found: $profile_file" >&2
  exit 1
fi
cp "$profile_file" "$codex_home/deepseek.config.toml"
printf '%s\n' 'web_search = "disabled"' > "$codex_home/config.toml"

catalog_file=${ZEROBRIDGE_MODEL_CATALOG:-"$script_dir/model-catalog.json"}
if [ ! -f "$catalog_file" ]; then
  printf '%s\n' "Model catalog not found: $catalog_file" >&2
  exit 1
fi
catalog_path=$(/usr/bin/python3 -c 'import json, sys; print(json.dumps(sys.argv[1]))' "$catalog_file")
CODEX_HOME="$codex_home" codex --profile deepseek \
  -c "model_catalog_json=$catalog_path" \
  -c "model_providers.spark1.base_url=\"http://127.0.0.1:$port/v1\"" \
  -c 'model_providers.spark1.supports_websockets=false' "$@" <&0 &
codex_pid=$!
codex_status=0
wait "$codex_pid" || codex_status=$?
codex_pid=
exit "$codex_status"
