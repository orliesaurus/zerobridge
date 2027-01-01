#!/usr/bin/env python3
"""Local HTTP transport for the verified ZeroLang request/response converters.

The transport performs socket and process I/O only; protocol conversion is done
by the packed ZeroLang programs. It buffers upstream output before responding.
"""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
LIMIT = 16 * 1024 * 1024 - 1
TIMEOUT = 180
NAME_RE = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
TEXT_PART_TYPES = {'input_text', 'output_text', 'text'}
MESSAGE_ROLES = {'system', 'developer', 'user', 'assistant', 'tool'}


def upstream_error_message(status):
    if status in (401, 403):
        return f'Upstream authentication failed (HTTP {status})'
    if status == 429:
        return f'Upstream rate limit exceeded (HTTP {status})'
    if 500 <= status < 600:
        return f'Upstream server error (HTTP {status})'
    if 400 <= status < 500:
        return f'Upstream rejected request (HTTP {status})'
    return f'Upstream returned HTTP {status}'


def validate_responses_request(payload):
    if not isinstance(payload, dict):
        raise ValueError('Invalid request')
    if payload.get('stream') is not True:
        raise ValueError('Only streaming Responses requests are supported')
    model = payload.get('model')
    if not isinstance(model, str) or not model.strip():
        raise ValueError('Invalid or missing model')
    items = payload.get('input')
    if not isinstance(items, list):
        raise ValueError('Invalid or missing input')
    for item in items:
        if not isinstance(item, dict):
            raise ValueError('Invalid input item')
        kind = item.get('type')
        if kind == 'message':
            if not isinstance(item.get('role'), str) or item['role'] not in MESSAGE_ROLES:
                raise ValueError('Unsupported message role')
            content = item.get('content')
            if not isinstance(content, list):
                raise ValueError('Unsupported message content')
            for part in content:
                if (not isinstance(part, dict) or part.get('type') not in TEXT_PART_TYPES
                        or not isinstance(part.get('text'), str)):
                    raise ValueError('Unsupported non-text message content')
        elif kind == 'function_call':
            if (not isinstance(item.get('call_id'), str) or not item['call_id']
                    or not isinstance(item.get('name'), str) or not item['name']
                    or not isinstance(item.get('arguments'), str)):
                raise ValueError('Invalid function_call item')
            if 'namespace' in item and not isinstance(item['namespace'], str):
                raise ValueError('Invalid function_call item')
        elif kind == 'function_call_output':
            if not isinstance(item.get('call_id'), str) or not item['call_id']:
                raise ValueError('Invalid function_call_output item')
            if not isinstance(item.get('output'), str):
                raise ValueError('Unsupported function_call_output content')
        else:
            raise ValueError('Unsupported input item type')
    tools = payload.get('tools')
    if tools is not None:
        if not isinstance(tools, list):
            raise ValueError('Invalid tools definition')
        for tool in tools:
            if not isinstance(tool, dict):
                raise ValueError('Invalid tools definition')
            kind = tool.get('type')
            if kind == 'function':
                if not isinstance(tool.get('name'), str) or not tool['name']:
                    raise ValueError('Invalid tools definition')
                if 'parameters' in tool and not isinstance(tool['parameters'], dict):
                    raise ValueError('Invalid tools definition')
            elif kind == 'namespace':
                if not isinstance(tool.get('name'), str) or not tool['name']:
                    raise ValueError('Invalid tools definition')
                nested = tool.get('tools')
                if not isinstance(nested, list):
                    raise ValueError('Invalid tools definition')
                for inner in nested:
                    if (not isinstance(inner, dict) or inner.get('type') != 'function'
                            or not isinstance(inner.get('name'), str) or not inner['name']):
                        raise ValueError('Invalid tools definition')
                    if 'parameters' in inner and not isinstance(inner['parameters'], dict):
                        raise ValueError('Invalid tools definition')
            else:
                raise ValueError('Unsupported tool type')


