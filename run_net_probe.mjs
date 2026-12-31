import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const zeroRoot = process.env.ZERO_SOURCE ?? `${process.env.HOME}/p/zerolang`;
const helper = process.env.ZERO_GUEST_HELPER;
if (!helper) throw new Error('ZERO_GUEST_HELPER must name the macOS guest helper');

const moduleUrl = (relative) => pathToFileURL(resolve(zeroRoot, relative)).href;
const { parseHexInput } = await import(moduleUrl('src/verify/parse-hex.ts'));
const { runDarwinPortableNative } = await import(moduleUrl('src/xplat/run-darwin.ts'));
const coreFile = process.env.ZERO_CORE_FILE ?? new URL('./net_probe.arm64.hex', import.meta.url);
const slots = (process.env.ZERO_CORE_SLOTS ?? 'host_exit,host_read,host_write,host_tcp_connect').split(',');
const source = await readFile(coreFile, 'utf8');
const parsed = parseHexInput(source);
if (!parsed.ok) throw new Error(parsed.error.message);
const rodata = process.env.ZERO_RODATA_FILE ? await readFile(process.env.ZERO_RODATA_FILE) : undefined;

const result = runDarwinPortableNative({
  coreBytes: parsed.bytes,
  rodataBytes: rodata,
  allowedHostSlots: slots,
  guestExecPath: helper,
  stdin: process.env.ZERO_FIXTURE_STDIN ?? '',
  sandbox: true,
  sandboxAllowNet: true,
  timeoutMs: 5000,
});
console.log(JSON.stringify({
  ok: result.ok,
  outcome: result.outcome,
  exit: result.exit,
  stdout: result.stdout,
  error: result.error,
}));
if (!result.ok) process.exitCode = 1;
