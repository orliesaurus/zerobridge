import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import assert from 'node:assert/strict';

const zeroRoot = process.env.ZERO_SOURCE ?? `${process.env.HOME}/p/zerolang`;
const moduleUrl = (path) => pathToFileURL(resolve(zeroRoot, path)).href;
const { parseHexInput } = await import(moduleUrl('src/verify/parse-hex.ts'));
const { runArm64LeafEmu } = await import(moduleUrl('src/arm64/emu/runner.ts'));
const parsed = parseHexInput(await readFile(new URL('./chunk_header.arm64.hex', import.meta.url), 'utf8'));
assert.equal(parsed.ok, true);

for (const size of [0, 1, 9, 10, 15, 16, 255, 4096, 16777216, 4294967295]) {
  const result = runArm64LeafEmu({
    code: Uint8Array.from(parsed.bytes), stdin: Buffer.alloc(10),
    regs: { x0: 'input', x1: String(size) },
    limits: { timeoutMs: 3000, cpuMs: 3000, rssBytes: 16 * 1024 * 1024, stdoutCap: 1024, stderrCap: 1024 },
    trace: false, maxSteps: 0, requireNamespaces: false, rwInput: true, dumpInput: true, verified: false,
  });
  assert.equal(result.error, '', result.detail);
  assert.equal(result.run.outcome, 'returned');
  assert.equal(result.run.resultDec, '10');
  assert.equal(Buffer.from(result.inputAfter).toString(), `${size.toString(16).padStart(8, '0')}\r\n`);
}
console.log('Chunk header: 10 emulator cases passed');
