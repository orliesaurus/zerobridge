"""Run real Codex through both ZeroLang converters and a fake Chat endpoint."""
from http.server import BaseHTTPRequestHandler, HTTPServer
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
        assert self.path == '/v1/chat/completions', self.path
        assert self.headers.get('Transfer-Encoding') == 'chunked'
        data = bytearray()
        while True:
            size = int(self.rfile.readline().strip(), 16)
            if not size:
                assert self.rfile.readline() == b'\r\n'
                break
            data.extend(self.rfile.read(size))
            assert self.rfile.read(2) == b'\r\n'
        request = json.loads(data)
        requests.append(request)
        if len(requests) == 1:
            message = {'role': 'assistant', 'content': None, 'tool_calls': [
                {'id': 'call_1', 'type': 'function', 'function': {'name': 'exec_command',
                 'arguments': json.dumps({'cmd': 'printf BRIDGE_OK', 'yield_time_ms': 10000})}}]}
        else:
            message = {'role': 'assistant', 'content': 'OK'}
        payload = json.dumps({'choices': [{'message': message}]}).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

upstream = HTTPServer(('127.0.0.1', 0), Upstream)
threading.Thread(target=upstream.serve_forever, daemon=True).start()
bridge = BridgeServer(('127.0.0.1', 0), urlsplit(f'http://127.0.0.1:{upstream.server_port}/v1'))
threading.Thread(target=bridge.serve_forever, daemon=True).start()
try:
    with tempfile.TemporaryDirectory(prefix='zerobridge-integration-', ignore_cleanup_errors=True) as tmp:
        Path(tmp, 'config.toml').write_text(
            'model = "DeepSeek-V4.1-Flash-1214"\nmodel_provider = "fixture"\n'
            'web_search = "disabled"\n[features]\nremote_plugin = false\n'
            '[model_providers.fixture]\nname = "fixture"\n'
            f'base_url = "http://127.0.0.1:{bridge.server_port}/v1"\n'
            'request_max_retries = 0\nstream_max_retries = 0\n'
        )
        env = os.environ.copy()
        env['CODEX_HOME'] = tmp
        run = subprocess.run(['codex', 'exec', '--skip-git-repo-check', '--ephemeral', 'Use a tool'],
                             cwd=tmp, env=env, capture_output=True, text=True, timeout=40)
        assert run.returncode == 0 and run.stdout.strip() == 'OK', (run.stdout, run.stderr)
        assert len(requests) == 2, requests
        if os.environ.get('ZERO_SHOW_TOOL_SHAPES'):
            print('Converted tool names:', [tool['function']['name'] for tool in requests[0]['tools']])
        assert any(tool['function']['name'] == 'exec_command' for tool in requests[0]['tools'])
        history = requests[1]['messages']
        calls = [m for m in history if m.get('tool_calls')]
        outputs = [m for m in history if m.get('role') == 'tool']
        assert len(calls) == 1 and calls[0]['tool_calls'][0]['id'] == 'call_1', calls
        assert len(outputs) == 1 and outputs[0]['tool_call_id'] == 'call_1', outputs
        assert 'BRIDGE_OK' in outputs[0]['content'], outputs
        print('Codex -> ZeroLang -> Chat fixture -> tool -> ZeroLang -> Codex: passed')
finally:
    bridge.shutdown()
    bridge.server_close()
    upstream.shutdown()
    upstream.server_close()
