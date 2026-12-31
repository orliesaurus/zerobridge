import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import assert from 'node:assert/strict';

const zeroRoot = process.env.ZERO_SOURCE ?? `${process.env.HOME}/p/zerolang`;
const moduleUrl = (path) => pathToFileURL(resolve(zeroRoot, path)).href;
const { parseHexInput } = await import(moduleUrl('src/verify/parse-hex.ts'));
const { runArm64LeafEmu } = await import(moduleUrl('src/arm64/emu/runner.ts'));
const parsed = parseHexInput(await readFile(new URL('./copy_span.arm64.hex', import.meta.url), 'utf8'));
assert.equal(parsed.ok, true);

for (const length of [0, 1, 2, 7, 64, 511, 4096]) {
  const source = Buffer.alloc(length);
  for (let i = 0; i < length; i++) source[i] = (i * 37 + 11) & 255;
  const result = runArm64LeafEmu({
    code: Uint8Array.from(parsed.bytes), stdin: Buffer.concat([source, Buffer.alloc(length, 0xa5)]),
    regs: { x0: `input+${length}`, x1: 'input', x2: String(length) },
    limits: { timeoutMs: 3000, cpuMs: 3000, rssBytes: 16 * 1024 * 1024, stdoutCap: 1024, stderrCap: 1024 },
    trace: false, maxSteps: 0, maxInput: 8192, requireNamespaces: false,
    rwInput: true, dumpInput: true, verified: false,
  });
  assert.equal(result.error, '', result.detail);
  assert.equal(result.run.outcome, 'returned');
  assert.equal(result.run.resultDec, String(length));
  assert.deepEqual(Buffer.from(result.inputAfter).subarray(length), source);
}
console.log('Copy span: 7 emulator cases passed');
