import assert from "node:assert/strict";
import test from "node:test";
import { EventEmitter } from "node:events";
import { execPrivileged } from "../../electron/backend/privilege.mjs";

function terminal(reply) {
  const stream=new EventEmitter();stream.stderr=new EventEmitter();stream.close=()=>{};
  const sent=[];stream.write=text=>sent.push(text);
  let command;
  const conn={exec:(text,options,callback)=>{command=text;assert.equal(options.pty,true);callback(null,stream);queueMicrotask(()=>reply(stream,text));}};
  return {conn,sent,get command(){return command;}};
}

test("一次性认证密码仅写入终端，不进入命令或输出，分块回显也被隐藏",async()=>{
  const logs=[];
  const fixture=terminal((stream,command)=>{
    const marker=command.match(/__DSTP_BOOT_[a-f0-9]+__/)[0];
    stream.emit("data",Buffer.from("Pass"));stream.emit("data",Buffer.from("word: "));
    stream.emit("data",Buffer.from(marker+"\r\nfixt"));stream.emit("data",Buffer.from("ure-secret\nlast line"));stream.emit("close",0);
  });
  const result=await execPrivileged(fixture.conn,"echo installed",{auth:{method:"su",password:"fixture-secret"},onOutput:text=>logs.push(text)});
  assert.deepEqual(fixture.sent,["fixture-secret\n"]);
  assert.ok(!fixture.command.includes("fixture-secret"));assert.ok(!result.stdout.includes("fixture-secret"));assert.ok(!logs.join("").includes("fixture-secret"));
  assert.match(result.stdout,/last line/);assert.equal(result.code,0);
});

test("认证失败不会把 PAM 提示当作安装成功",async()=>{
  const fixture=terminal(stream=>{stream.emit("data",Buffer.from("Password: "));stream.emit("data",Buffer.from("Authentication failure\n"));stream.emit("close",1);});
  await assert.rejects(execPrivileged(fixture.conn,"echo installed",{auth:{method:"sudo",password:"fixture-secret"}}),/认证失败/);
});

test("认证后安装失败保留退出码，非法密码格式在执行前拒绝",async()=>{
  const fixture=terminal((stream,command)=>{const marker=command.match(/__DSTP_BOOT_[a-f0-9]+__/)[0];stream.emit("data",Buffer.from(marker+"\npackage failure\n"));stream.emit("close",2);});
  const result=await execPrivileged(fixture.conn,"exit 2",{auth:{method:"su",password:"fixture-secret"}});
  assert.equal(result.code,2);
  await assert.rejects(execPrivileged({},"",{auth:{method:"su",password:"line\nbreak"}}),/本次安装密码/);
});
