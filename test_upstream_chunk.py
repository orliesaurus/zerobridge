"""Send a ZeroLang-framed test request to the configured spark1 endpoint."""

import http.client
import json
import os
from pathlib import Path
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ZERO = Path(os.environ.get("ZERO_SOURCE", Path.home() / "p/zerolang"))
HOST = "spark1.tailda45c.ts.net"
MODEL = "DeepSeek-V4.1-Flash-1214"
incoming = json.dumps({"input": [{"type": "message", "role": "user",
                                  "content": [{"type": "input_text", "text": "Reply with OK."}]}]},
                      separators=(",", ":"))

with tempfile.TemporaryDirectory(prefix="zerobridge-upstream-") as tmp:
    helper = Path(tmp) / "guest-exec-macos"
    subprocess.run(["cc", "-O2", "-Wall", "-Wextra", "-Werror",
                    str(ZERO / "native/guest-exec-macos.c"), "-o", str(helper)], check=True)
    env = os.environ.copy()
    env.update({"ZERO_SOURCE": str(ZERO), "ZERO_GUEST_HELPER": str(helper),
                "ZERO_CORE_FILE": str(HERE / "request_convert_fixture.arm64.hex"),
                "ZERO_RODATA_FILE": str(HERE / "request_convert.rodata"),
                "ZERO_CORE_SLOTS": "host_exit,host_read,host_write,host_mem_alloc", "ZERO_FIXTURE_STDIN": incoming})
    result = subprocess.run(["node", str(HERE / "run_net_probe.mjs")], env=env,
                            capture_output=True, text=True, timeout=15, check=True)
    outcome = json.loads(result.stdout)
    assert outcome["outcome"] == "exited" and outcome["exit"] == 0, outcome
    chunk = outcome["stdout"].encode()

connection = http.client.HTTPConnection(HOST, 8888, timeout=30)
try:
    connection.putrequest("POST", "/v1/chat/completions")
    connection.putheader("Content-Type", "application/json")
    connection.putheader("Transfer-Encoding", "chunked")
    connection.endheaders()
    connection.send(chunk)
    response = connection.getresponse()
    data = json.load(response)
    assert response.status == 200 and data["choices"][0]["message"]["role"] == "assistant", data
    print("spark1 accepted a ZeroLang-extracted and framed Chat Completions request")
finally:
    connection.close()
