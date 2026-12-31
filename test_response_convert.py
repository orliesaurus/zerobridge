"""Check Chat Completions to Responses event translation in ZeroLang."""
import json
import os
from pathlib import Path
import subprocess

HERE = Path(__file__).resolve().parent
ZERO = Path(os.environ.get('ZERO_SOURCE', Path.home() / 'p/zerolang'))

def convert_events(message, expected_exit=0, include_usage=False):
    response = {'choices': [{'message': message}]}
    if include_usage:
        response['usage'] = {'prompt_tokens': 12, 'completion_tokens': 5, 'total_tokens': 17}
    payload = json.dumps(response)
    cmd = ['node', str(ZERO / 'src/cli.ts'), 'xplat-run', '--mode', 'emu', '--target', 'darwin-aarch64',
           '--file', str(HERE / 'response_convert_fixture.arm64.hex'), '--rodata', str(HERE / 'response_convert.rodata'),
           '--slots', 'host_exit,host_read,host_write,host_mem_alloc', '--stdin', payload, '--compact']
    run = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=True)
    outcome = json.loads(run.stdout)
    assert outcome['exit'] == expected_exit, outcome
    if expected_exit:
        return None
    data = bytes.fromhex(outcome['stdout_hex'])
    payload = bytearray()
    while True:
        head, data = data.split(b'\r\n', 1)
        n = int(head, 16)
        if n == 0:
            assert data == b'\r\n'
            break
        payload.extend(data[:n])
        assert data[n:n+2] == b'\r\n'
        data = data[n+2:]
    events = []
    for block in payload.decode().split('\n\n'):
        if block:
            lines = block.splitlines()
            event = json.loads(lines[1].removeprefix('data: '))
            assert lines[0] == 'event: ' + event['type'], lines
            events.append(event)
    if include_usage:
        assert events[-1]['response']['usage'] == {'input_tokens': 12, 'output_tokens': 5, 'total_tokens': 17}
    else:
        assert 'usage' not in events[-1]['response']
    return events


def convert(message, expected_exit=0, include_usage=False):
    events = convert_events(message, expected_exit, include_usage)
    if expected_exit:
        return None
    assert [event['type'] for event in events] == ['response.created', 'response.output_item.done', 'response.completed']
    return events[1]['item']

item = convert({'role': 'assistant', 'content': 'Hello, "world"! 😀'}, include_usage=True)
assert item['type'] == 'message' and item['content'][0]['text'] == 'Hello, "world"! 😀', item
item = convert({'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'call_123', 'type': 'function',
                'function': {'name': 'exec_command', 'arguments': '{"cmd":"printf hi"}'}}]})
assert item['type'] == 'function_call' and item['call_id'] == 'call_123', item
assert item['name'] == 'exec_command' and json.loads(item['arguments']) == {'cmd': 'printf hi'}, item
item = convert({'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'call_1', 'type': 'function',
                'function': {'name': 'zbf--exec-2ecommand', 'arguments': '{}'}}]})
assert item['name'] == 'exec.command' and 'namespace' not in item, item
item = convert({'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'call_1', 'type': 'function',
                'function': {'name': 'zbn--message_user--request_user_input', 'arguments': '{}'}}]})
assert item['name'] == 'request_user_input' and item['namespace'] == 'message_user', item
item = convert({'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'call_1', 'type': 'function',
                'function': {'name': 'zbn--a-2eb--c-2dd', 'arguments': '{}'}}]})
assert item['name'] == 'c-d' and item['namespace'] == 'a.b', item
for bad_name in ['zbn--bad', 'zbf--bad-zz', 'zbn----name']:
    convert({'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'call_1', 'type': 'function',
            'function': {'name': bad_name, 'arguments': '{}'}}]}, expected_exit=99)
call_1 = {'id': 'call_1', 'type': 'function', 'function': {'name': 'exec_command', 'arguments': '{}'}}
call_2 = {'id': 'call_2', 'type': 'function',
          'function': {'name': 'zbn--goals--get_goal', 'arguments': '{"x":1}'}}
events = convert_events({'role': 'assistant', 'content': None, 'tool_calls': [call_1, call_2]})
assert [event['type'] for event in events] == [
    'response.created', 'response.output_item.done', 'response.output_item.done', 'response.completed']
assert events[1]['output_index'] == 0 and events[2]['output_index'] == 1
assert events[1]['item']['call_id'] == 'call_1' and events[1]['item']['name'] == 'exec_command'
assert events[2]['item']['call_id'] == 'call_2' and events[2]['item']['name'] == 'get_goal'
assert events[2]['item']['namespace'] == 'goals'
print('Chat response conversion: message, mapped calls, multiple calls, and malformed mapping passed')