def validate_chat_response(payload):
    if not isinstance(payload, dict):
        raise ValueError('Malformed upstream response')
    choices = payload.get('choices')
    if not isinstance(choices, list) or len(choices) != 1:
        raise ValueError('Malformed upstream response')
    choice = choices[0]
    if not isinstance(choice, dict):
        raise ValueError('Malformed upstream response')
    message = choice.get('message')
    if not isinstance(message, dict):
        raise ValueError('Malformed upstream response')
    content = message.get('content')
    if content is not None and not isinstance(content, str):
        raise ValueError('Unsupported upstream response content')
    calls = message.get('tool_calls')
    if calls is not None:
        if not isinstance(calls, list):
            raise ValueError('Malformed upstream response')
        for call in calls:
            if not isinstance(call, dict):
                raise ValueError('Malformed upstream response')
            function = call.get('function')
            if (not isinstance(call.get('id'), str) or not call['id']
                    or call.get('type') != 'function'
                    or not isinstance(function, dict)
                    or not isinstance(function.get('name'), str) or not function['name']
                    or not isinstance(function.get('arguments'), str)):
                raise ValueError('Malformed upstream response')
    if content is None and not calls:
        raise ValueError('Malformed upstream response')
    usage = payload.get('usage')
    if usage is not None:
        if not isinstance(usage, dict):
            raise ValueError('Malformed upstream response usage')
        for key in ('prompt_tokens', 'completion_tokens', 'total_tokens'):
            value = usage.get(key)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError('Malformed upstream response usage')


