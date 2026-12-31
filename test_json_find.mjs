import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import assert from 'node:assert/strict';

const zeroRoot = process.env.ZERO_SOURCE ?? `${process.env.HOME}/p/zerolang`;
const moduleUrl = (path) => pathToFileURL(resolve(zeroRoot, path)).href;
const { parseHexInput } = await import(moduleUrl('src/verify/parse-hex.ts'));
const { runArm64LeafEmu } = await import(moduleUrl('src/arm64/emu/runner.ts'));
const parsed = parseHexInput(await readFile(new URL('./json_find_member.arm64.hex', import.meta.url), 'utf8'));
assert.equal(parsed.ok, true);

const cases = [
  ['{"input":[1],"tools":[]}', 'input', 9],
  ['{"outer":{"input":123},"input":"ok"}', 'input', 31],
  ['{"outer":{"input":123}}', 'input', -1],
  ['{"x":"escaped \\\"input\\\": 4","input" : \t [1]}', 'input', 40],
  ['{"input":"value","tools":[]}', 'tools', 25],
  ['{}', 'input', -1],
  ['', 'input', -1],
];
const longObject = `{"prefix":"${'a'.repeat(44000)}","input":[1]}`;
cases.push([longObject, 'input', Buffer.from(longObject).indexOf('"input":') + 8]);

let state = 20261230;
const next = () => (state = (Math.imul(state, 1664525) + 1013904223) >>> 0);
const keys = ['input', 'model', 'tools', 'name', 'text', 'role', 'arguments'];
for (let i = 0; i < 128; i++) {
  const key = keys[next() % keys.length];
  const decoy = { [key]: [1, { nested: 'escaped "input": \\ { }' }] };
  const withKey = (next() >>> 31) === 0;
  const object = withKey
    ? { decoy, note: 'emoji 😀 and quoted "tools"', [key]: 123 }
    : { decoy, note: 'emoji 😀 and quoted "tools"' };
  const body = JSON.stringify(object);
  const needle = Buffer.from(`"${key}":`);
  const position = Buffer.from(body).lastIndexOf(needle);
  cases.push([body, key, withKey ? position + needle.length : -1]);
}

for (const [body, key, expected] of cases) {
  const object = Buffer.from(body);
  const keyBytes = Buffer.from(key);
  const result = runArm64LeafEmu({
    code: Uint8Array.from(parsed.bytes),
    stdin: Buffer.concat([object, keyBytes, Buffer.alloc(64 - keyBytes.length)]),
    regs: { x1: String(object.length), x2: `input+${object.length}`, x3: String(keyBytes.length) },
    limits: { timeoutMs: 3000, cpuMs: 3000, rssBytes: 16 * 1024 * 1024, stdoutCap: 1024, stderrCap: 1024 },
    trace: false, maxSteps: 0, maxInput: 1024 * 1024, requireNamespaces: false, verified: false,
  });
  assert.equal(result.error, '', `${body}: ${result.error} ${result.detail}`);
  assert.equal(result.run.outcome, 'returned', body);
  assert.equal(result.run.resultDec, String(expected), body);
}
console.log(`JSON member lookup: ${cases.length} emulator cases passed`);
