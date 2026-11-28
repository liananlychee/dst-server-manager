import test from "node:test";
import assert from "node:assert/strict";
import { onlineCount, onlineText, onlineTotal } from "../../src/renderer/lib/online-players.js";

test("在线数采用实时房间快照，停服为零，失败保持未知", () => {
  assert.equal(onlineCount({ running: true, playerCount: 4, players: [] }), 4);
  assert.equal(onlineCount({ running: true, playerCount: null, players: [] }), null);
  assert.equal(onlineText({ running: true, playersAvailable: false, players: [] }), "—");
  assert.equal(onlineCount({ running: false, playerCount: 7, players: [{}] }), 0);
  assert.equal(onlineCount({ running: true, players: [{}, {}] }), 2);
  assert.equal(onlineTotal([{ running: true, playerCount: 4 }, { running: false }]), 4);
  assert.equal(onlineTotal([{ running: true, playerCount: 4 }, { running: true, playerCount: null }]), null);
  assert.equal(onlineTotal([]), 0);
});
