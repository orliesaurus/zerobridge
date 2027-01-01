"""Streaming Responses SSE tests with a controllable fake Chat upstream."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
import json
import os
from pathlib import Path
import subprocess
import threading
import time
from urllib.parse import urlsplit

from transport import BridgeServer

HERE = Path(__file__).resolve().parent
REQUEST = {
    "model": "DeepSeek-V4.1-Flash-1214",
    "input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hi"}]}],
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
            body = json.loads(read_chunked_request(self))
            script(self, body)

    return ThreadingHTTPServer(("127.0.0.1", 0), Upstream)


def start_bridge(upstream):
    bridge = BridgeServer(("127.0.0.1", 0), urlsplit(
        f"http://127.0.0.1:{upstream.server_port}/v1"))
    threading.Thread(target=bridge.serve_forever, daemon=True).start()
    return bridge


def open_stream(bridge, request=None):
    conn = http.client.HTTPConnection("127.0.0.1", bridge.server_port, timeout=10)
    body = json.dumps(REQUEST if request is None else request)
    conn.request("POST", "/v1/responses", body=body,
                 headers={"Content-Type": "application/json"})
    response = conn.getresponse()
    return conn, response


def iter_events(response):
    data_lines = []
    while True:
        line = response.readline()
        if not line:
            return
        line = line.decode("utf-8").rstrip("\r\n")
        if line == "":
            if data_lines:
                payload = "\n".join(data_lines)
                data_lines = []
                yield json.loads(payload)
            continue
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip(" "))


def send_event(handler, payload):
    handler.wfile.write(b"data: " + json.dumps(payload, separators=(",", ":")).encode() + b"\n\n")
    handler.wfile.flush()


def converter_children():
    out = subprocess.check_output(["ps", "-axo", "pid=,ppid=,command="], text=True)
    pid = str(os.getpid())
    result = []
    for line in out.splitlines():
        fields = line.split(None, 2)
        if len(fields) == 3 and fields[1] == pid and "response-stream-convert" in fields[2]:
            result.append(line)
    return result


def wait_no_converters(timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not converter_children():
            return
        time.sleep(0.05)
    raise AssertionError(converter_children())


def test_incremental_text_and_usage():
    release = threading.Event()
    first = threading.Event()
    seen = {}

    def script(handler, body):
        seen["body"] = body
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Connection", "close")
        handler.end_headers()
        send_event(handler, {"choices": [{"delta": {"content": "Hel"}}]})
        first.set()
        assert release.wait(10)
        send_event(handler, {"choices": [{"delta": {"content": "lo"}}]})
        send_event(handler, {"choices": [{"delta": {}}],
                             "usage": {"prompt_tokens": 12, "completion_tokens": 5,
                                       "total_tokens": 17}})
        handler.wfile.write(b"data: [DONE]\n\n")
        handler.wfile.flush()

    upstream = make_upstream(script)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    bridge = start_bridge(upstream)
    try:
        conn, response = open_stream(bridge)
        assert response.status == 200 and response.getheader("Content-Type") == "text/event-stream"
        events = []
        stream = iter_events(response)
        for event in stream:
            events.append(event)
            if event["type"] == "response.output_text.delta" and event["delta"] == "Hel":
                assert first.is_set()
                release.set()
                break
        else:
            raise AssertionError("no first text delta")
        events.extend(stream)
        assert seen["body"]["stream"] is True
        types = [event["type"] for event in events]
        assert types == [
            "response.created",
            "response.output_item.added",
            "response.content_part.added",
            "response.output_text.delta",
            "response.output_text.delta",
            "response.output_text.done",
            "response.content_part.done",
            "response.output_item.done",
            "response.completed",
        ], types
        assert events[-4]["text"] == "Hello"
        assert events[-3]["part"]["text"] == "Hello"
        assert events[-2]["item"]["content"][0]["text"] == "Hello"
        assert events[-1]["response"]["usage"] == {
            "input_tokens": 12, "output_tokens": 5, "total_tokens": 17}
        conn.close()
    finally:
        bridge.shutdown()
        bridge.server_close()
        upstream.shutdown()
        upstream.server_close()
        wait_no_converters()


def test_streamed_fragmented_parallel_tools():
    def script(handler, _body):
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Connection", "close")
        handler.end_headers()
        chunks = [
            {"choices": [{"delta": {"tool_calls": [
                {"index": 0, "id": "call_", "function": {"name": "exec_"}}]}}]},
            {"choices": [{"delta": {"tool_calls": [
                {"index": 1, "id": "call_2", "function": {"name": "zbn--goals--get_"}}]}}]},
            {"choices": [{"delta": {"tool_calls": [
                {"index": 0, "id": "1", "function": {"name": "command", "arguments": '{"cmd":'}}]}}]},
            {"choices": [{"delta": {"tool_calls": [
                {"index": 1, "function": {"name": "goal", "arguments": "{}"}}]}}]},
            {"choices": [{"delta": {"tool_calls": [
                {"index": 0, "function": {"arguments": '"ls"}'}}]}}]},
        ]
        for chunk in chunks:
            send_event(handler, chunk)
        handler.wfile.write(b"data: [DONE]\n\n")
        handler.wfile.flush()

    upstream = make_upstream(script)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    bridge = start_bridge(upstream)
    try:
        conn, response = open_stream(bridge)
        events = list(iter_events(response))
        added = [e for e in events if e["type"] == "response.output_item.added"]
        assert [(e["output_index"], e["item"]["call_id"], e["item"]["name"]) for e in added] == [
            (0, "call_1", "exec_command"),
            (1, "call_2", "get_goal"),
        ], added
        assert added[1]["item"]["namespace"] == "goals"
        deltas = [e for e in events if e["type"] == "response.function_call_arguments.delta"]
        assert [(e["item_id"], e["delta"]) for e in deltas] == [
            ("fc_0", '{"cmd":'), ("fc_1", "{}"), ("fc_0", '"ls"}')]
        done = [e for e in events if e["type"] == "response.output_item.done"]
        assert [(e["output_index"], e["item"]["arguments"]) for e in done] == [
            (0, '{"cmd":"ls"}'), (1, "{}")]
        assert events[-1]["type"] == "response.completed"
        assert "usage" not in events[-1]["response"]
        conn.close()
    finally:
        bridge.shutdown()
        bridge.server_close()
        upstream.shutdown()
        upstream.server_close()
        wait_no_converters()


def test_truncated_and_malformed_streams():
    for mode in ("truncated", "malformed"):
        def script(handler, _body, mode=mode):
            handler.send_response(200)
            handler.send_header("Content-Type", "text/event-stream")
            handler.send_header("Connection", "close")
            handler.end_headers()
            if mode == "truncated":
                send_event(handler, {"choices": [{"delta": {"content": "partial"}}]})
            else:
                handler.wfile.write(b"data: not-json\n\n")
                handler.wfile.flush()
                handler.wfile.write(b"data: [DONE]\n\n")
                handler.wfile.flush()

        upstream = make_upstream(script)
        threading.Thread(target=upstream.serve_forever, daemon=True).start()
        bridge = start_bridge(upstream)
        try:
            conn, response = open_stream(bridge)
            events = []
            try:
                events = list(iter_events(response))
            except (http.client.IncompleteRead, OSError):
                pass
            assert not any(e["type"] == "response.completed" for e in events), events
            conn.close()
        finally:
            bridge.shutdown()
            bridge.server_close()
            upstream.shutdown()
            upstream.server_close()
            wait_no_converters()


def test_client_disconnect_cleanup():
    release = threading.Event()
    first = threading.Event()

    def script(handler, _body):
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Connection", "close")
        handler.end_headers()
        send_event(handler, {"choices": [{"delta": {"content": "first"}}]})
        first.set()
        release.wait(5)
        try:
            send_event(handler, {"choices": [{"delta": {"content": "second"}}]})
            handler.wfile.write(b"data: [DONE]\n\n")
            handler.wfile.flush()
        except OSError:
            pass

    upstream = make_upstream(script)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    bridge = start_bridge(upstream)
    try:
        conn, response = open_stream(bridge)
        for event in iter_events(response):
            if event["type"] == "response.output_text.delta":
                break
        conn.close()
        release.set()
        wait_no_converters(5)
    finally:
        bridge.shutdown()
        bridge.server_close()
        upstream.shutdown()
        upstream.server_close()
        wait_no_converters()


def test_network_boundaries_utf8_and_empty_events():
    def script(handler, _body):
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Connection", "close")
        handler.end_headers()
        first = (b'data: {"choices":[{"delta":{"content":"\xc3')
        rest = (b'\xa9\xf0\x9f\x98\x80"}}]}\n\n')
        # split UTF-8 in the middle of the character and send two events in one write
        handler.wfile.write(first)
        handler.wfile.flush()
        handler.wfile.write(rest)
        handler.wfile.write(b': keepalive\n\ndata:\n\n')
        handler.wfile.write(b'data: {"choices":[{"delta":{"content":"!"}}]}\n\ndata: [DONE]\n\n')
        handler.wfile.flush()

    upstream = make_upstream(script)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    bridge = start_bridge(upstream)
    try:
        conn, response = open_stream(bridge)
        events = list(iter_events(response))
        assert events[-1]["type"] == "response.completed"
        assert events[-2]["item"]["content"][0]["text"] == "\u00e9\U0001f600!"
        conn.close()
    finally:
        bridge.shutdown()
        bridge.server_close()
        upstream.shutdown()
        upstream.server_close()
        wait_no_converters()


def test_upstream_timeout_does_not_complete():
    import transport
    old_timeout = transport.TIMEOUT

    def script(handler, _body):
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Connection", "close")
        handler.end_headers()
        send_event(handler, {"choices": [{"delta": {"content": "slow"}}]})
        time.sleep(1.2)
        try:
            handler.wfile.write(b"data: [DONE]\n\n")
            handler.wfile.flush()
        except OSError:
            pass

    transport.TIMEOUT = 0.3
    upstream = make_upstream(script)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    bridge = start_bridge(upstream)
    try:
        conn, response = open_stream(bridge)
        events = []
        try:
            events = list(iter_events(response))
        except (http.client.IncompleteRead, OSError):
            pass
        assert not any(e["type"] == "response.completed" for e in events), events
        conn.close()
    finally:
        transport.TIMEOUT = old_timeout
        bridge.shutdown()
        bridge.server_close()
        upstream.shutdown()
        upstream.server_close()
        wait_no_converters()


def test_buffered_regression_and_reject_nonstream():
    calls = []

    def script(handler, body):
        calls.append(body)
        payload = json.dumps({"choices": [{"message": {
            "role": "assistant", "content": "buffered"}}]}).encode()
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(payload)))
        handler.end_headers()
        handler.wfile.write(payload)

    upstream = make_upstream(script)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    bridge = start_bridge(upstream)
    try:
        conn, response = open_stream(bridge)
        events = list(iter_events(response))
        assert events[-1]["type"] == "response.completed"
        assert any(e["type"] == "response.output_item.done" and
                   e["item"]["content"][0]["text"] == "buffered" for e in events)
        conn.close()
        assert len(calls) == 1
        for request in ({"input": [], "stream": False}, {"input": []}):
            conn, response = open_stream(bridge, request)
            assert response.status == 400, (response.status, response.read())
            conn.close()
        assert len(calls) == 1
    finally:
        bridge.shutdown()
        bridge.server_close()
        upstream.shutdown()
        upstream.server_close()
        wait_no_converters()


test_incremental_text_and_usage()
print("Streaming incremental text + usage: passed")
test_streamed_fragmented_parallel_tools()
print("Streaming fragmented parallel tools: passed")
test_truncated_and_malformed_streams()
print("Streaming truncated/malformed rejection: passed")
test_client_disconnect_cleanup()
print("Streaming client disconnect cleanup: passed")
test_network_boundaries_utf8_and_empty_events()
print("Streaming network boundaries, UTF-8, empty events: passed")
test_upstream_timeout_does_not_complete()
print("Streaming upstream timeout rejection: passed")
test_buffered_regression_and_reject_nonstream()
print("Buffered regression and non-stream rejection: passed")
