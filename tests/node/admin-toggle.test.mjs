import test from 'node:test';
import assert from 'node:assert/strict';
import consolePage from '../../src/renderer/pages/console.js';

// Mount the real page and drive its delegated click handler with a small DOM stub.
test('在线管理员可以取消并撤回待生效的取消，重复点击只提交一次', async t => {
  const toasts = [];
  t.mock.method(globalThis, 'setTimeout', () => 0);
  const originalDocument = globalThis.document;
  const originalFrame = globalThis.requestAnimationFrame;
  t.after(() => {globalThis.document = originalDocument;globalThis.requestAnimationFrame = originalFrame;});
  globalThis.document = {
    getElementById: () => ({appendChild: node => toasts.push(node)}),
    createElement: () => ({classList: {add() {}, remove() {}}, remove() {}}),
  };
  globalThis.requestAnimationFrame = fn => fn();
  const log = {dataset: {}, scrollHeight: 0, scrollTop: 0, clientHeight: 0, childElementCount: 0, insertAdjacentHTML() {}};
  const players = {dataset: {}, isConnected: true, innerHTML: ''};
  const handlers = new Set();
  let button;
  const root = {
    set innerHTML(_value) {},
    querySelector: selector => selector === '[data-log]' ? log : selector === '[data-players]' ? players : null,
    querySelectorAll: () => button ? [button] : [],
    addEventListener: (_event, handler) => handlers.add(handler),
    removeEventListener: (_event, handler) => handlers.delete(handler),
    contains: node => node === button,
  };
  let configured = true, release, complete;
  let hold = true;
  const writes = [];
  const ctx = {
    cluster: () => ({name: '1', displayName: 'Test', hasCaves: true}),
    state: {session: {id: 'fixture'}},
    onEvent: () => () => {},
    runOp: (_name, run) => run(),
    reloadClusters: async () => complete?.(),
    call: async (method, params) => {
      if (method === 'console.log') return {};
      if (method === 'players.list') return {running: true, count: 1, players: [{klei: 'KU_one', name: 'Player', admin: true, adminConfigured: configured}]};
      assert.equal(method, 'players.setList');
      writes.push(params);
      if (hold) await new Promise(resolve => {release = resolve;});
      configured = params.enabled;
      return {lists: {adminlist: configured ? ['KU_one'] : []}, restartRequired: true};
    },
  };
  const page = await consolePage.mount(root, ctx);
  t.after(() => page.destroy());
  function pickButton() {
    const html = players.innerHTML.match(/<button[^>]*data-player-act="admin"[^>]*>/)?.[0];
    assert.ok(html);
    assert.doesNotMatch(html, /\bdisabled\b/);
    button = {dataset: {playerAct: 'admin', admin: html.match(/data-admin="([^"]+)"/)[1], klei: 'KU_one', name: 'Player'},
      disabled: false, setAttribute() {}, removeAttribute() {}, closest: selector => selector === '[data-player-act]' ? button : null};
    return html;
  }
  const click = () => {for (const handler of handlers) handler({target: button});};
  assert.match(pickButton(), /title="取消管理员"/);
  const cancelled = new Promise(resolve => {complete = resolve;});
  click();click();
  assert.equal(writes.length, 1);
  assert.equal(writes[0].enabled, false);
  assert.equal(button.disabled, true);
  release();await cancelled;
  assert.match(players.innerHTML, /待取消管理员 · 重启后生效/);
  assert.match(pickButton(), /title="设为管理员"/);
  hold = false;
  const restored = new Promise(resolve => {complete = resolve;});
  click();await restored;
  assert.deepEqual(writes.map(row => row.enabled), [false, true]);
  assert.doesNotMatch(players.innerHTML, /待取消管理员/);
  assert.match(pickButton(), /title="取消管理员"/);
  assert.ok(toasts.some(node => node.innerHTML.includes('已取消 Player 的管理员权限')));
});
