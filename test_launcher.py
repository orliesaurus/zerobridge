"""Launcher tests with a stub Codex process and a fake upstream."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import tempfile
import threading
import time
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
LAUNCHER = HERE.parent / "codex-deepseek.sh"
REQUEST = {
    "model": "DeepSeek-V4.1-Flash-1214",
    "input": [{"type": "message", "role": "user",
               "content": [{"type": "input_text", "text": "hi"}]}],
    "stream": True,
}

STUB = r'''#!/usr/bin/python3
import json, os, sys, time, urllib.request
from urllib.parse import urlsplit
args = sys.argv[1:]
base_url = None
for arg in args:
    if arg.startswith("model_providers.spark1.base_url="):
        base_url = arg.split("=", 1)[1].strip('"')
if not base_url:
    sys.exit(2)
out = os.environ["STUB_CODEX_OUT"]
with open(out + ".tmp", "w") as handle:
    json.dump({"base_url": base_url, "port": urlsplit(base_url).port, "args": args}, handle)
os.replace(out + ".tmp", out)
request = urllib.request.Request(
    base_url.rstrip("/") + "/responses",
    data=json.dumps({"model": "DeepSeek-V4.1-Flash-1214", "stream": True,
                     "input": [{"type": "message", "role": "user",
                                "content": [{"type": "input_text", "text": "stub"}]}]}).encode(),
    headers={"Content-Type": "application/json"})
try:
    with urllib.request.urlopen(request, timeout=10) as response:
        if response.status != 200 or b"response.completed" not in response.read():
            sys.exit(3)
except Exception as exc:
    with open(out + ".err", "w") as handle:
        handle.write(repr(exc))
    sys.exit(4)
release = os.environ.get("STUB_CODEX_RELEASE")
if release:
    deadline = time.monotonic() + 30
    while not os.path.exists(release) and time.monotonic() < deadline:
        time.sleep(0.05)
'''


class Upstream(BaseHTTPRequestHandler):
    requests = []

    def log_message(self, *_args):
        pass

    def do_POST(self):
        assert self.path == "/v1/chat/completions", self.path
        data = bytearray()
        while True:
            size = int(self.rfile.readline().strip(), 16)
            if not size:
                assert self.rfile.readline() == b"\r\n"
                break
            data.extend(self.rfile.read(size))
            assert self.rfile.read(2) == b"\r\n"
        self.requests.append(json.loads(data))
        payload = json.dumps({"choices": [{"message": {
            "role": "assistant", "content": "ok"}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def wait_for_file(path, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if Path(path).is_file():
            return json.loads(Path(path).read_text())
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {path}")


def wait_for_exit(proc, timeout=10):
    try:
        return proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise


def request_bridge(port):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("POST", "/v1/responses", body=json.dumps(REQUEST),
                 headers={"Content-Type": "application/json"})
    response = conn.getresponse()
    body = response.read()
    status = response.status
    conn.close()
    assert status == 200 and b"response.completed" in body, (status, body[:200])


def wait_port_closed(port, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with socket.socket() as sock:
            sock.settimeout(0.2)
            if sock.connect_ex(("127.0.0.1", port)) != 0:
                return
        time.sleep(0.05)
    raise AssertionError(f"port {port} is still listening")


def transport_processes(marker):
    out = subprocess.check_output(["ps", "-axo", "pid=,command="], text=True)
    return [line for line in out.splitlines()
            if marker in line and "zerobridge/transport.py" in line]


def write_stub(directory):
    path = Path(directory) / "codex"
    path.write_text(STUB)
    path.chmod(0o755)
    return path


def make_source_home(tmp):
    home = Path(tmp, "source-codex")
    home.mkdir(exist_ok=True)
    (home / "deepseek.config.toml").write_text("model = \"DeepSeek-V4.1-Flash-1214\"\n")


def make_env(tmp, upstream, index):
    make_source_home(tmp)
    env = os.environ.copy()
    env["PATH"] = f"{Path(tmp, 'bin')}:{env.get('PATH', '')}"
    env["ZEROBRIDGE_UPSTREAM"] = f"http://127.0.0.1:{upstream.server_port}/v1"
    env["STUB_CODEX_OUT"] = str(Path(tmp, f"codex-{index}.json"))
    env["STUB_CODEX_RELEASE"] = str(Path(tmp, f"release-{index}"))
    env["TMPDIR"] = str(Path(tmp, "tmp"))
    env["CODEX_HOME"] = str(Path(tmp, "source-codex"))
    return env


def start_upstream():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def test_two_concurrent_sessions():
    with tempfile.TemporaryDirectory(prefix="zerobridge-launcher-") as tmp:
        Path(tmp, "bin").mkdir()
        Path(tmp, "tmp").mkdir()
        write_stub(Path(tmp, "bin"))
        upstream = start_upstream()
        procs = []
        try:
            for index in (0, 1):
                env = make_env(tmp, upstream, index)
                procs.append(subprocess.Popen(
                    ["sh", str(LAUNCHER), "--stub"], env=env, cwd=tmp,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
            info = [wait_for_file(Path(tmp, f"codex-{i}.json")) for i in (0, 1)]
            ports = [item["port"] for item in info]
            assert ports[0] != ports[1] and all(p > 0 for p in ports), ports
            request_bridge(ports[0])
            request_bridge(ports[1])

            Path(tmp, "release-0").write_text("go")
            assert wait_for_exit(procs[0]) == 0
            wait_port_closed(ports[0])
            request_bridge(ports[1])

            Path(tmp, "release-1").write_text("go")
            assert wait_for_exit(procs[1]) == 0
            wait_port_closed(ports[1])
            assert not transport_processes(tmp), transport_processes(tmp)
        finally:
            for proc in procs:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=5)
            upstream.shutdown()
            upstream.server_close()


def test_failed_startup():
    with tempfile.TemporaryDirectory(prefix="zerobridge-launcher-bad-") as tmp:
        Path(tmp, "bin").mkdir()
        Path(tmp, "tmp").mkdir()
        write_stub(Path(tmp, "bin"))
        upstream = start_upstream()
        try:
            env = make_env(tmp, upstream, 0)
            env["ZEROBRIDGE_UPSTREAM"] = "ftp://invalid.example/v1"
            proc = subprocess.Popen(
                ["sh", str(LAUNCHER), "--stub"], env=env, cwd=tmp,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            code = wait_for_exit(proc, timeout=10)
            stdout, stderr = proc.communicate()
            assert code != 0, (code, stdout, stderr)
            assert "DeepSeek proxy failed to start" in stderr, stderr
            assert "upstream must be" in stderr, stderr
            assert not Path(tmp, "codex-0.json").exists()
            assert not transport_processes(tmp), transport_processes(tmp)
        finally:
            upstream.shutdown()
            upstream.server_close()


def test_signal_interruption():
    for sig, expected in ((signal.SIGTERM, 143), (signal.SIGINT, 130)):
        with tempfile.TemporaryDirectory(prefix="zerobridge-launcher-signal-") as tmp:
            Path(tmp, "bin").mkdir()
            Path(tmp, "tmp").mkdir()
            write_stub(Path(tmp, "bin"))
            upstream = start_upstream()
            try:
                env = make_env(tmp, upstream, 0)
                proc = subprocess.Popen(
                    ["sh", str(LAUNCHER), "--stub"], env=env, cwd=tmp,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                info = wait_for_file(Path(tmp, "codex-0.json"))
                port = info["port"]
                request_bridge(port)
                proc.send_signal(sig)
                code = wait_for_exit(proc, timeout=10)
                stdout, stderr = proc.communicate()
                assert code == expected, (sig, code, stdout, stderr)
                wait_port_closed(port)
                assert not transport_processes(tmp), transport_processes(tmp)
            finally:
                upstream.shutdown()
                upstream.server_close()


if __name__ == "__main__":
    test_two_concurrent_sessions()
    print("Two concurrent launcher sessions and cleanup: passed")
    test_failed_startup()
    print("Launcher failed startup: passed")
    test_signal_interruption()
    print("Launcher SIGTERM/SIGINT cleanup: passed")
