"""Ask spark1 to call a function described by the ZeroLang converter."""

import http.client
import json
import os
from pathlib import Path
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ZERO = Path(os.environ.get("ZERO_SOURCE", Path.home() / "p/zerolang"))
request = {
    "input": [{"type": "message", "role": "user",
               "content": [{"type": "input_text", "text": "Call the ping tool with value hello."}]}],
    "tools": [{"type": "function", "name": "ping", "description": "Return ping text.",
               "parameters": {"type": "object", "properties": {"value": {"type": "string"}},
                              "required": ["value"]}}],
}

with tempfile.TemporaryDirectory(prefix="zerobridge-tool-") as tmp:
    helper = Path(tmp) / "guest-exec-macos"
    subprocess.run(["cc", "-O2", "-Wall", "-Wextra", "-Werror",
                    str(ZERO / "native/guest-exec-macos.c"), "-o", str(helper)], check=True)
    env = os.environ.copy()
    env.update({"ZERO_SOURCE": str(ZERO), "ZERO_GUEST_HELPER": str(helper),
                "ZERO_CORE_FILE": str(HERE / "request_convert_fixture.arm64.hex"),
                "ZERO_RODATA_FILE": str(HERE / "request_convert.rodata"),
                "ZERO_CORE_SLOTS": "host_exit,host_read,host_write,host_mem_alloc"})

    def chat(payload):
        env["ZERO_FIXTURE_STDIN"] = json.dumps(payload, separators=(",", ":"))
        run = subprocess.run(["node", str(HERE / "run_net_probe.mjs")], env=env,
                             capture_output=True, text=True, timeout=15, check=True)
        outcome = json.loads(run.stdout)
        assert outcome["outcome"] == "exited" and outcome["exit"] == 0, outcome
        connection = http.client.HTTPConnection("spark1.tailda45c.ts.net", 8888, timeout=60)
        try:
            connection.putrequest("POST", "/v1/chat/completions")
            connection.putheader("Content-Type", "application/json")
            connection.putheader("Transfer-Encoding", "chunked")
            connection.endheaders()
            connection.send(outcome["stdout"].encode())
            response = connection.getresponse()
            data = json.load(response)
            assert response.status == 200, data
            return data
        finally:
            connection.close()

    data = chat(request)
    calls = data["choices"][0]["message"].get("tool_calls", [])
    assert calls and calls[0]["function"]["name"] == "ping", data
    assert json.loads(calls[0]["function"]["arguments"])["value"] == "hello", data
    call = calls[0]
    request["input"].extend([
        {"type": "function_call", "call_id": call["id"], "name": call["function"]["name"],
         "arguments": call["function"]["arguments"]},
        {"type": "function_call_output", "call_id": call["id"], "output": "pong hello"},
    ])
    final = chat(request)
    message = final["choices"][0]["message"]
    assert isinstance(message.get("content"), str) and message["content"], final
    print("spark1 called ping and answered after the ZeroLang-converted tool result")
