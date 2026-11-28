import test from "node:test";
import assert from "node:assert/strict";
import { EventEmitter } from "node:events";
import { AgentRpc } from "../../electron/backend/agent.mjs";

test("分片 UTF-8 响应保留中文存档名和设置", async () => {
  const stream = new EventEmitter();
  stream.stderr = new EventEmitter();
  stream.write = () => {};
  const rpc = new AgentRpc(stream);
  const pending = rpc.call("backups.import", { file: "原存档.zip" });
  const data = { cluster: "2", displayName: "月之森女子学校", warnings: ["已保留模组设置"] };
  const bytes = Buffer.from(JSON.stringify({ id: 1, ok: true, data }) + "\n");
  for (const byte of bytes) stream.emit("data", Buffer.from([byte]));
  assert.deepEqual(await pending, data);
  rpc.shutdown("test complete");
});
