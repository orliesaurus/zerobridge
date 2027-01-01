"""Negative and boundary tests for the bridge transport."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import contextlib
import http.client
import io
import json
import os
import socket
import subprocess
import threading
import time
from urllib.parse import urlsplit

from transport import BridgeServer

TOKEN = "Bearer SECRET_TOKEN_123"
PROMPT = "SECRET_PROMPT_TEXT"
BASE_REQUEST = {
    "model": "DeepSeek-V4.1-Flash-1214",
    "input": [{"type": "message", "role": "user",
               "content": [{"type": "input_text", "text": PROMPT}]}],
    "stream": True,
}


def read_chunked_request(handler):
    data = bytearray()
    while True:
        size = int(handler.rfile.readline().strip(), 16)
        if not size:
            assert handler.rfile.readline() == b"\r\n"
            return bytes(data)
        data.extend(handler.rfile.read(size))
        assert handler.rfile.read(2) == b"\r\n"


def make_upstream(script):
    class Upstream(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            assert self.path == "/v1/chat/completions", self.path
            script(self, json.loads(read_chunked_request(self)))

    return ThreadingHTTPServer(("127.0.0.1", 0), Upstream)


def start_bridge(upstream_port):
    bridge = BridgeServer(("127.0.0.1", 0), urlsplit(
        f"http://127.0.0.1:{upstream_port}/v1"))
    threading.Thread(target=bridge.serve_forever, daemon=True).start()
    return bridge


def stop(upstream, bridge):
    bridge.shutdown()
    bridge.server_close()
    if upstream is not None:
        upstream.shutdown()
        upstream.server_close()
    wait_no_converters()


def converter_children():
    out = subprocess.check_output(["ps", "-axo", "pid=,ppid=,command="], text=True)
    pid = str(os.getpid())
    return [line for line in out.splitlines()
            if len(line.split(None, 2)) == 3
            and line.split(None, 2)[1] == pid
            and "response-stream-convert" in line.split(None, 2)[2]]


def wait_no_converters(timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not converter_children():
            return
        time.sleep(0.05)
    raise AssertionError(converter_children())


def post(bridge, payload=None, headers=None, raw=None):
    conn = http.client.HTTPConnection("127.0.0.1", bridge.server_port, timeout=10)
    body = raw if raw is not None else json.dumps(BASE_REQUEST if payload is None else payload)
    request_headers = {"Content-Type": "application/json", "Authorization": TOKEN}
    if headers:
        request_headers.update(headers)
    conn.request("POST", "/v1/responses", body=body, headers=request_headers)
    response = conn.getresponse()
    data = response.read()
    status = response.status
    conn.close()
    return status, data.decode("utf-8", "replace")


def parse_sse(data):
    events = []
    for block in data.split("\n\n"):
        if not block.strip():
            continue
        lines = block.splitlines()
        payload = None
        for line in lines:
            if line.startswith("data:"):
                payload = line[5:].lstrip(" ")
        if payload:
            events.append(json.loads(payload))
    return events


def raw_post(port, headers, body):
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(headers.encode() + b"\r\n\r\n" + body)
        sock.shutdown(socket.SHUT_WR)
        chunks = []
        while True:
            part = sock.recv(4096)
            if not part:
                break
            chunks.append(part)
    return b"".join(chunks).decode("utf-8", "replace")


def test_upstream_status_and_safe_logs():
    for status, category in ((401, "authentication"), (403, "authentication"),
                             (429, "rate limit"), (500, "server error")):
        def script(handler, _body, status=status):
            handler.send_response(status)
            body = b"SECRET_UPSTREAM_BODY"
            handler.send_header("Content-Type", "text/plain")
            handler.send_header("Content-Length", str(len(body)))
            handler.end_headers()
            handler.wfile.write(body)

        upstream = make_upstream(script)
        threading.Thread(target=upstream.serve_forever, daemon=True).start()
        bridge = start_bridge(upstream.server_port)
        try:
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                status_code, body = post(bridge)
            assert status_code == status, (status, status_code, body)
            assert category in body and f"HTTP {status}" in body, body
            log = stderr.getvalue()
            for secret in (TOKEN, "SECRET_TOKEN_123", PROMPT, "SECRET_UPSTREAM_BODY"):
                assert secret not in body and secret not in log, (secret, body, log)
            assert f"HTTP {status}" in log, log
        finally:
            stop(upstream, bridge)


def test_connection_failure_and_timeout():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        closed_port = sock.getsockname()[1]
    bridge = start_bridge(closed_port)
    try:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            status, body = post(bridge)
        assert status == 502 and "connection failed" in body.lower(), (status, body)
        assert "SECRET_TOKEN_123" not in stderr.getvalue()
    finally:
        stop(None, bridge)

    import transport
    old_timeout = transport.TIMEOUT

    def slow(handler, _body):
        time.sleep(1.2)
        payload = json.dumps({"choices": [{"message": {
            "role": "assistant", "content": "late"}}]}).encode()
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(payload)))
        handler.end_headers()
        handler.wfile.write(payload)

    transport.TIMEOUT = 0.3
    upstream = make_upstream(slow)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    bridge = start_bridge(upstream.server_port)
    try:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            status, body = post(bridge)
        assert status == 504 and "timed out" in body.lower(), (status, body)
        assert "timeout" in stderr.getvalue()
    finally:
        transport.TIMEOUT = old_timeout
        stop(upstream, bridge)


def test_buffered_response_validation():
    cases = [
        ("malformed", b"{bad", 502, "Malformed upstream response"),
        ("nontext", json.dumps({"choices": [{"message": {
            "role": "assistant", "content": [{"type": "text", "text": "x"}]}}]}).encode(),
         502, "Unsupported upstream response content"),
        ("multi", json.dumps({"choices": [
            {"message": {"role": "assistant", "content": "a"}},
            {"message": {"role": "assistant", "content": "b"}}]}).encode(),
         502, "Malformed upstream response"),
        ("partialusage", json.dumps({"choices": [{"message": {
            "role": "assistant", "content": "a"}}],
            "usage": {"prompt_tokens": 1}}).encode(),
         502, "Malformed upstream response usage"),
        ("badtool", json.dumps({"choices": [{"message": {
            "role": "assistant", "content": None,
            "tool_calls": [{"id": "c", "type": "function",
                            "function": {"name": "f"}}]}}]}).encode(),
         502, "Malformed upstream response"),
        ("missingusage", json.dumps({"choices": [{"message": {
            "role": "assistant", "content": "ok"}}]}).encode(), 200, None),
    ]
    for name, payload, expected_status, expected_message in cases:
        def script(handler, _body, payload=payload):
            handler.send_response(200)
            handler.send_header("Content-Type", "application/json")
            handler.send_header("Content-Length", str(len(payload)))
            handler.end_headers()
            handler.wfile.write(payload)

        upstream = make_upstream(script)
        threading.Thread(target=upstream.serve_forever, daemon=True).start()
        bridge = start_bridge(upstream.server_port)
        try:
            status, body = post(bridge)
            assert status == expected_status, (name, status, body)
            if expected_message:
                assert expected_message in body, (name, body)
            else:
                events = parse_sse(body)
                assert events[-1]["type"] == "response.completed"
                assert "usage" not in events[-1]["response"], events[-1]
        finally:
            stop(upstream, bridge)

    import transport
    old_limit = transport.LIMIT
    transport.LIMIT = 500
    big = json.dumps({"choices": [{"message": {
        "role": "assistant", "content": "x" * 1000}}]}).encode()
    upstream = make_upstream(lambda handler, _body: (
        handler.send_response(200),
        handler.send_header("Content-Type", "application/json"),
        handler.send_header("Content-Length", str(len(big))),
        handler.end_headers(),
        handler.wfile.write(big)))
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    bridge = start_bridge(upstream.server_port)
    try:
        status, body = post(bridge)
        assert status == 502 and "too large" in body.lower(), (status, body)
    finally:
        transport.LIMIT = old_limit
        stop(upstream, bridge)


def test_request_validation_and_escaping():
    received = []

    def script(handler, body):
        received.append(body)
        payload = json.dumps({"choices": [{"message": {
            "role": "assistant", "content": "ok"}}]}).encode()
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(payload)))
        handler.end_headers()
        handler.wfile.write(payload)

    upstream = make_upstream(script)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    bridge = start_bridge(upstream.server_port)
    bad_requests = [
        {**BASE_REQUEST, "stream": False},
        {k: v for k, v in BASE_REQUEST.items() if k != "stream"},
        {k: v for k, v in BASE_REQUEST.items() if k != "model"},
        {**BASE_REQUEST, "model": 7},
        {k: v for k, v in BASE_REQUEST.items() if k != "input"},
        {**BASE_REQUEST, "input": "hello"},
        {**BASE_REQUEST, "input": [{"type": "bogus"}]},
        {**BASE_REQUEST, "input": [{"type": "message", "role": "bogus",
                                    "content": [{"type": "input_text", "text": "x"}]}]},
        {**BASE_REQUEST, "input": [{"type": "message", "role": "user", "content": "x"}]},
        {**BASE_REQUEST, "input": [{"type": "message", "role": "user",
                                    "content": [{"type": "input_image", "image_url": "x"}]}]},
        {**BASE_REQUEST, "input": [{"type": "function_call", "call_id": "c",
                                    "name": "f", "arguments": {}}]},
        {**BASE_REQUEST, "input": [{"type": "function_call_output", "call_id": "c",
                                    "output": {"x": 1}}]},
        {**BASE_REQUEST, "tools": {}},
        {**BASE_REQUEST, "tools": [{"type": "bogus", "name": "x"}]},
        {**BASE_REQUEST, "tools": [{"type": "namespace", "name": "ns", "tools": [
            {"type": "bogus", "name": "x"}]}]},
    ]
    try:
        for request in bad_requests:
            status, body = post(bridge, request)
            assert status == 400, (request, status, body)
        assert received == []
        status, body = post(bridge, raw="{bad")
        assert status == 400 and "Invalid JSON" in body, (status, body)
        assert received == []

        escaped = {
            "model": "DeepSeek-V4.1-Flash-1214",
            "stream": True,
            "input": [
                {"type": "message", "role": "user",
                 "content": [{"type": "input_text", "text": "quotes \" \\ newline\nemoji 😀"}]},
                {"type": "function_call", "call_id": "c1", "name": "exec_command",
                 "arguments": "{\"cmd\":\"printf \\\"x\\\"\"}"},
                {"type": "function_call_output", "call_id": "c1",
                 "output": "line1\nline2 \"quoted\" \\"},
            ],
        }
        status, body = post(bridge, escaped)
        assert status == 200 and "response.completed" in body, (status, body)
        assert len(received) == 1
        messages = received[0]["messages"]
        assert messages[0]["content"][0]["text"] == "quotes \" \\ newline\nemoji 😀"
        assert messages[1]["tool_calls"][0]["function"]["arguments"] == "{\"cmd\":\"printf \\\"x\\\"\"}"
        assert messages[2]["content"] == "line1\nline2 \"quoted\" \\"
    finally:
        stop(upstream, bridge)

    import transport
    old_limit = transport.LIMIT
    transport.LIMIT = 256
    upstream = make_upstream(script)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    bridge = start_bridge(upstream.server_port)
    try:
        status, body = post(bridge, raw="x" * 300)
        assert status == 413, (status, body)
        response = raw_post(bridge.server_port,
                            "POST /v1/responses HTTP/1.1\r\nHost: x\r\n"
                            "Content-Length: 100\r\n\r\n", b"12345")
        assert "400" in response and "Incomplete request" in response, response
    finally:
        transport.LIMIT = old_limit
        stop(upstream, bridge)


def test_converter_timeout_classification():
    import transport
    upstream = make_upstream(lambda handler, _body: None)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    bridge = start_bridge(upstream.server_port)
    original = transport.subprocess.run

    def fake_run(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], kwargs.get("timeout", 1))

    try:
        transport.subprocess.run = fake_run
        status, body = post(bridge)
        assert status == 504 and "conversion timed out" in body.lower(), (status, body)
    finally:
        transport.subprocess.run = original
        stop(upstream, bridge)


def test_converter_exit_and_truncated_upstream():
    import transport
    state = {"truncated": True}

    def script(handler, _body):
        if state["truncated"]:
            handler.send_response(200)
            handler.send_header("Content-Type", "application/json")
            handler.send_header("Content-Length", "100")
            handler.end_headers()
            handler.wfile.write(b"{\"choices\":")
            return
        payload = json.dumps({"choices": [{"message": {
            "role": "assistant", "content": "ok"}}]}).encode()
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(payload)))
        handler.end_headers()
        handler.wfile.write(payload)

    upstream = make_upstream(script)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    bridge = start_bridge(upstream.server_port)
    original = transport.subprocess.run
    try:
        status, body = post(bridge)
        assert status == 502 and "Truncated upstream response" in body, (status, body)

        transport.subprocess.run = lambda *a, **k: subprocess.CompletedProcess(
            a[0], 99, stdout=b"", stderr=b"")
        status, body = post(bridge)
        assert status == 400 and "Unsupported Responses request" in body, (status, body)

        state["truncated"] = False
        def fail_response_convert(*a, **k):
            if str(a[0][0]).endswith("response-convert"):
                return subprocess.CompletedProcess(a[0], 99, stdout=b"", stderr=b"")
            return original(*a, **k)

        transport.subprocess.run = fail_response_convert
        status, body = post(bridge)
        assert status == 502 and "Malformed upstream response" in body, (status, body)
    finally:
        transport.subprocess.run = original
        stop(upstream, bridge)


def test_concurrent_clients_and_cleanup():
    def script(handler, body):
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Connection", "close")
        handler.end_headers()
        text = body["messages"][0]["content"][0]["text"]
        for ch in (text[:2], text[2:]):
            handler.wfile.write(b"data: " + json.dumps(
                {"choices": [{"delta": {"content": ch}}]}).encode() + b"\n\n")
            handler.wfile.flush()
        handler.wfile.write(b"data: [DONE]\n\n")
        handler.wfile.flush()

    upstream = make_upstream(script)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    bridge = start_bridge(upstream.server_port)
    results = []
    errors = []

    def worker(index):
        try:
            request = {**BASE_REQUEST, "input": [{"type": "message", "role": "user",
                       "content": [{"type": "input_text", "text": f"client{index}"}]}]}
            status, body = post(bridge, request)
            events = parse_sse(body)
            results.append((index, status, events[-1]["type"],
                            events[-2]["item"]["content"][0]["text"]))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    try:
        threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(15)
        assert not errors, errors
        assert len(results) == 4, results
        assert all(status == 200 and last == "response.completed" and text == f"client{i}"
                   for i, status, last, text in results), results
        wait_no_converters()
    finally:
        stop(upstream, bridge)


test_upstream_status_and_safe_logs()
print("Upstream status mapping and safe logs: passed")
test_connection_failure_and_timeout()
print("Connection failure and timeout classification: passed")
test_buffered_response_validation()
print("Buffered response validation and limits: passed")
test_request_validation_and_escaping()
print("Request validation, escaping, and partial I/O: passed")
test_converter_timeout_classification()
print("Converter timeout classification: passed")
test_converter_exit_and_truncated_upstream()
print("Converter exit and truncated upstream classification: passed")
test_concurrent_clients_and_cleanup()
print("Concurrent clients and converter cleanup: passed")
