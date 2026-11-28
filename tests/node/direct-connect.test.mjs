import assert from "node:assert/strict";
import test from "node:test";
import { directConnectCode } from "../../src/renderer/lib/direct-connect.js";
import { ServerSession } from "../../electron/backend/session.mjs";

const config = { cluster: { "NETWORK.cluster_password": "test-password" }, shards: { Master: { ini: { "NETWORK.server_port": 10999 } } } };

test("首次连接事件中的会话详情及重新加载后的会话均自动带入 IP", () => {
  assert.equal(directConnectCode({ session: { state: "ready", status: { host: "root@192.0.2.1:2222" } } }, config), 'c_connect("192.0.2.1", 10999, "test-password")');
  assert.equal(directConnectCode({ session: { state: "ready", host: "root@192.0.2.1:2222", serverHost: "192.0.2.1" } }, config), 'c_connect("192.0.2.1", 10999, "test-password")');
});

test("使用匹配的连接档案，保留域名与完整 IPv6，不使用 SSH 端口", () => {
  const state = { session: { id: "connected" }, activeConnectionId: "other", connections: [{ id: "other", host: "wrong.example" }, { id: "connected", host: "dst.example" }] };
  assert.equal(directConnectCode(state, config), 'c_connect("dst.example", 10999, "test-password")');
  for (const session of [{ serverHost: "2001:db8::1" }, { host: "root@[2001:db8::1]:22" }, { host: "root@2001:db8::1:22" }]) {
    assert.equal(directConnectCode({ session }, config), 'c_connect("2001:db8::1", 10999, "test-password")');
  }
});

test("密码按 Lua 字符串转义，无密码省略参数，缺少地址时不生成空 IP 代码", () => {
  const state = { session: { serverHost: "dst.example" } };
  assert.equal(directConnectCode(state, { cluster: {} }), 'c_connect("dst.example", 10999)');
  assert.equal(directConnectCode(state, { cluster: { "NETWORK.cluster_password": 'a"b\\c\n2' } }), 'c_connect("dst.example", 10999, "a\\"b\\\\c\\0102")');
  assert.equal(directConnectCode({}, config), null);
  assert.equal(directConnectCode(state, { shards: { Master: { ini: { "NETWORK.server_port": 0 } } } }), null);
});

test("会话状态单独返回服务器地址，保留原 SSH 地址显示", () => {
  const session = new ServerSession({ record: { id: "a", username: "root", host: "2001:db8::1", port: 2222 } });
  assert.equal(session.status().serverHost, "2001:db8::1");
  assert.equal(session.status().host, "root@2001:db8::1:2222");
});
