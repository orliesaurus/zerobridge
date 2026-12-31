"""Run real Codex through both converters with a namespaced tool round trip."""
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
                {'id': 'call_1', 'type': 'function', 'function': {
                    'name': 'zbn--goals--get_goal', 'arguments': '{}'}}]}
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
    with tempfile.TemporaryDirectory(prefix='zerobridge-namespace-', ignore_cleanup_errors=True) as tmp:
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
        names = [tool['function']['name'] for tool in requests[0]['tools']]
        assert 'exec_command' in names, names
        assert 'zbn--goals--get_goal' in names, names
        assert all(tool['type'] == 'function' for tool in requests[0]['tools'])
        messages = requests[1]['messages']
        calls = [call for message in messages for call in message.get('tool_calls', [])]
        assert any(call['id'] == 'call_1' and call['function']['name'] == 'zbn--goals--get_goal'
                   for call in calls), calls
        outputs = [message for message in messages
                   if message.get('role') == 'tool' and message.get('tool_call_id') == 'call_1']
        assert len(outputs) == 1 and isinstance(outputs[0]['content'], str), outputs
        assert outputs[0]['content'].strip(), outputs
        print('Codex -> ZeroLang namespace mapping -> tool output -> next answer: passed')
finally:
    bridge.shutdown()
    bridge.server_close()
    upstream.shutdown()
    upstream.server_close()
