"""Compare the verified boundary scanners with independent Python oracles."""

import json
import os
from pathlib import Path
import random
import subprocess

HERE = Path(__file__).resolve().parent
ZERO = Path(os.environ.get("ZERO_SOURCE", Path.home() / "p/zerolang"))
rng = random.Random(20261230)


def run_cases(name, cases, profile=None):
    assert len(cases) <= 64
    cmd = ["node", str(ZERO / "src/cli.ts"), "run-leaf", "--target", "linux-aarch64",
           "--file", str(HERE / name), "--compact"]
    if profile:
        cmd.extend(["--profile", profile])
    for value, expected in cases:
        cmd.extend(["--case", f"{value.hex()}={expected}"])
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=True)
    report = json.loads(result.stdout)
    assert report["verified"] and report["passed"] == len(cases), report
    print(f"{name}: {len(cases)} verified cases passed")


headers = []
for i in range(64):
    length = 4096 if i == 0 else rng.randrange(0, 256)
    data = bytearray(rng.choices([0, 10, 13, 32, 65, 255], k=length))
    if length >= 4 and i % 2 == 0:
        start = rng.randrange(length - 3)
        data[start:start + 4] = b"\r\n\r\n"
    pos = data.find(b"\r\n\r\n")
    headers.append((bytes(data), pos + 4 if pos >= 0 else 0))
run_cases("http_eoh.arm64.hex", headers)

fields = []
for i in range(64):
    lines = [rng.choice([b"host: example", b"x-name: value", b"x-content-length: 7"])
             for _ in range(rng.randrange(1, 8))]
    if i % 2 == 0:
        lines.insert(rng.randrange(len(lines) + 1), b"content-length: 123")
    data = b"\r\n".join(lines) + b"\r\n\r\n"
    needle = b"content-length:"
    start = next((p for p in range(len(data) - len(needle) + 1)
                  if data[p:p + len(needle)] == needle and (p == 0 or data[p - 1] == 10)), -1)
    fields.append((data, start + len(needle) if start >= 0 else -1))
run_cases("http_content_length_offset.arm64.hex", fields, "zerolang-func-arm64-v2")

lengths = []
for i in range(64):
    if i % 2 == 0:
        text = str(rng.randrange(0, 25_000_000)).encode()
    else:
        text = "".join(rng.choices("0123456789+-x ", k=rng.randrange(12))).encode()
    expected = int(text) if text and len(text) <= 8 and text.isdigit() and int(text) <= 16_777_216 else -1
    lengths.append((text, expected))
run_cases("content_length.arm64.hex", lengths)

values = []
for i in range(64):
    number = str(rng.randrange(25_000_000)).encode()
    prefix = rng.choice([b"", b" ", b"\t "])
    suffix = rng.choice([b"", b" ", b"\t"])
    if i % 5 == 0:
        number += b"x"
    text = prefix + number + suffix + b"\r\n"
    valid = len(number) <= 8 and number.isdigit() and int(number) <= 16_777_216
    values.append((text, int(number) if valid else -1))
run_cases("http_content_length_value.arm64.hex", values)

chunks = []
for i in range(64):
    if i % 2 == 0:
        text = format(rng.randrange(0, 20_000_000), rng.choice(["x", "X"])).encode()
    else:
        text = "".join(rng.choices("0123456789abcdefABCDEFg+ ", k=rng.randrange(10))).encode()
    valid = bool(text) and len(text) <= 7 and all(c in b"0123456789abcdefABCDEF" for c in text)
    expected = int(text, 16) if valid and int(text, 16) <= 16_777_216 else -1
    chunks.append((text, expected))
run_cases("chunk_size.arm64.hex", chunks)

strings = []
for _ in range(64):
    value = "".join(rng.choices(['a', '"', '\\', '\n', '\t', 'λ', '😀'], k=rng.randrange(64)))
    encoded = json.dumps(value, ensure_ascii=rng.choice([True, False])).encode()
    strings.append((encoded + b" trailing", len(encoded)))
run_cases("json_string_end.arm64.hex", strings)


def nested(depth):
    if depth <= 0:
        return rng.choice([None, True, False, rng.randint(-1000, 1000), 'a"\\{}[]\n'])
    kind = rng.randrange(4)
    if kind == 0:
        return {f'key{i}"': nested(depth - 1) for i in range(rng.randrange(4))}
    if kind == 1:
        return [nested(depth - 1) for _ in range(rng.randrange(4))]
    return nested(0)


containers = []
for _ in range(64):
    value = nested(3)
    if not isinstance(value, (dict, list)):
        value = {"value": value}
    encoded = json.dumps(value, separators=(",", ":"), ensure_ascii=True).encode()
    containers.append((encoded + b" trailing", len(encoded)))
run_cases("json_container_end.arm64.hex", containers)
