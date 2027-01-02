"""Python compatibility shim for the native ZeroBridge transport.

Tests and small local tools use ``BridgeServer`` directly. The production
transport is the Rust ``zerobridge`` binary; this module starts that binary on
an ephemeral loopback port and exposes the same small server interface.
"""
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

HERE = Path(__file__).resolve().parent
DEFAULT_UPSTREAM = 'http://spark1.tailda45c.ts.net:8888/v1'
LIMIT = 16 * 1024 * 1024 - 1
TIMEOUT = 180


class BridgeServer:
    def __init__(self, address, upstream, timeout=None, limit=None):
        if tuple(address)[0] != '127.0.0.1':
            raise ValueError('ZeroBridge binds loopback only')
        self.upstream = upstream
        self._tmp = tempfile.TemporaryDirectory(prefix='zerobridge-test-')
        self._port_file = Path(self._tmp.name, 'port')
        self._port = int(address[1])
        self._upstream_url = upstream.geturl()
        self.server_port = self._port
        self._timeout = timeout
        self._limit = limit
        self._start()

    def _start(self):
        args = [str(HERE / 'zerobridge'), '--port', str(self._port),
                '--port-file', str(self._port_file),
                '--upstream', self._upstream_url]
        if self._timeout is not None:
            args += ['--timeout', str(self._timeout)]
        if self._limit is not None:
            args += ['--limit', str(self._limit)]
        self._proc = subprocess.Popen(args + ['--log-stdout'], stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL, text=True)
        if self._proc.stdout is not None:
            self._proc.stdout.reconfigure(line_buffering=True)
        self._log_lines = []
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if self._port_file.is_file():
                text = self._port_file.read_text().strip()
                if text.isdigit():
                    self.server_port = int(text)
                    self._start_log_reader()
                    return
            if self._proc.poll() is not None:
                _, err = self._proc.communicate()
                self._tmp.cleanup()
                raise RuntimeError(err.strip() or 'zerobridge failed to start')
            time.sleep(0.01)
        self._proc.kill()
        self._proc.wait()
        self._tmp.cleanup()
        raise RuntimeError('timed out waiting for zerobridge')

    def _start_log_reader(self):
        def read_logs():
            try:
                for line in self._proc.stdout:
                    self._log_lines.append(line)
                    print(line, end='', file=sys.stderr, flush=True)
            except (OSError, ValueError):
                pass
        threading.Thread(target=read_logs, daemon=True).start()

    def serve_forever(self):
        while self._proc.poll() is None:
            time.sleep(0.05)

    def shutdown(self):
        if self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._proc.kill()
                self._proc.wait()

    def server_close(self):
        self.shutdown()
        if self._proc.stdout is not None:
            try:
                self._proc.stdout.close()
            except OSError:
                pass
        self._tmp.cleanup()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.server_close()
