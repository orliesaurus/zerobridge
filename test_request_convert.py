"""Check the ZeroLang message-only Responses-to-Chat conversion fixture."""

import json
import os
from pathlib import Path
import subprocess

HERE = Path(__file__).resolve().parent
ZERO = Path(os.environ.get("ZERO_SOURCE", Path.home() / "p/zerolang"))


def decode_chunks(data):
    output = bytearray()
    while True:
        head, data = data.split(b"\r\n", 1)
        size = int(head, 16)
        if size == 0:
            assert data == b"\r\n"
            return bytes(output)
        output.extend(data[:size])
        assert data[size:size + 2] == b"\r\n"
        data = data[size + 2:]


def convert(request, add_model=True):
    if add_model and "model" not in request:
        request = {**request, "model": "test-model"}
    cmd = ["node", str(ZERO / "src/cli.ts"), "xplat-run", "--mode", "emu", "--target", "darwin-aarch64",
           "--file", str(HERE / "request_convert_fixture.arm64.hex"), "--rodata", str(HERE / "request_convert.rodata"),
           "--slots", "host_exit,host_read,host_write,host_mem_alloc", "--stdin", json.dumps(request, ensure_ascii=False), "--compact"]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=True)
    return json.loads(result.stdout)


def part(text):
    return {"type": "input_text", "text": text}


def message(role, *texts):
    return {"type": "message", "role": role, "content": [part(text) for text in texts]}


cases = [
    [],
    [message("user", "Hello")],
    [message("developer", "One", 'Two with "quotes" and \\slashes'), message("user", "Emoji 😀")],
    [message("user", ""), message("assistant", "Done")],
]
for messages in cases:
    result = convert({"model": "ignored", "input": messages})
    assert result["exit"] == 0, result
    translated = json.loads(decode_chunks(bytes.fromhex(result["stdout_hex"])))
    expected = [{"role": msg["role"], "content": [{"type": "text", "text": p["text"]}
                                                  for p in msg["content"]]} for msg in messages]
    assert translated["model"] == "ignored"
    assert translated["parallel_tool_calls"] is True
    assert translated["messages"] == expected, (translated, expected)

for model in ["DeepSeek-V4.1-Flash-1214", "my-model", 'model "quoted" \\ slash 😀']:
    result = convert({"model": model, "input": [message("user", "Hello")]})
    assert result["exit"] == 0, result
    translated = json.loads(decode_chunks(bytes.fromhex(result["stdout_hex"])))
    assert translated["model"] == model, (model, translated)

tools = [
    {"type": "function", "name": "exec_command", "description": "Run a command",
     "parameters": {"type": "object", "properties": {"cmd": {"type": "string"}}, "required": ["cmd"]},
     "strict": False},
    {"type": "function", "name": "ping", "parameters": {"type": "object", "properties": {}}},
]
result = convert({"input": [message("user", "Use a tool")], "tools": tools})
assert result["exit"] == 0, result
translated = json.loads(decode_chunks(bytes.fromhex(result["stdout_hex"])))
expected_tools = [{"type": "function", "function": {k: v for k, v in tool.items() if k != "type"}}
                  for tool in tools]
assert translated["tools"] == expected_tools, translated

namespace_tools = [
    tools[0],
    {"type": "namespace", "name": "message_user", "description": "Talk to the user",
     "tools": [
         {"type": "function", "name": "request_user_input", "description": "Ask the user",
          "parameters": {"type": "object", "properties": {"question": {"type": "string"}}},
          "strict": True},
         {"type": "function", "name": "notify_user",
          "parameters": {"type": "object", "properties": {}}},
     ]},
]
result = convert({"input": [message("user", "Use tools")], "tools": namespace_tools})
assert result["exit"] == 0, result
translated = json.loads(decode_chunks(bytes.fromhex(result["stdout_hex"])))
expected_tools = [
    {"type": "function", "function": {k: v for k, v in namespace_tools[0].items() if k != "type"}},
    {"type": "function", "function": {
        "name": "zbn--message_user--request_user_input", "description": "Ask the user",
        "parameters": {"type": "object", "properties": {"question": {"type": "string"}}},
        "strict": True}},
    {"type": "function", "function": {
        "name": "zbn--message_user--notify_user", "parameters": {"type": "object", "properties": {}}}},
]
assert translated["tools"] == expected_tools, translated

mapping_tools = [
    {"type": "function", "name": "exec_command", "parameters": {"type": "object"}},
    {"type": "function", "name": "exec.command", "parameters": {"type": "object"}},
    {"type": "function", "name": "zbn--x", "parameters": {"type": "object"}},
    {"type": "namespace", "name": "a.b", "tools": [
        {"type": "function", "name": "c-d", "parameters": {"type": "object"}},
        {"type": "function", "name": "exec_command", "parameters": {"type": "object"}},
    ]},
]
result = convert({"input": [message("user", "Use tools")], "tools": mapping_tools})
assert result["exit"] == 0, result
translated = json.loads(decode_chunks(bytes.fromhex(result["stdout_hex"])))
assert [tool["function"]["name"] for tool in translated["tools"]] == [
    "exec_command",
    "zbf--exec-2ecommand",
    "zbf--zbn-2d-2dx",
    "zbn--a-2eb--c-2dd",
    "zbn--a-2eb--exec_command",
], translated

