#!/usr/bin/env python3
"""Benchmark ZeroBridge startup and local end-to-end latency."""
import argparse
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socket
import statistics
import subprocess
import tempfile
import threading
import time

HERE = Path(__file__).resolve().parent.parent
REQUEST = {
    "model": "DeepSeek-V4.1-Flash-1214",
    "input": [{"type": "message", "role": "user",
               "content": [{"type": "input_text", "text": "hi"}]}],
    "stream": True,
}
STREAM_EVENTS = 8
BUF_PAYLOAD = json.dumps({"choices": [{"message": {
    "role": "assistant", "content": "x" * 4096}}]}).encode()


class Upstream(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_POST(self):
        if self.headers.get("Transfer-Encoding") == "chunked":
            data = bytearray()
            while True:
                size = int(self.rfile.readline().strip(), 16)
                if not size:
                    assert self.rfile.readline() == b"\r\n"
                    break
                data.extend(self.rfile.read(size))
                assert self.rfile.read(2) == b"\r\n"
            body = bytes(data)
        else:
            body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path.endswith("/chat/completions") and b'"stream":true' in body:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            for index in range(STREAM_EVENTS):
                event = {"choices": [{"delta": {"content": f"chunk{index}"}}]}
                self.wfile.write(b"data: " + json.dumps(event).encode() + b"\n\n")
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
            return
        payload = BUF_PAYLOAD
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def start_upstream():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def start_bridge(kind, upstream_port, tmp):
    if kind != "rust":
        raise ValueError("only the Rust transport is benchmarked; baseline-python.json is historical")
    args = [str(HERE / "zerobridge"), "--port", "0", "--port-file", str(tmp / "port"),
            "--upstream", f"http://127.0.0.1:{upstream_port}/v1"]
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if (tmp / "port").exists():
            text = (tmp / "port").read_text().strip()
            if text.isdigit():
                return proc, int(text)
        if proc.poll() is not None:
            raise RuntimeError(proc.communicate())
        time.sleep(0.002)
    raise RuntimeError("timed out waiting for port")


def stop_bridge(proc, port):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        with socket.socket() as sock:
            sock.settimeout(0.1)
            if sock.connect_ex(("127.0.0.1", port)) != 0:
                break
        time.sleep(0.02)


def one_request(port, stream):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    body = json.dumps(REQUEST)
    headers = {"Content-Type": "application/json", "Authorization": "Bearer bench"}
    start = time.perf_counter()
    conn.request("POST", "/v1/responses", body=body, headers=headers)
    response = conn.getresponse()
    data = response.read()
    elapsed = time.perf_counter() - start
    conn.close()
    assert response.status == 200 and b"response.completed" in data, (response.status, data[:200])
    return elapsed


def percentile(values, pct):
    values = sorted(values)
    index = min(len(values) - 1, int(round((len(values) - 1) * pct / 100)))
    return values[index]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--kind", choices=("rust",), default="rust")
    parser.add_argument("--iterations", type=int, default=50)
    parser.add_argument("--startup", type=int, default=20)
    args = parser.parse_args()

    upstream = start_upstream()
    startup = []
    buffered = []
    streaming = []
    try:
        for _ in range(args.startup):
            with tempfile.TemporaryDirectory(prefix="zb-bench-") as tmp:
                start = time.perf_counter()
                proc, port = start_bridge(args.kind, upstream.server_port, Path(tmp))
                startup.append((time.perf_counter() - start) * 1000)
                stop_bridge(proc, port)
        with tempfile.TemporaryDirectory(prefix="zb-bench-") as tmp:
            proc, port = start_bridge(args.kind, upstream.server_port, Path(tmp))
            try:
                for _ in range(args.iterations):
                    buffered.append(one_request(port, False) * 1000)
                    streaming.append(one_request(port, True) * 1000)
            finally:
                stop_bridge(proc, port)
    finally:
        upstream.shutdown()
        upstream.server_close()

    result = {
        "kind": args.kind,
        "startup_ms": {
            "median": statistics.median(startup),
            "p95": percentile(startup, 95),
        },
        "buffered_request_ms": {
            "median": statistics.median(buffered),
            "p95": percentile(buffered, 95),
        },
        "streaming_request_ms": {
            "median": statistics.median(streaming),
            "p95": percentile(streaming, 95),
        },
    }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
