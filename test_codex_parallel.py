"""Run real Codex through both converters with two tool calls in one turn."""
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
                    'name': 'exec_command',
                    'arguments': json.dumps({'cmd': 'printf PARALLEL_ONE', 'yield_time_ms': 10000})}},
                {'id': 'call_2', 'type': 'function', 'function': {
                    'name': 'zbn--goals--get_goal', 'arguments': '{}'}},
            ]}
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
    with tempfile.TemporaryDirectory(prefix='zerobridge-parallel-', ignore_cleanup_errors=True) as tmp:
        Path(tmp, 'config.toml').write_text(
            'model = "DeepSeek-V4.1-Flash-1214"\nmodel_provider = "fixture"\n'
            'web_search = "disabled"\n[features]\nremote_plugin = false\n'
            '[model_providers.fixture]\nname = "fixture"\n'
            f'base_url = "http://127.0.0.1:{bridge.server_port}/v1"\n'
            'request_max_retries = 0\nstream_max_retries = 0\n'
        )
        env = os.environ.copy()
        env['CODEX_HOME'] = tmp
        run = subprocess.run(['codex', 'exec', '--skip-git-repo-check', '--ephemeral', 'Use tools'],
                             cwd=tmp, env=env, capture_output=True, text=True, timeout=40)
        assert run.returncode == 0 and run.stdout.strip() == 'OK', (run.stdout, run.stderr)
        assert len(requests) == 2, requests
        assert requests[0].get('parallel_tool_calls') is True, requests[0]
        messages = requests[1]['messages']
        assistant = [message for message in messages if message.get('tool_calls')]
        assert len(assistant) == 1, assistant
        calls = assistant[0]['tool_calls']
        assert [call['id'] for call in calls] == ['call_1', 'call_2'], calls
        assert [call['function']['name'] for call in calls] == [
            'exec_command', 'zbn--goals--get_goal'], calls
        outputs = [message for message in messages if message.get('role') == 'tool']
        assert [output['tool_call_id'] for output in outputs] == ['call_1', 'call_2'], outputs
        assert 'PARALLEL_ONE' in outputs[0]['content'], outputs[0]
        assert outputs[1]['content'].strip(), outputs[1]
        print('Codex -> two calls -> two outputs -> next answer: passed')
finally:
    bridge.shutdown()
    bridge.server_close()
    upstream.shutdown()
    upstream.server_close()
