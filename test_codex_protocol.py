"""Exercise Codex's Responses stream and tool-result protocol with a local fixture."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time

requests = []


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        request = json.loads(self.rfile.read(length))
        requests.append(request)
        if len(requests) == 1:
            item = {
                "type": "function_call", "id": "fc_1", "call_id": "call_1",
                "name": "exec_command", "status": "completed",
                "arguments": json.dumps({"cmd": "printf BRIDGE_OK", "yield_time_ms": 10000}),
            }
        else:
            item = {
                "type": "message", "id": "msg_2", "role": "assistant", "status": "completed",
                "content": [{"type": "output_text", "text": "OK", "annotations": []}],
            }
        response = {
            "id": f"resp_{len(requests)}", "object": "response", "created_at": int(time.time()),
            "status": "completed", "output": [item],
            "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
        }
        events = [
            {"type": "response.created", "response": {
                "id": response["id"], "object": "response", "status": "in_progress", "output": []}},
            {"type": "response.output_item.done", "output_index": 0, "item": item},
            {"type": "response.completed", "response": response},
        ]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for event in events:
            payload = f"event: {event['type']}\ndata: {json.dumps(event)}\n\n"
            self.wfile.write(payload.encode())
            self.wfile.flush()


server = HTTPServer(("127.0.0.1", 0), Fixture)
thread = threading.Thread(target=server.serve_forever, daemon=True)
thread.start()
try:
    with tempfile.TemporaryDirectory(prefix="zerobridge-codex-", ignore_cleanup_errors=True) as tmp:
        Path(tmp, "config.toml").write_text(
            'model = "DeepSeek-V4.1-Flash-1214"\nmodel_provider = "fixture"\n'
            'web_search = "disabled"\n[features]\nremote_plugin = false\n'
            '[model_providers.fixture]\nname = "fixture"\n'
            f'base_url = "http://127.0.0.1:{server.server_port}/v1"\n'
            'request_max_retries = 0\nstream_max_retries = 0\n'
        )
        env = os.environ.copy()
        env["CODEX_HOME"] = tmp
        result = subprocess.run(
            ["codex", "exec", "--skip-git-repo-check", "--ephemeral", "Use a tool"],
            cwd=tmp, env=env, capture_output=True, text=True, timeout=25,
        )
        assert result.returncode == 0 and result.stdout.strip() == "OK", result.stderr
        assert len(requests) == 2, len(requests)
        returned = requests[1]["input"]
        calls = [x for x in returned if x.get("type") == "function_call"]
        outputs = [x for x in returned if x.get("type") == "function_call_output"]
        assert len(calls) == 1 and calls[0]["call_id"] == "call_1", calls
        assert len(outputs) == 1 and outputs[0]["call_id"] == "call_1", outputs
        assert "BRIDGE_OK" in json.dumps(outputs[0]["output"]), outputs
        if os.environ.get("ZERO_SHOW_STRUCTURE"):
            print("Tool output type:", type(outputs[0]["output"]).__name__)
        print("Codex Responses fixture: tool call and output passed")
finally:
    server.shutdown()
    server.server_close()
