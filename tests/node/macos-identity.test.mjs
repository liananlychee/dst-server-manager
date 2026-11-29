import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { translateError } from "../../electron/backend/ssh.mjs";
const require = createRequire(import.meta.url);
const { withProductUuids } = require("../../build/macos-identity.cjs");

function thin(cpu = 0x100000c, subtype = 0) {
  const bytes = Buffer.alloc(80, 0xa5);
  bytes.writeUInt32LE(0xfeedfacf, 0);
  bytes.writeUInt32LE(cpu, 4); bytes.writeUInt32LE(subtype, 8);
  bytes.writeUInt32LE(1, 16); bytes.writeUInt32LE(24, 20);
  bytes.writeUInt32LE(0x1b, 32); bytes.writeUInt32LE(24, 36);
  return bytes;
}

test("主程序标识按产品和架构隔离，重复构建保持一致，只改 UUID 字节", () => {
  const source = thin(), before = Buffer.from(source);
  const result = withProductUuids(source, "com.lianlyn.dstpanel");
  assert.deepEqual(source, before);
  assert.deepEqual(result.subarray(0, 40), source.subarray(0, 40));
  assert.deepEqual(result.subarray(56), source.subarray(56));
  assert.notDeepEqual(result.subarray(40, 56), source.subarray(40, 56));
  assert.deepEqual(withProductUuids(result, "com.lianlyn.dstpanel"), result);
  assert.notDeepEqual(withProductUuids(source, "other.app").subarray(40, 56), result.subarray(40, 56));
  assert.notDeepEqual(withProductUuids(thin(0x1000007, 3), "com.lianlyn.dstpanel").subarray(40, 56), result.subarray(40, 56));
});

for (const fat64 of [false, true]) test(`通用${fat64 ? 64 : 32}位架构表保留两种架构与非 UUID 内容`, () => {
  const source = Buffer.alloc(384);
  source.writeUInt32BE(fat64 ? 0xcafebabf : 0xcafebabe, 0); source.writeUInt32BE(2, 4);
  const variants = [thin(0x1000007, 3), thin()];
  variants.forEach((bytes, i) => {
    const entry = 8 + i * (fat64 ? 32 : 20), offset = 128 + i * 128;
    source.writeUInt32BE(bytes.readUInt32LE(4), entry); source.writeUInt32BE(bytes.readUInt32LE(8), entry + 4);
    if (fat64) { source.writeBigUInt64BE(BigInt(offset), entry + 8); source.writeBigUInt64BE(BigInt(bytes.length), entry + 16); }
    else { source.writeUInt32BE(offset, entry + 8); source.writeUInt32BE(bytes.length, entry + 12); }
    bytes.copy(source, offset);
  });
  const result = withProductUuids(source, "com.lianlyn.dstpanel");
  assert.deepEqual(result.subarray(0, 128), source.subarray(0, 128));
  variants.forEach((bytes, i) => assert.deepEqual(result.subarray(128 + i * 128, 128 + i * 128 + bytes.length), withProductUuids(bytes, "com.lianlyn.dstpanel")));
  const invalid = Buffer.from(source); invalid.writeUInt32BE(0xffffffff, 8 + 8);
  const before = Buffer.from(invalid);
  assert.throws(() => withProductUuids(invalid, "com.lianlyn.dstpanel"), /Mach-O/);
  assert.deepEqual(invalid, before);
});

test("未知格式、截断或损坏命令拒绝修改", () => {
  for (const source of [Buffer.alloc(0), Buffer.alloc(80), thin().subarray(0, 48)]) {
    assert.throws(() => withProductUuids(source, "com.lianlyn.dstpanel"), /Mach-O/);
  }
  const invalid = thin(); invalid.writeUInt32LE(4, 36);
  assert.throws(() => withProductUuids(invalid, "com.lianlyn.dstpanel"), /Mach-O/);
});

test("Mac 主机不可达解释本地网络权限，其他连接错误保留真实原因", () => {
  assert.match(translateError(Error("connect EHOSTUNREACH"), "darwin"), /本地网络/);
  assert.doesNotMatch(translateError(Error("connect EHOSTUNREACH"), "win32"), /系统设置/);
  assert.match(translateError(Error("All configured authentication methods failed"), "darwin"), /认证失败/);
  assert.equal(translateError(Error("fixture failure"), "darwin"), "fixture failure");
});
