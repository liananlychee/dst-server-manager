const fs = require("node:fs");
const path = require("node:path");
const crypto = require("node:crypto");

// macOS 的本地网络权限使用主程序 LC_UUID 识别应用。预编译 Electron
// 的 UUID 被所有同版本应用共用，必须在签名前按本产品和架构稳定生成。
function productUuid(appId, cpu, subtype) {
  const bytes = crypto.createHash("sha256")
    .update(`dst-panel.local-network\0${appId}\0${cpu}\0${subtype}`).digest().subarray(0, 16);
  bytes[6] = (bytes[6] & 0x0f) | 0x80;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  return bytes;
}

function withProductUuids(source, appId) {
  if (!appId) throw new Error("缺少 macOS 应用标识");
  const output = Buffer.from(source);
  const patches = [];
  const thin = (offset, size) => {
    if (size < 32 || offset < 0 || offset + size > output.length || output.readUInt32LE(offset) !== 0xfeedfacf)
      throw new Error("不支持或损坏的 Mach-O 主程序");
    const cpu = output.readUInt32LE(offset + 4), subtype = output.readUInt32LE(offset + 8);
    const count = output.readUInt32LE(offset + 16), length = output.readUInt32LE(offset + 20);
    const end = offset + 32 + length;
    if (end > offset + size || count > Math.floor(length / 8)) throw new Error("Mach-O 命令越界");
    let position = offset + 32, uuidOffset;
    for (let i = 0; i < count; i++) {
      if (position + 8 > end) throw new Error("Mach-O 命令截断");
      const command = output.readUInt32LE(position), commandSize = output.readUInt32LE(position + 4);
      if (commandSize < 8 || position + commandSize > end) throw new Error("Mach-O 命令长度无效");
      if (command === 0x1b) {
        if (commandSize !== 24 || uuidOffset !== undefined) throw new Error("Mach-O UUID 命令无效");
        uuidOffset = position + 8;
      }
      position += commandSize;
    }
    if (position !== end || uuidOffset === undefined) throw new Error("Mach-O 缺少有效 UUID");
    patches.push({offset: uuidOffset, bytes: productUuid(appId, cpu, subtype)});
  };
  if (output.length < 4) throw new Error("Mach-O 文件截断");
  const magic = output.readUInt32BE(0);
  if (magic === 0xcafebabe || magic === 0xcafebabf) {
    if (output.length < 8) throw new Error("Mach-O 通用头截断");
    const count = output.readUInt32BE(4), entrySize = magic === 0xcafebabe ? 20 : 32;
    if (!count || count > Math.floor((output.length - 8) / entrySize)) throw new Error("Mach-O 架构表越界");
    const ranges = [];
    for (let i = 0; i < count; i++) {
      const entry = 8 + i * entrySize;
      const offset = entrySize === 20 ? output.readUInt32BE(entry + 8) : Number(output.readBigUInt64BE(entry + 8));
      const size = entrySize === 20 ? output.readUInt32BE(entry + 12) : Number(output.readBigUInt64BE(entry + 16));
      if (!Number.isSafeInteger(offset) || !Number.isSafeInteger(size) || offset < 8 + count * entrySize ||
          ranges.some(r => offset < r.end && offset + size > r.start)) throw new Error("Mach-O 架构范围无效");
      thin(offset, size);
      if (output.readUInt32LE(offset + 4) !== output.readUInt32BE(entry) ||
          output.readUInt32LE(offset + 8) !== output.readUInt32BE(entry + 4)) throw new Error("Mach-O 架构标记不一致");
      ranges.push({start: offset, end: offset + size});
    }
  } else thin(0, output.length);
  for (const patch of patches) patch.bytes.copy(output, patch.offset);
  return output;
}

module.exports = async function afterPack(context) {
  if (context.electronPlatformName !== "darwin") return;
  const info = context.packager.appInfo;
  const executable = path.join(context.appOutDir, `${info.productFilename}.app`, "Contents", "MacOS", info.productFilename);
  const original = fs.readFileSync(executable);
  const updated = withProductUuids(original, info.id);
  if (!updated.equals(original)) fs.writeFileSync(executable, updated);
};
module.exports.withProductUuids = withProductUuids;
