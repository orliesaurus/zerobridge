"""Run the verified ZeroLang TCP probe against a disposable loopback fixture."""

import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import time

HERE = Path(__file__).resolve().parent
ZERO = Path(os.environ.get("ZERO_SOURCE", Path.home() / "p/zerolang"))


def run_probe(helper):
    env = os.environ.copy()
    env["ZERO_SOURCE"] = str(ZERO)
    env["ZERO_GUEST_HELPER"] = str(helper)
    process = subprocess.run(
        ["node", str(HERE / "run_net_probe.mjs")],
        env=env,
        text=True,
        capture_output=True,
        timeout=15,
        check=True,
    )
    return json.loads(process.stdout)


with tempfile.TemporaryDirectory(prefix="zerobridge-test-") as directory:
    helper = Path(directory) / "guest-exec-macos"
    subprocess.run(
        ["cc", "-O2", "-Wall", "-Wextra", "-Werror",
         str(ZERO / "native/guest-exec-macos.c"), "-o", str(helper)],
        check=True,
    )
    with socket.socket() as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(("127.0.0.1", 18999))
        server.listen(1)
        server.settimeout(10)

        def serve():
            with server.accept()[0] as client:
                client.sendall(b"PROBE_OK")

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        result = run_probe(helper)
        thread.join(timeout=10)
        assert not thread.is_alive()
        assert result["outcome"] == "exited" and result["exit"] == 0, result
        assert result["stdout"] == "PROBE_OK", result

    result = run_probe(helper)
    assert result["outcome"] == "exited" and result["exit"] == 99, result
    print("Network probe: success and refused connection passed")

    env = os.environ.copy()
    env["ZERO_SOURCE"] = str(ZERO)
    env["ZERO_GUEST_HELPER"] = str(helper)
    env["ZERO_CORE_FILE"] = str(HERE / "tcp_echo_once.arm64.hex")
    env["ZERO_CORE_SLOTS"] = (
        "host_exit,host_read,host_write,host_tcp_listen,host_tcp_accept,"
        "host_poll_create,host_poll_ctl,host_poll_wait"
    )
    runner = subprocess.Popen(["node", str(HERE / "run_net_probe.mjs")],
                              env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 5
        while True:
            try:
                client = socket.create_connection(("127.0.0.1", 18998), timeout=1)
                break
            except ConnectionRefusedError:
                if time.monotonic() >= deadline or runner.poll() is not None:
                    raise RuntimeError("ZeroLang echo fixture did not start")
                time.sleep(0.02)
        with client:
            client.sendall(b"bridge-test")
            assert client.recv(128) == b"bridge-test"
        stdout, stderr = runner.communicate(timeout=10)
        assert runner.returncode == 0, stderr
        result = json.loads(stdout)
        assert result["outcome"] == "exited" and result["exit"] == 0, result
        print("Network server: accept, read and write passed")
    finally:
        if runner.poll() is None:
            runner.terminate()
            runner.wait(timeout=5)

    body = b'data: {"type":"response.completed"}\n\n'
    reply = (b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
             b"Content-Length: " + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body)
    env["ZERO_FIXTURE_STDIN"] = reply.decode("ascii")
    env["ZERO_CORE_FILE"] = str(HERE / "http_capture_fixture.arm64.hex")
    env["ZERO_CORE_SLOTS"] += ",host_mem_alloc"
    runner = subprocess.Popen(["node", str(HERE / "run_net_probe.mjs")],
                              env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 5
        while True:
            try:
                client = socket.create_connection(("127.0.0.1", 18998), timeout=1)
                break
            except ConnectionRefusedError:
                if time.monotonic() >= deadline or runner.poll() is not None:
                    raise RuntimeError("ZeroLang framing fixture did not start")
                time.sleep(0.02)
        with client:
            client.sendall(b"POST /v1/responses HTTP/1.1\r\ncontent-")
            time.sleep(0.1)
            client.sendall(b"length: 9\r\n\r\nhi")
            client.settimeout(0.15)
            try:
                premature = client.recv(1)
                raise AssertionError(f"Responded before the full body arrived: {premature!r}")
            except TimeoutError:
                pass
            client.sendall(b"1234567")
            client.settimeout(5)
            received = b""
            while True:
                data = client.recv(4096)
                if not data:
                    break
                received += data
            assert received == reply, received
        stdout, stderr = runner.communicate(timeout=10)
        assert runner.returncode == 0, stderr
        result = json.loads(stdout)
        assert result["outcome"] == "exited" and result["exit"] == 0, result
        assert result["stdout"] == "hi1234567", result
        print("HTTP framing: fragmented header and body passed")
    finally:
        if runner.poll() is None:
            runner.terminate()
            runner.wait(timeout=5)

    env["ZERO_CORE_FILE"] = str(HERE / "http_response_once.arm64.hex")
    runner = subprocess.Popen(["node", str(HERE / "run_net_probe.mjs")],
                              env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 5
        while True:
            try:
                client = socket.create_connection(("127.0.0.1", 18998), timeout=1)
                break
            except ConnectionRefusedError:
                if time.monotonic() >= deadline or runner.poll() is not None:
                    raise RuntimeError("ZeroLang HTTP fixture did not start")
                time.sleep(0.02)
        with client:
            client.sendall(b"GET / HTTP/1.1\r\nHost: test\r\n\r\n")
            received = b""
            while True:
                data = client.recv(4096)
                if not data:
                    break
                received += data
            assert received == reply, received
        stdout, stderr = runner.communicate(timeout=10)
        assert runner.returncode == 0, stderr
        result = json.loads(stdout)
        assert result["outcome"] == "exited" and result["exit"] == 0, result
        print("HTTP fixture: Responses event stream passed")
    finally:
        if runner.poll() is None:
            runner.terminate()
            runner.wait(timeout=5)
