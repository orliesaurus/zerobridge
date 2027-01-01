"""Run real Codex through streamed Responses events with fragmented parallel calls."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
from urllib.parse import urlsplit

from transport import BridgeServer

requests = []


class Upstream(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_POST(self):
        assert self.path == "/v1/chat/completions", self.path
        assert self.headers.get("Transfer-Encoding") == "chunked"
        data = bytearray()
        while True:
            size = int(self.rfile.readline().strip(), 16)
            if not size:
                assert self.rfile.readline() == b"\r\n"
                break
            data.extend(self.rfile.read(size))
            assert self.rfile.read(2) == b"\r\n"
        request = json.loads(data)
        requests.append(request)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()

        def event(payload):
            self.wfile.write(b"data: " + json.dumps(payload, separators=(",", ":")).encode() + b"\n\n")
            self.wfile.flush()

        if len(requests) == 1:
            chunks = [
                {"choices": [{"delta": {"tool_calls": [
                    {"index": 0, "id": "call_", "function": {"name": "exec_"}}]}}]},
                {"choices": [{"delta": {"tool_calls": [
                    {"index": 1, "id": "call_2", "function": {"name": "zbn--goals--get_"}}]}}]},
                {"choices": [{"delta": {"tool_calls": [
                    {"index": 0, "id": "1", "function": {"name": "command", "arguments": '{"cmd":'}}]}}]},
                {"choices": [{"delta": {"tool_calls": [
                    {"index": 1, "function": {"name": "goal", "arguments": "{}"}}]}}]},
                {"choices": [{"delta": {"tool_calls": [
                    {"index": 0, "function": {
                        "arguments": '"printf STREAM_TWO","yield_time_ms":10000}'}}]}}]},
            ]
        else:
            chunks = [
                {"choices": [{"delta": {"content": "O"}}]},
                {"choices": [{"delta": {"content": "K"}}]},
            ]
        for chunk in chunks:
            event(chunk)
        event({"choices": [{"delta": {}}],
               "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}})
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
threading.Thread(target=upstream.serve_forever, daemon=True).start()
bridge = BridgeServer(("127.0.0.1", 0), urlsplit(
    f"http://127.0.0.1:{upstream.server_port}/v1"))
threading.Thread(target=bridge.serve_forever, daemon=True).start()
try:
    with tempfile.TemporaryDirectory(prefix="zerobridge-streaming-", ignore_cleanup_errors=True) as tmp:
        Path(tmp, "config.toml").write_text(
            'model = "DeepSeek-V4.1-Flash-1214"\nmodel_provider = "fixture"\n'
            'web_search = "disabled"\n[features]\nremote_plugin = false\n'
            '[model_providers.fixture]\nname = "fixture"\n'
            f'base_url = "http://127.0.0.1:{bridge.server_port}/v1"\n'
            'request_max_retries = 0\nstream_max_retries = 0\n'
        )
        env = os.environ.copy()
        env["CODEX_HOME"] = tmp
        run = subprocess.run(
            ["codex", "exec", "--skip-git-repo-check", "--ephemeral", "Use tools"],
            cwd=tmp, env=env, capture_output=True, text=True, timeout=45,
        )
        assert run.returncode == 0 and run.stdout.strip() == "OK", (run.stdout, run.stderr)
        assert len(requests) == 2, requests
        assert requests[0].get("stream") is True
        assert requests[1].get("stream") is True
        messages = requests[1]["messages"]
        assistant = [m for m in messages if m.get("tool_calls")]
        assert len(assistant) == 1, assistant
        calls = assistant[0]["tool_calls"]
        assert [call["id"] for call in calls] == ["call_1", "call_2"], calls
        assert [call["function"]["name"] for call in calls] == [
            "exec_command", "zbn--goals--get_goal"], calls
        outputs = [m for m in messages if m.get("role") == "tool"]
        assert [o["tool_call_id"] for o in outputs] == ["call_1", "call_2"], outputs
        assert "STREAM_TWO" in outputs[0]["content"], outputs[0]
        assert outputs[1]["content"].strip(), outputs[1]
        print("Codex -> streamed two calls -> two outputs -> streamed answer: passed")
finally:
    bridge.shutdown()
    bridge.server_close()
    upstream.shutdown()
    upstream.server_close()
