import test from "node:test";
import assert from "node:assert/strict";
import { ensurePython } from "../../electron/backend/bootstrap.mjs";

test("已有 Python 时直接复用", async () => {
  let calls = 0;
  const python = await ensurePython({}, { execute: async () => { calls++; return { code: 0, stdout: "python3" }; } });
  assert.equal(python, "python3");
  assert.equal(calls, 1);
});

test("空白服务器安装 Python 后重新检查", async () => {
  const results = [{ code: 1, stdout: "" }, { code: 0 }, { code: 0, stdout: "python3" }];
  const commands = [];
  const python = await ensurePython({}, { execute: async (_, command) => { commands.push(command); return results.shift(); } });
  assert.equal(python, "python3");
  assert.equal(commands.length, 3);
  assert.match(commands[1], /apt-get install -y python3/);
});

test("安装失败会报告原因", async () => {
  const results = [{ code: 1, stdout: "" }, { code: 1, stderr: "软件源不可用" }];
  await assert.rejects(ensurePython({}, { execute: async () => results.shift() }), /软件源不可用/);
});

test("缺少 Python 且无自动权限时返回可交互的安装权限错误", async () => {
  const results=[{code:1,stdout:""},{code:1,stderr:"安装 Python 需要 root 或免密 sudo 权限"}];
  await assert.rejects(ensurePython({}, {execute:async()=>results.shift()}),error=>error.code==="bootstrap_privilege");
});

test("本次 root 密码通过专用终端安装 Python，安装后再验证", async () => {
  const results=[{code:1,stdout:""},{code:0,stdout:"python3"}];
  const auth={method:"su",password:"fixture-secret"};
  let calls=0;
  const python=await ensurePython({}, {auth,execute:async()=>results.shift(),executePrivileged:async(_conn,script,options)=>{
    calls++;assert.equal(options.auth,auth);assert.ok(!script.includes(auth.password));return {code:0,stdout:"installed"};
  }});
  assert.equal(python,"python3");assert.equal(calls,1);
});
