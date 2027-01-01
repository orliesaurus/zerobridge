"""Exercise the ZeroLang converter natively with a Codex-sized input."""

import json
import os
from pathlib import Path
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ZERO = Path(os.environ.get("ZERO_SOURCE", Path.home() / "p/zerolang"))
messages = [
    {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "a" * 44000}]},
    {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Hello"}]},
]
request = json.dumps({"model": "DeepSeek-V4.1-Flash-1214", "input": messages},
                     separators=(",", ":"))

with tempfile.TemporaryDirectory(prefix="zerobridge-convert-") as tmp:
    helper = Path(tmp) / "guest-exec-macos"
    subprocess.run(["cc", "-O2", "-Wall", "-Wextra", "-Werror",
                    str(ZERO / "native/guest-exec-macos.c"), "-o", str(helper)], check=True)
    env = os.environ.copy()
    env.update({"ZERO_SOURCE": str(ZERO), "ZERO_GUEST_HELPER": str(helper),
                "ZERO_CORE_FILE": str(HERE / "request_convert_fixture.arm64.hex"),
                "ZERO_RODATA_FILE": str(HERE / "request_convert.rodata"),
                "ZERO_CORE_SLOTS": "host_exit,host_read,host_write,host_mem_alloc",
                "ZERO_FIXTURE_STDIN": request})
    run = subprocess.run(["node", str(HERE / "run_net_probe.mjs")], env=env,
                         capture_output=True, text=True, timeout=20, check=True)
    outcome = json.loads(run.stdout)
    assert outcome["outcome"] == "exited" and outcome["exit"] == 0, outcome
    data = outcome["stdout"].encode()

output = bytearray()
while True:
    head, data = data.split(b"\r\n", 1)
    size = int(head, 16)
    if size == 0:
        assert data == b"\r\n"
        break
    output.extend(data[:size])
    assert data[size:size + 2] == b"\r\n"
    data = data[size + 2:]
translated = json.loads(output)
assert translated["model"] == "DeepSeek-V4.1-Flash-1214", translated
assert translated["messages"][0]["content"][0]["text"] == "a" * 44000
assert translated["messages"][1]["content"][0]["text"] == "Hello"
print("Native message conversion: 44 KB request passed")
