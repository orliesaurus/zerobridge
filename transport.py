#!/usr/bin/env python3
"""Local HTTP transport for the verified ZeroLang request/response converters.

The transport performs socket and process I/O only; protocol conversion is done
by the packed ZeroLang programs. It buffers upstream output before responding.
"""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
import json
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
LIMIT = 16 * 1024 * 1024 - 1
TIMEOUT = 180
NAME_RE = re.compile(r'^[A-Za-z0-9_-]{1,64}$')


def decode_chunks(data):
    output = bytearray()
    while True:
        head, sep, data = data.partition(b'\r\n')
        if not sep:
            raise ValueError('truncated chunk header')
        size = int(head, 16)
        if size == 0:
            return bytes(output)
        if len(data) < size + 2 or data[size:size + 2] != b'\r\n':
            raise ValueError('truncated chunk body')
        output.extend(data[:size])
        data = data[size + 2:]


def validate_mapping(payload):
    if not isinstance(payload, dict):
        raise ValueError('invalid converted request')
    tools = payload.get('tools')
    if tools is not None:
        if not isinstance(tools, list):
            raise ValueError('invalid tools')
        seen = set()
        for tool in tools:
            if not isinstance(tool, dict) or tool.get('type') != 'function':
                raise ValueError('invalid tool')
            function = tool.get('function')
            if not isinstance(function, dict):
                raise ValueError('invalid function tool')
            name = function.get('name')
            if not isinstance(name, str) or not NAME_RE.fullmatch(name):
                raise ValueError('invalid mapped tool name')
            if name in seen:
                raise ValueError('duplicate mapped tool name')
            seen.add(name)
    messages = payload.get('messages')
    if messages is not None:
        if not isinstance(messages, list):
            raise ValueError('invalid messages')
        for message in messages:
            if not isinstance(message, dict):
                raise ValueError('invalid message')
            calls = message.get('tool_calls')
            if calls is None:
                continue
            if not isinstance(calls, list):
                raise ValueError('invalid tool_calls')
            for call in calls:
                if not isinstance(call, dict):
                    raise ValueError('invalid tool call')
                function = call.get('function')
                if not isinstance(function, dict):
                    raise ValueError('invalid tool call function')
                name = function.get('name')
                if not isinstance(name, str) or not NAME_RE.fullmatch(name):
                    raise ValueError('invalid mapped tool call name')


class BridgeServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, upstream):
        self.upstream = upstream
        super().__init__(address, BridgeHandler)


class BridgeHandler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt, *args):
        print('zerobridge: ' + fmt % args, file=sys.stderr, flush=True)

    def fail(self, status, message):
        body = (message + '\n').encode()
        self.send_response(status)
        self.send_header('Content-Type', 'text/plain; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Connection', 'close')
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def do_GET(self):
        if self.path == '/health/liveliness':
            body = b'zerobridge\n'
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if urlsplit(self.path).path != '/v1/models':
            self.fail(404, 'Unknown endpoint')
            return
        url = self.server.upstream
        cls = http.client.HTTPSConnection if url.scheme == 'https' else http.client.HTTPConnection
        conn = cls(url.hostname, url.port, timeout=TIMEOUT)
        try:
            headers = {}
            authorization = self.headers.get('Authorization')
            if authorization:
                headers['Authorization'] = authorization
            conn.request('GET', url.path.rstrip('/') + '/models', headers=headers)
            upstream = conn.getresponse()
            body = upstream.read(LIMIT + 1)
            if len(body) > LIMIT:
                self.fail(502, 'Upstream response too large')
                return
            self.send_response(upstream.status)
            self.send_header('Content-Type', upstream.getheader('Content-Type', 'application/json'))
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (OSError, http.client.HTTPException) as exc:
            self.log_message('model discovery error: %s', exc)
            self.fail(502, 'Upstream transport failed')
        finally:
            conn.close()

    def do_POST(self):
        if self.path != '/v1/responses':
            self.fail(404, 'Unknown endpoint')
            return
        lengths = self.headers.get_all('Content-Length', [])
        if len(lengths) != 1 or self.headers.get_all('Transfer-Encoding'):
            self.fail(400, 'Expected one Content-Length and no Transfer-Encoding')
            return
        try:
            length = int(lengths[0])
        except ValueError:
            self.fail(400, 'Invalid Content-Length')
            return
        if not 0 < length <= LIMIT:
            self.fail(413, 'Request too large or empty')
            return
        self.connection.settimeout(TIMEOUT)
        try:
            incoming = self.rfile.read(length)
            if len(incoming) != length:
                self.fail(400, 'Incomplete request')
                return
            request = subprocess.run([str(HERE / 'request-convert')], input=incoming,
                                     capture_output=True, timeout=TIMEOUT)
            if request.returncode != 0:
                self.fail(400, 'Unsupported Responses request')
                return
            try:
                validate_mapping(json.loads(decode_chunks(request.stdout)))
            except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError):
                self.fail(400, 'Invalid or unsupported tool mapping')
                return
            url = self.server.upstream
            cls = http.client.HTTPSConnection if url.scheme == 'https' else http.client.HTTPConnection
            conn = cls(url.hostname, url.port, timeout=TIMEOUT)
            try:
                conn.putrequest('POST', url.path.rstrip('/') + '/chat/completions')
                conn.putheader('Content-Type', 'application/json')
                conn.putheader('Transfer-Encoding', 'chunked')
                authorization = self.headers.get('Authorization')
                if authorization:
                    conn.putheader('Authorization', authorization)
                conn.endheaders()
                conn.send(request.stdout)
                upstream = conn.getresponse()
                body = upstream.read(LIMIT + 1)
                if upstream.status != 200:
                    self.fail(502, f'Upstream returned HTTP {upstream.status}')
                    return
                if len(body) > LIMIT:
                    self.fail(502, 'Upstream response too large')
                    return
            finally:
                conn.close()
            result = subprocess.run([str(HERE / 'response-convert')], input=body,
                                    capture_output=True, timeout=TIMEOUT)
            if result.returncode != 0:
                self.fail(502, 'Unsupported upstream response')
                return
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Transfer-Encoding', 'chunked')
            self.send_header('Connection', 'close')
            self.end_headers()
            self.wfile.write(result.stdout)
            self.wfile.flush()
            self.close_connection = True
        except (OSError, subprocess.SubprocessError, http.client.HTTPException) as exc:
            self.log_message('transport error: %s', exc)
            try:
                self.fail(502, 'Upstream transport failed')
            except OSError:
                pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=18998)
    parser.add_argument('--upstream', default='http://spark1.tailda45c.ts.net:8888/v1')
    args = parser.parse_args()
    url = urlsplit(args.upstream)
    if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password or url.query or url.fragment:
        parser.error('upstream must be an http(s) base URL without credentials, query, or fragment')
    for executable in ('request-convert', 'response-convert'):
        if not (HERE / executable).is_file():
            parser.error(f'{executable} is missing; pack the ZeroLang converters first')
    server = BridgeServer(('127.0.0.1', args.port), url)
    print(f'zerobridge listening on 127.0.0.1:{server.server_port}', file=sys.stderr, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
