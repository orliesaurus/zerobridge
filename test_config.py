"""Configuration tests: model forwarding, upstream URL precedence, and catalog."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
from urllib.parse import urlsplit

from transport import BridgeServer

HERE = Path(__file__).resolve().parent
LAUNCHER = HERE.parent / "codex-deepseek.sh"
TOKEN = "Bearer SECRET_CONFIG_TOKEN"
DEFAULT_MODEL = "DeepSeek-V4.1-Flash-1214"


def read_chunked_request(handler):
    data = bytearray()
    while True:
        size = int(handler.rfile.readline().strip(), 16)
        if not size:
            assert handler.rfile.readline() == b"\r\n"
            return bytes(data)
        data.extend(handler.rfile.read(size))
        assert handler.rfile.read(2) == b"\r\n"


class Upstream(ThreadingHTTPServer):
    def __init__(self):
        self.requests = []
        super().__init__(("127.0.0.1", 0), UpstreamHandler)


class UpstreamHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_POST(self):
        assert self.path == "/v1/chat/completions", self.path
        body = json.loads(read_chunked_request(self))
        self.server.requests.append({
            "body": body,
            "authorization": self.headers.get("Authorization"),
        })
        payload = json.dumps({"choices": [{"message": {
            "role": "assistant", "content": "OK"}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def start_upstream():
    server = Upstream()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def responses_request(model=DEFAULT_MODEL):
    payload = {
        "model": model,
        "input": [{"type": "message", "role": "user",
                   "content": [{"type": "input_text", "text": "hi"}]}],
        "stream": True,
    }
    return payload


def post_bridge(port, payload=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    body = json.dumps(responses_request() if payload is None else payload)
    request_headers = {"Content-Type": "application/json", "Authorization": TOKEN}
    if headers:
        request_headers.update(headers)
    conn.request("POST", "/v1/responses", body=body, headers=request_headers)
    response = conn.getresponse()
    data = response.read()
    status = response.status
    conn.close()
    return status, data


def wait_for_port(port_file, proc, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if Path(port_file).is_file():
            text = Path(port_file).read_text().strip()
            if text.isdigit():
                return int(text)
        if proc.poll() is not None:
            out, err = proc.communicate()
            raise AssertionError((proc.returncode, out, err))
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for port file {port_file}")


def wait_port_closed(port, timeout=5):
    import socket
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with socket.socket() as sock:
            sock.settimeout(0.2)
            if sock.connect_ex(("127.0.0.1", port)) != 0:
                return
        time.sleep(0.05)
    raise AssertionError(f"port {port} still listening")


def start_transport(tmp, env_extra=None, args_extra=None):
    port_file = Path(tmp, f"port-{time.monotonic_ns()}")
    env = os.environ.copy()
    env.pop("ZEROBRIDGE_UPSTREAM", None)
    if env_extra:
        env.update(env_extra)
    args = ["/usr/bin/python3", str(HERE / "transport.py"), "--port", "0",
            "--port-file", str(port_file)]
    if args_extra:
        args.extend(args_extra)
    proc = subprocess.Popen(args, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)
    port = wait_for_port(port_file, proc)
    return proc, port


def stop_transport(proc, port):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    if port:
        wait_port_closed(port)
    return proc.communicate()


def test_model_forwarding_and_auth():
    upstream = start_upstream()
    with tempfile.TemporaryDirectory(prefix="zerobridge-config-") as tmp:
        proc, port = start_transport(
            tmp, env_extra={"ZEROBRIDGE_UPSTREAM": f"http://127.0.0.1:{upstream.server_port}/v1"})
        try:
            models = [DEFAULT_MODEL, "custom-model", 'model "quoted" \\ slash 😀']
            for model in models:
                status, body = post_bridge(port, responses_request(model))
                assert status == 200 and b"response.completed" in body, (model, status, body[:200])
            assert [item["body"]["model"] for item in upstream.requests] == models
            assert all(item["authorization"] == TOKEN for item in upstream.requests)
            assert all(item["body"]["stream"] is True for item in upstream.requests)
            before = len(upstream.requests)
            for bad in ({k: v for k, v in responses_request().items() if k != "model"},
                        responses_request(""), responses_request(7)):
                status, body = post_bridge(port, bad)
                assert status == 400, (bad, status, body[:200])
            assert len(upstream.requests) == before
        finally:
            stdout, stderr = stop_transport(proc, port)
        assert "SECRET_CONFIG_TOKEN" not in stderr, stderr
        assert "SECRET_CONFIG_TOKEN" not in stdout, stdout
    upstream.shutdown()
    upstream.server_close()


def test_upstream_precedence_and_validation():
    import transport
    assert transport.DEFAULT_UPSTREAM == "http://spark1.tailda45c.ts.net:8888/v1"
    upstream_a = start_upstream()
    upstream_b = start_upstream()
    url_a = f"http://127.0.0.1:{upstream_a.server_port}/v1"
    url_b = f"http://127.0.0.1:{upstream_b.server_port}/v1"
    try:
        with tempfile.TemporaryDirectory(prefix="zerobridge-config-url-") as tmp:
            proc, port = start_transport(tmp, env_extra={"ZEROBRIDGE_UPSTREAM": url_a})
            try:
                status, body = post_bridge(port)
                assert status == 200 and b"response.completed" in body, (status, body[:200])
            finally:
                stop_transport(proc, port)
            assert len(upstream_a.requests) == 1 and not upstream_b.requests

            proc, port = start_transport(
                tmp, env_extra={"ZEROBRIDGE_UPSTREAM": url_a},
                args_extra=["--upstream", url_b])
            try:
                status, body = post_bridge(port)
                assert status == 200 and b"response.completed" in body, (status, body[:200])
            finally:
                stop_transport(proc, port)
            assert len(upstream_a.requests) == 1 and len(upstream_b.requests) == 1

            bad_urls = ["ftp://invalid.example/v1", "http://user:pass@127.0.0.1/v1",
                        "http://127.0.0.1/v1?x=1", "http://127.0.0.1/v1#frag"]
            for bad in bad_urls:
                port_file = Path(tmp, f"bad-port-{time.monotonic_ns()}")
                env = os.environ.copy()
                env["ZEROBRIDGE_UPSTREAM"] = bad
                run = subprocess.run(
                    ["/usr/bin/python3", str(HERE / "transport.py"), "--port", "0",
                     "--port-file", str(port_file)],
                    env=env, capture_output=True, text=True, timeout=10)
                assert run.returncode != 0, (bad, run.returncode)
                assert "upstream must be an http(s) base URL" in run.stderr, run.stderr
                assert not port_file.exists() or not port_file.read_text().strip()

            port_file = Path(tmp, "bad-cli-port")
            env = os.environ.copy()
            env["ZEROBRIDGE_UPSTREAM"] = url_a
            run = subprocess.run(
                ["/usr/bin/python3", str(HERE / "transport.py"), "--port", "0",
                 "--port-file", str(port_file), "--upstream", "ftp://invalid.example/v1"],
                env=env, capture_output=True, text=True, timeout=10)
            assert run.returncode != 0 and "upstream must be" in run.stderr, run.stderr
            assert len(upstream_a.requests) == 1
    finally:
        upstream_a.shutdown()
        upstream_a.server_close()
        upstream_b.shutdown()
        upstream_b.server_close()


def test_catalog_and_launcher_catalog():
    catalog = json.loads(Path(HERE / "model-catalog.json").read_text())
    assert [model["slug"] for model in catalog["models"]] == [DEFAULT_MODEL]
    assert "DeepSeek" in catalog["models"][0]["display_name"]

    stub = """#!/usr/bin/python3