def validate_stream_chunk(payload):
    try:
        chunk = json.loads(payload)
    except (ValueError, UnicodeDecodeError):
        raise ValueError('Malformed upstream JSON chunk')
    if not isinstance(chunk, dict):
        raise ValueError('Malformed upstream JSON chunk')
    choices = chunk.get('choices')
    if choices is not None:
        if not isinstance(choices, list) or len(choices) > 1:
            raise ValueError('Malformed upstream response choices')
        if choices:
            choice = choices[0]
            if not isinstance(choice, dict):
                raise ValueError('Malformed upstream response choices')
            delta = choice.get('delta')
            if delta is not None:
                if not isinstance(delta, dict):
                    raise ValueError('Malformed upstream response choices')
                content = delta.get('content')
                if content is not None and not isinstance(content, str):
                    raise ValueError('Unsupported upstream response content')
                calls = delta.get('tool_calls')
                if calls is not None and not isinstance(calls, list):
                    raise ValueError('Malformed upstream response tool calls')
    usage = chunk.get('usage')
    if usage is not None:
        if not isinstance(usage, dict):
            raise ValueError('Malformed upstream response usage')
        for key in ('prompt_tokens', 'completion_tokens', 'total_tokens'):
            value = usage.get(key)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError('Malformed upstream response usage')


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

    def log_request(self, code='-', size='-'):
        self.log_message('%s %s -> %s', self.command, urlsplit(self.path).path, code)

    def fail(self, status, message):
        body = (message + '\n').encode()
        self.send_response(status)
        self.send_header('Content-Type', 'text/plain; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Connection', 'close')
        self.end_headers()
        self._response_started = True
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
            if upstream.status != 200:
                self.log_message('model discovery rejected by upstream HTTP %s', upstream.status)
                status = upstream.status if 400 <= upstream.status < 600 else 502
                self.fail(status, upstream_error_message(upstream.status))
                return
            body = upstream.read(LIMIT + 1)
            if len(body) > LIMIT:
                self.fail(502, 'Upstream response too large')
                return
            self.send_response(upstream.status)
            self.send_header('Content-Type', upstream.getheader('Content-Type', 'application/json'))
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self._response_started = True
            self.wfile.write(body)
        except TimeoutError:
            self.log_message('model discovery failed: upstream timeout')
            self.fail(504, 'Upstream timed out')
        except (OSError, http.client.HTTPException) as exc:
            self.log_message('model discovery failed: upstream %s', type(exc).__name__)
            self.fail(502, 'Upstream connection failed')
        finally:
            conn.close()

    def proxy_stream(self, upstream, conn):
        converter = HERE / 'response-stream-convert'
        if not converter.is_file():
            self.fail(502, 'Streaming converter is missing')
            return
        try:
            proc = subprocess.Popen([str(converter)], stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
        except OSError:
            self.fail(502, 'Failed to start streaming converter')
            return
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Transfer-Encoding', 'chunked')
        self.send_header('Connection', 'close')
        self.end_headers()
        self._response_started = True
        state = {'client_error': False, 'stage': None}

        def reader():
            try:
                while True:
                    data = proc.stdout.read(4096)
                    if not data:
                        break
                    self.wfile.write(f'{len(data):x}\r\n'.encode() + data + b'\r\n')
                    self.wfile.flush()
            except (OSError, ValueError) as exc:
                state['client_error'] = True
                state['stage'] = 'client_disconnect_' + type(exc).__name__
                try:
                    conn.close()
                except OSError:
                    pass

        thread = threading.Thread(target=reader, daemon=True)
        thread.start()
        read_fn = getattr(upstream, 'read1', upstream.read)
        pending = bytearray()
        event_data = []
        done = False
        failed = False
        while not done and not state['client_error']:
            try:
                chunk = read_fn(4096)
            except TimeoutError:
                failed = True
                state['stage'] = 'upstream_timeout'
                break
            except (OSError, http.client.HTTPException) as exc:
                failed = True
                state['stage'] = 'upstream_' + type(exc).__name__
                break
            if not chunk:
                if pending.strip() in (b'data: [DONE]', b'data:[DONE]'):
                    done = True
                elif state['stage'] is None:
                    state['stage'] = 'truncated_stream'
                break
            pending.extend(chunk)
            while b'\n' in pending:
                line, _, rest = pending.partition(b'\n')
                pending = bytearray(rest)
                line = line.rstrip(b'\r')
                if line == b'':
                    if event_data:
                        payload = b' '.join(event_data)
                        event_data = []
                        if payload.strip() == b'[DONE]':
                            done = True
                            break
                        if payload:
                            try:
                                validate_stream_chunk(payload)
                            except ValueError:
                                failed = True
                                state['stage'] = 'malformed_or_unsupported_upstream_chunk'
                                break
                            try:
                                proc.stdin.write(b'D' + payload + b'\n')
                                proc.stdin.flush()
                            except (BrokenPipeError, OSError):
                                failed = True
                                state['stage'] = 'converter_write_failed'
                                break
                elif line.startswith(b'data:'):
                    value = line[5:]
                    if value.startswith(b' '):
                        value = value[1:]
                    event_data.append(value)
            if failed:
                break
        sent_done = False
        try:
            if done and not failed and not state['client_error']:
                proc.stdin.write(b'E\n')
                proc.stdin.flush()
                sent_done = True
            else:
                proc.stdin.write(b'X\n')
                proc.stdin.flush()
            proc.stdin.close()
        except (BrokenPipeError, OSError):
            if state['stage'] is None:
                state['stage'] = 'converter_failed'
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            failed = True
            state['stage'] = 'converter_timeout'
        thread.join(timeout=5)
        try:
            proc.stdout.close()
        except OSError:
            pass
        if proc.returncode != 0 and state['stage'] is None:
            state['stage'] = 'converter_failed'
        if state['stage'] is not None:
            self.log_message('streaming failed: %s', state['stage'])
        if proc.returncode == 0 and not failed and not state['client_error'] and sent_done:
            try:
                self.wfile.write(b'0\r\n\r\n')
                self.wfile.flush()
            except (OSError, ValueError):
                pass
        self.close_connection = True

    def do_POST(self):
        self._response_started = False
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
            try:
                incoming = self.rfile.read(length)
            except TimeoutError:
                self.fail(408, 'Request read timed out')
                return
            except OSError:
                self.log_message('request read failed: client disconnect')
                self.close_connection = True
                return
            if len(incoming) != length:
                self.fail(400, 'Incomplete request')
                return
            try:
                request_json = json.loads(incoming)
            except (ValueError, UnicodeDecodeError):
                self.fail(400, 'Invalid JSON request')
                return
            try:
                validate_responses_request(request_json)
            except ValueError as exc:
                self.fail(400, str(exc))
                return
            try:
                request = subprocess.run([str(HERE / 'request-convert')], input=incoming,
                                         capture_output=True, timeout=TIMEOUT)
            except subprocess.TimeoutExpired:
                self.log_message('request conversion failed: timeout')
                self.fail(504, 'Request conversion timed out')
                return
            except OSError:
                self.log_message('request conversion failed: unavailable')
                self.fail(502, 'Request converter unavailable')
                return
            if request.returncode != 0:
                self.log_message('request conversion failed: exit %s', request.returncode)
                self.fail(400, 'Unsupported Responses request')
                return
            try:
                converted = json.loads(decode_chunks(request.stdout))
                validate_mapping(converted)
            except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError):
                self.log_message('request conversion failed: invalid mapping')
                self.fail(400, 'Invalid or unsupported tool mapping')
                return
            url = self.server.upstream
            cls = http.client.HTTPSConnection if url.scheme == 'https' else http.client.HTTPConnection
            conn = cls(url.hostname, url.port, timeout=TIMEOUT)
            try:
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
                except TimeoutError:
                    self.log_message('upstream connection failed: timeout')
                    self.fail(504, 'Upstream timed out')
                    return
                except (OSError, http.client.HTTPException) as exc:
                    self.log_message('upstream connection failed: %s', type(exc).__name__)
                    self.fail(502, 'Upstream connection failed')
                    return
                if upstream.status != 200:
                    self.log_message('upstream rejected request: HTTP %s', upstream.status)
                    status = upstream.status if 400 <= upstream.status < 600 else 502
                    self.fail(status, upstream_error_message(upstream.status))
                    return
                content_type = (upstream.getheader('Content-Type') or '').lower()
                if content_type.startswith('text/event-stream'):
                    self.proxy_stream(upstream, conn)
                    return
                try:
                    body = upstream.read(LIMIT + 1)
                except http.client.IncompleteRead:
                    self.log_message('upstream read failed: truncated response')
                    self.fail(502, 'Truncated upstream response')
                    return
                except TimeoutError:
                    self.log_message('upstream read failed: timeout')
                    self.fail(504, 'Upstream timed out')
                    return
                except (OSError, http.client.HTTPException) as exc:
                    self.log_message('upstream read failed: %s', type(exc).__name__)
                    self.fail(502, 'Upstream connection failed')
                    return
                if len(body) > LIMIT:
                    self.log_message('upstream response failed: too large')
                    self.fail(502, 'Upstream response too large')
                    return
                declared = upstream.getheader('Content-Length')
                if declared is not None:
                    try:
                        declared_len = int(declared)
                    except ValueError:
                        self.log_message('upstream read failed: invalid Content-Length')
                        self.fail(502, 'Malformed upstream response')
                        return
                    if declared_len != len(body):
                        self.log_message('upstream read failed: truncated response')
                        self.fail(502, 'Truncated upstream response')
                        return
            finally:
                conn.close()
            try:
                upstream_json = json.loads(body)
            except (ValueError, UnicodeDecodeError):
                self.log_message('upstream response failed: malformed JSON')
                self.fail(502, 'Malformed upstream response')
                return
            try:
                validate_chat_response(upstream_json)
            except ValueError as exc:
                self.log_message('upstream response failed: validation')
                self.fail(502, str(exc))
                return
            try:
                result = subprocess.run([str(HERE / 'response-convert')], input=body,
                                        capture_output=True, timeout=TIMEOUT)
            except subprocess.TimeoutExpired:
                self.log_message('response conversion failed: timeout')
                self.fail(504, 'Response conversion timed out')
                return
            except OSError:
                self.log_message('response conversion failed: unavailable')
                self.fail(502, 'Response converter unavailable')
                return
            if result.returncode != 0:
                self.log_message('response conversion failed: exit %s', result.returncode)
                self.fail(502, 'Malformed upstream response')
                return
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Transfer-Encoding', 'chunked')
            self.send_header('Connection', 'close')
            self.end_headers()
            self._response_started = True
            self.wfile.write(result.stdout)
            self.wfile.flush()
            self.close_connection = True
        except (OSError, subprocess.SubprocessError, http.client.HTTPException) as exc:
            self.log_message('request failed: %s', type(exc).__name__)
            if not getattr(self, '_response_started', False):
                try:
                    self.fail(502, 'Upstream transport failed')
                except OSError:
                    pass
            self.close_connection = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=18998)
    parser.add_argument('--port-file', default=None,
                        help='write the bound port to this path after binding')
    parser.add_argument('--upstream',
                        default=os.environ.get('ZEROBRIDGE_UPSTREAM',
                                               'http://spark1.tailda45c.ts.net:8888/v1'))
    args = parser.parse_args()
    url = urlsplit(args.upstream)
    if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password or url.query or url.fragment:
        parser.error('upstream must be an http(s) base URL without credentials, query, or fragment')
    for executable in ('request-convert', 'response-convert', 'response-stream-convert'):
        if not (HERE / executable).is_file():
            parser.error(f'{executable} is missing; pack the ZeroLang converters first')
    server = BridgeServer(('127.0.0.1', args.port), url)
    if args.port_file:
        try:
            with open(args.port_file, 'w', encoding='ascii') as handle:
                handle.write(f'{server.server_port}\n')
                handle.flush()
                os.fsync(handle.fileno())
        except OSError as exc:
            print(f'failed to write port file: {exc}', file=sys.stderr, flush=True)
            server.server_close()
            sys.exit(1)
    print(f'zerobridge listening on 127.0.0.1:{server.server_port}', file=sys.stderr, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