long_safe = "a" * 64
long_tools = [{"type": "function", "name": long_safe, "parameters": {"type": "object"}}]
result = convert({"input": [message("user", "Use tools")], "tools": long_tools})
assert result["exit"] == 0, result
translated = json.loads(decode_chunks(bytes.fromhex(result["stdout_hex"])))
assert translated["tools"][0]["function"]["name"] == long_safe, translated

replay_history = [
    message("user", "Use tools"),
    {"type": "function_call", "call_id": "c1", "name": "exec.command", "arguments": "{}"},
    {"type": "function_call", "call_id": "c2", "name": "c-d", "namespace": "a.b",
     "arguments": "{}"},
    {"type": "function_call_output", "call_id": "c2", "output": "done"},
]
result = convert({"input": replay_history})
assert result["exit"] == 0, result
translated = json.loads(decode_chunks(bytes.fromhex(result["stdout_hex"])))
assert translated["messages"][1:] == [
    {"role": "assistant", "content": None, "tool_calls": [
        {"id": "c1", "type": "function",
         "function": {"name": "zbf--exec-2ecommand", "arguments": "{}"}},
        {"id": "c2", "type": "function",
         "function": {"name": "zbn--a-2eb--c-2dd", "arguments": "{}"}},
    ]},
    {"role": "tool", "tool_call_id": "c2", "content": "done"},
], translated

parallel_history = [
    message("user", "Use tools"),
    {"type": "function_call", "call_id": "p1", "name": "ping", "arguments": "{}"},
    {"type": "function_call", "call_id": "p2", "name": "get_goal", "namespace": "goals",
     "arguments": "{}"},
    {"type": "function_call_output", "call_id": "p1", "output": "one"},
    {"type": "function_call_output", "call_id": "p2", "output": "two"},
]
result = convert({"input": parallel_history})
assert result["exit"] == 0, result
translated = json.loads(decode_chunks(bytes.fromhex(result["stdout_hex"])))
assert translated["messages"][1:] == [
    {"role": "assistant", "content": None, "tool_calls": [
        {"id": "p1", "type": "function",
         "function": {"name": "ping", "arguments": "{}"}},
        {"id": "p2", "type": "function",
         "function": {"name": "zbn--goals--get_goal", "arguments": "{}"}},
    ]},
    {"role": "tool", "tool_call_id": "p1", "content": "one"},
    {"role": "tool", "tool_call_id": "p2", "content": "two"},
], translated

history = [message("user", "Use ping"),
           {"type": "function_call", "call_id": "call_123", "name": "ping", "arguments": '{"text":"hi"}'},
           {"type": "function_call_output", "call_id": "call_123", "output": 'pong "hi"'}]
result = convert({"input": history})
assert result["exit"] == 0, result
translated = json.loads(decode_chunks(bytes.fromhex(result["stdout_hex"])))
assert translated["messages"][1:] == [
    {"role": "assistant", "content": None, "tool_calls": [{"id": "call_123", "type": "function",
      "function": {"name": "ping", "arguments": '{"text":"hi"}'}}]},
    {"role": "tool", "tool_call_id": "call_123", "content": 'pong "hi"'},
], translated

for request in [{"not_input": []}, {"input": [{"type": "function_call", "name": "exec_command"}]},
                {"input": [{"type": "messagE", "role": "user", "content": [part("ignored")]}]},
                {"input": [message("user", "ok") | {"content": [{"type": "input_image"}]}]},
                {"input": [message("user", "ok")], "tools": [{"type": "web_search"}]},
                {"input": [message("user", "ok")], "tools": [{"type": "fxxxxxxx", "name": "x",
                                                               "parameters": {}}]},
                {"input": [message("user", "ok")], "tools": [{"type": "namespace", "name": "n"}]},
                {"input": [message("user", "ok")], "tools": [{
                    "type": "namespace", "name": "n", "tools": [
                        {"type": "custom", "name": "x", "parameters": {}}]}]},
                {"input": [message("user", "ok")], "tools": [{
                    "type": "namespace", "name": "n", "tools": [
                        {"type": "function", "name": "x"}]}]},
                {"input": [message("user", "ok")], "tools": [{
                    "type": "namespace", "name": "n", "tools": [
                        {"type": "function", "parameters": {}}]}]},
                {"input": [message("user", "ok")], "tools": [{
                    "type": "namespace", "tools": [
                        {"type": "function", "name": "x", "parameters": {}}]}]},
                {"input": [message("user", "ok")], "tools": [{
                    "type": "function", "name": "a" * 65, "parameters": {}}]},
                {"input": [message("user", "ok")], "tools": [{
                    "type": "namespace", "name": "a" * 28, "tools": [
                        {"type": "function", "name": "b" * 30, "parameters": {}}]}]},
                {"input": [{"type": "function_call", "call_id": "c1", "arguments": "{}"}]},
                {"input": [{"type": "function_call", "call_id": "c1", "name": "ping"}]}]:
    result = convert(request)
    assert result["exit"] == 99, result
for model in [None, "", 7, [], {}]:
    request = {"input": [message("user", "ok")]}
    if model is not None:
        request["model"] = model
    result = convert(request, add_model=False)
    assert result["exit"] == 99, result
print("Message, tool definition, namespace mapping, and tool-history conversion passed")
