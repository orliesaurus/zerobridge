"""Exercise a harmless Codex tool call through the bridge and real spark1."""
import os
from pathlib import Path
import subprocess
import tempfile
import threading
from urllib.parse import urlsplit
from transport import BridgeServer

bridge = BridgeServer(('127.0.0.1', 0), urlsplit('http://spark1.tailda45c.ts.net:8888/v1'))
threading.Thread(target=bridge.serve_forever, daemon=True).start()
try:
    with tempfile.TemporaryDirectory(prefix='zerobridge-live-', ignore_cleanup_errors=True) as tmp:
        Path(tmp, 'config.toml').write_text(
            'model = "DeepSeek-V4.1-Flash-1214"\nmodel_provider = "spark1"\n'
            'web_search = "disabled"\n[features]\nremote_plugin = false\n'
            '[model_providers.spark1]\nname = "spark1"\n'
            f'base_url = "http://127.0.0.1:{bridge.server_port}/v1"\n'
            'request_max_retries = 0\nstream_max_retries = 0\n'
        )
        env = os.environ.copy()
        env['CODEX_HOME'] = tmp
        prompt = ('Use the exec_command tool to run exactly `printf ZEROBRIDGE_TOOL_OK`. '
                  'Then reply with the exact output from the command and nothing else.')
        run = subprocess.run(['codex', 'exec', '--skip-git-repo-check', '--ephemeral', prompt],
                             cwd=tmp, env=env, capture_output=True, text=True, timeout=300)
        assert run.returncode == 0, (run.stdout, run.stderr)
        assert 'exec_command' in run.stderr, (run.stdout, run.stderr)
        assert 'ZEROBRIDGE_TOOL_OK' in run.stdout, (run.stdout, run.stderr)
        print('Live Codex tool call and final response through spark1: passed')
finally:
    bridge.shutdown()
    bridge.server_close()
