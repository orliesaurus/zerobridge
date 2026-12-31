import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import assert from 'node:assert/strict';

const zeroRoot = process.env.ZERO_SOURCE ?? `${process.env.HOME}/p/zerolang`;
const moduleUrl = (path) => pathToFileURL(resolve(zeroRoot, path)).href;
const { parseHexInput } = await import(moduleUrl('src/verify/parse-hex.ts'));
const { runArm64LeafEmu } = await import(moduleUrl('src/arm64/emu/runner.ts'));
const parsed = parseHexInput(await readFile(new URL('./json_array_next.arm64.hex', import.meta.url), 'utf8'));
assert.equal(parsed.ok, true);

const values = ['hello "world"', 0, null, { text: '😀', nested: [1, 2] }, [true, false]];
const encoded = values.map((value) => Buffer.from(JSON.stringify(value)));
const parts = [Buffer.from('[  ')];
const cases = [];
let position = 3;
let cursor = 1;
for (const [index, value] of encoded.entries()) {
  cases.push([cursor, position]);
  parts.push(value);
  position += value.length;
  cursor = position;
  if (index < encoded.length - 1) {
    parts.push(Buffer.from(', \n'));
    position += 3;
  }
}
parts.push(Buffer.from('  ]'));
cases.push([cursor, -1]);
const array = Buffer.concat(parts);
cases.push([array.length, -1], [array.length + 1, -1]);

for (const [offset, expected] of cases) {
  const result = runArm64LeafEmu({
    code: Uint8Array.from(parsed.bytes), stdin: array, regs: { x2: String(offset) },
    limits: { timeoutMs: 3000, cpuMs: 3000, rssBytes: 16 * 1024 * 1024, stdoutCap: 1024, stderrCap: 1024 },
    trace: false, maxSteps: 0, requireNamespaces: false, verified: false,
  });
  assert.equal(result.error, '', result.detail);
  assert.equal(result.run.outcome, 'returned');
  assert.equal(result.run.resultDec, String(expected));
}
console.log(`JSON array iteration: ${cases.length} emulator cases passed`);