import json, os, sys
with open(os.environ["STUB_ARGS_OUT"], "w") as handle:
    json.dump(sys.argv[1:], handle)
"""
    upstream = start_upstream()
    try:
        with tempfile.TemporaryDirectory(prefix="zerobridge-config-catalog-") as tmp:
            bin_dir = Path(tmp, "bin")
            bin_dir.mkdir()
            codex = bin_dir / "codex"
            codex.write_text(stub)
            codex.chmod(0o755)
            Path(tmp, "tmp").mkdir()
            source_home = Path(tmp, "source-codex")
            source_home.mkdir()
            (source_home / "deepseek.config.toml").write_text("model = \"DeepSeek-V4.1-Flash-1214\"\n")
            env = os.environ.copy()
            env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
            env["TMPDIR"] = str(Path(tmp, "tmp"))
            env["CODEX_HOME"] = str(source_home)
            env["ZEROBRIDGE_UPSTREAM"] = f"http://127.0.0.1:{upstream.server_port}/v1"
            env["STUB_ARGS_OUT"] = str(Path(tmp, "args.json"))

            def run_launcher(extra_env=None):
                args_path = Path(tmp, "args.json")
                if args_path.exists():
                    args_path.unlink()
                run_env = env.copy()
                if extra_env:
                    run_env.update(extra_env)
                run = subprocess.run(
                    ["sh", str(LAUNCHER), "--stub"], env=run_env, cwd=tmp,
                    capture_output=True, text=True, timeout=20)
                args = json.loads(args_path.read_text()) if args_path.exists() else None
                return run, args

            run, args = run_launcher()
            assert run.returncode == 0, (run.stdout, run.stderr)
            catalog_arg = next(a for a in args if a.startswith("model_catalog_json="))
            assert json.loads(catalog_arg.split("=", 1)[1]) == str(HERE / "model-catalog.json")

            custom = Path(tmp, "custom-catalog.json")
            custom.write_text(json.dumps({"models": [{"slug": "custom-model"}]}))
            run, args = run_launcher({"ZEROBRIDGE_MODEL_CATALOG": str(custom)})
            assert run.returncode == 0, (run.stdout, run.stderr)
            catalog_arg = next(a for a in args if a.startswith("model_catalog_json="))
            assert json.loads(catalog_arg.split("=", 1)[1]) == str(custom)

            run, args = run_launcher({"ZEROBRIDGE_MODEL_CATALOG": str(Path(tmp, "missing.json"))})
            assert run.returncode != 0 and "Model catalog not found" in run.stderr, run.stderr
            assert args is None
    finally:
        upstream.shutdown()
        upstream.server_close()


def test_codex_model_override():
    upstream = start_upstream()
    bridge = BridgeServer(("127.0.0.1", 0), urlsplit(
        f"http://127.0.0.1:{upstream.server_port}/v1"))
    threading.Thread(target=bridge.serve_forever, daemon=True).start()
    try:
        with tempfile.TemporaryDirectory(prefix="zerobridge-config-codex-") as tmp:
            Path(tmp, "config.toml").write_text(
                'model = "custom-model"\nmodel_provider = "fixture"\n'
                'web_search = "disabled"\n[features]\nremote_plugin = false\n'
                '[model_providers.fixture]\nname = "fixture"\n'
                f'base_url = "http://127.0.0.1:{bridge.server_port}/v1"\n'
                'request_max_retries = 0\nstream_max_retries = 0\n')
            env = os.environ.copy()
            env["CODEX_HOME"] = tmp
            run = subprocess.run(
                ["codex", "exec", "--skip-git-repo-check", "--ephemeral", "Say OK"],
                cwd=tmp, env=env, capture_output=True, text=True, timeout=30)
            assert run.returncode == 0 and run.stdout.strip() == "OK", (run.stdout, run.stderr)
            assert len(upstream.requests) == 1
            assert upstream.requests[0]["body"]["model"] == "custom-model"
    finally:
        bridge.shutdown()
        bridge.server_close()
        upstream.shutdown()
        upstream.server_close()


test_model_forwarding_and_auth()
print("Model forwarding and credential safety: passed")
test_upstream_precedence_and_validation()
print("Upstream URL precedence and validation: passed")
test_catalog_and_launcher_catalog()
print("Model catalog and launcher catalog override: passed")
test_codex_model_override()
print("Explicit Codex model override: passed")
