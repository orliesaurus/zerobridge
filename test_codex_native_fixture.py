"""Run a real Codex turn against the verified ZeroLang HTTP test fixture.

The fixture returns a fixed response; this is not an integration test of the
unfinished model bridge.
"""

import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time

HERE = Path(__file__).resolve().parent
ZERO = Path(os.environ.get("ZERO_SOURCE", Path.home() / "p/zerolang"))
PORT = 18998

item = {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
        "content": [{"type": "output_text", "text": "OK", "annotations": []}]}
response = {"id": "resp_1", "object": "response", "created_at": 1, "status": "completed",
            "output": [item], "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}}
events = [
    {"type": "response.created", "response": {
        "id": "resp_1", "object": "response", "status": "in_progress", "output": []}},
    {"type": "response.output_item.done", "output_index": 0, "item": item},
    {"type": "response.completed", "response": response},
]
body = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)
reply = ("HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
         f"Content-Length: {len(body.encode())}\r\nConnection: close\r\n\r\n{body}")

with socket.socket() as check:
    check.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    check.bind(("127.0.0.1", PORT))

with tempfile.TemporaryDirectory(prefix="zerobridge-native-", ignore_cleanup_errors=True) as tmp:
    helper = Path(tmp) / "guest-exec-macos"
    subprocess.run(["cc", "-O2", "-Wall", "-Wextra", "-Werror",
                    str(ZERO / "native/guest-exec-macos.c"), "-o", str(helper)], check=True)
    env = os.environ.copy()
    env.update({
        "ZERO_SOURCE": str(ZERO), "ZERO_GUEST_HELPER": str(helper),
        "ZERO_CORE_FILE": str(HERE / "http_capture_fixture.arm64.hex"),
        "ZERO_CORE_SLOTS": "host_exit,host_read,host_write,host_tcp_listen,host_tcp_accept,"
                           "host_poll_create,host_poll_ctl,host_poll_wait,host_mem_alloc",
        "ZERO_FIXTURE_STDIN": reply,
    })
    runner = subprocess.Popen(["node", str(HERE / "run_net_probe.mjs")], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 5
        while True:
            ready = subprocess.run(["lsof", f"-tiTCP:{PORT}", "-sTCP:LISTEN"],
                                   capture_output=True, text=True)
            if ready.returncode == 0 and ready.stdout.strip():
                break
            if time.monotonic() >= deadline or runner.poll() is not None:
                raise RuntimeError("ZeroLang HTTP fixture did not start")
            time.sleep(0.05)

        home = Path(tmp) / "codex-home"
        home.mkdir()
        (home / "config.toml").write_text(
            'model = "DeepSeek-V4.1-Flash-1214"\nmodel_provider = "fixture"\n'
            'web_search = "disabled"\n[features]\nremote_plugin = false\n'
            '[model_providers.fixture]\nname = "fixture"\n'
            f'base_url = "http://127.0.0.1:{PORT}/v1"\n'
            'request_max_retries = 0\nstream_max_retries = 0\n'
        )
        codex_env = os.environ.copy()
        codex_env["CODEX_HOME"] = str(home)
        codex = subprocess.run(["codex", "exec", "--skip-git-repo-check", "--ephemeral", "Say OK"],
                               cwd=tmp, env=codex_env, capture_output=True, text=True, timeout=20)
        assert codex.returncode == 0 and codex.stdout.strip() == "OK", codex.stderr
        stdout, stderr = runner.communicate(timeout=10)
        assert runner.returncode == 0, stderr
        result = json.loads(stdout)
        assert result["outcome"] == "exited" and result["exit"] == 0, result
        captured = json.loads(result["stdout"])
        assert captured["model"] == "DeepSeek-V4.1-Flash-1214" and captured["stream"] is True
        assert captured["input"] and captured["tools"]
        if os.environ.get("ZERO_SHOW_STRUCTURE"):
            print(json.dumps([
                {"type": entry.get("type"), "role": entry.get("role"),
                 "content_types": [part.get("type") for part in entry.get("content", [])
                                   if isinstance(part, dict)]}
                for entry in captured["input"]
            ]))
        if os.environ.get("ZERO_SHOW_NAMESPACES"):
            print(json.dumps([{"name": tool.get("name"), "keys": sorted(tool),
                               "tools": [{"name": nested.get("name"), "keys": sorted(nested)}
                                         for nested in tool.get("tools", [])]}
                              for tool in captured["tools"] if tool.get("type") == "namespace"]))
        print("Codex accepted the ZeroLang HTTP/Responses fixture")
    finally:
        if runner.poll() is None:
            runner.terminate()
            runner.wait(timeout=5)
