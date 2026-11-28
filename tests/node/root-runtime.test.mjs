import test from "node:test";
import assert from "node:assert/strict";
import { EventEmitter } from "node:events";
import { Duplex } from "node:stream";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { buildRootInstaller, inspectRootRuntime, installRootRuntime, deployRootAgent, rootCommand } from "../../electron/backend/root-runtime.mjs";
import { openRootFiles } from "../../electron/backend/root-files.mjs";

test("sudo 安装只授予固定 root 入口，不改 root SSH 登录策略，用户名拒绝注入",()=>{
  const script=buildRootInstaller("muxue","print('fixture')");
  assert.match(script,/install -y sudo/);
  assert.doesNotMatch(script,/sshd_config|NOPASSWD: ALL|usermod/);
  assert.throws(()=>buildRootInstaller("bad\nroot",""),/用户名/);
  assert.throws(()=>buildRootInstaller("root",""),/用户名/);
  assert.equal(rootCommand("read","/root/a'b"),"sudo -n -H -- /usr/local/sbin/linux-dst-panel read '/root/a'\\''b'");
});

test("root 入口检测要求协议及实际 root 身份，安装认证不携带密码到脚本",async()=>{
  assert.equal(await inspectRootRuntime({}, {execute:async()=>({code:1,stdout:""})}),null);
  assert.equal(await inspectRootRuntime({}, {execute:async()=>({code:0,stdout:'{"user":"muxue","protocol":1}'})}),null);
  const auth={method:"su",password:"fixture-secret"};let invoked=false;
  const info=await installRootRuntime({},"muxue",{auth,execute:async()=>({code:0,stdout:'{"user":"root","home":"/root","protocol":1}'}),privileged:async(_,script,options)=>{invoked=true;assert.equal(options.auth,auth);assert.ok(!script.includes(auth.password));return {code:0};}});
  assert.equal(invoked,true);assert.equal(info.home,"/root");
  await assert.rejects(installRootRuntime({},"muxue",{auth,privileged:async()=>({code:2,stderr:"apt failed"})}),/apt failed/);
});

test("root 脚本同步使用独立 stdin、校验内容哈希并返回 root 路径",async()=>{
  const source="print('fixture')\n";
  const stream=new EventEmitter();stream.stderr=new EventEmitter();stream.close=()=>{};
  stream.end=text=>{assert.equal(text,source);queueMicrotask(()=>{stream.emit("data",JSON.stringify({hash:crypto.createHash("sha256").update(source).digest("hex"),home:"/root",user:"root"}));stream.emit("close",0);});};
  const result=await deployRootAgent({},source,{open:async(_,command)=>{assert.equal(command,rootCommand("install"));return stream;}});
  assert.equal(result.root,true);assert.equal(result.remoteFile,"/root/.dst-panel/dst_agent.py");
});

function filesFixture(t,{failure=false}={}){
  const directory=fs.mkdtempSync(path.join(os.tmpdir(),"dst-root-transfer-"));t.after(()=>fs.rmSync(directory,{recursive:true,force:true}));
  const binary=Buffer.alloc(1024*1024+37);crypto.randomFillSync(binary);
  let uploaded=Buffer.alloc(0),channel,command;
  const conn={exec:(cmd,callback)=>{
    command=cmd;
    const writing=cmd.includes(" write ");
    channel=new Duplex({autoDestroy:false,read(){},write(chunk,_e,next){uploaded=Buffer.concat([uploaded,chunk]);next();},final(next){next();queueMicrotask(()=>{this.push(null);this.emit("close",failure?1:0);});}});
    channel.stderr=new EventEmitter();channel.close=()=>{channel.destroy(Error("cancel"));channel.emit("close",1);};
    callback(null,channel);
    if(!writing)queueMicrotask(()=>{channel.push(binary);channel.push(null);channel.emit("close",failure?1:0);});
  }};
  return {directory,binary,conn,get uploaded(){return uploaded;},get command(){return command;}};
}

test("root 存档流保持二进制内容和准确进度，不需要开放 root SFTP",async t=>{
  const f=filesFixture(t),files=openRootFiles(f.conn),local=path.join(f.directory,"input.zip"),download=path.join(f.directory,"output.zip");fs.writeFileSync(local,f.binary);
  const progress=[];
  await new Promise((resolve,reject)=>files.fastPut(local,"/root/.dst-panel/uploads/file.zip",{expectedSize:f.binary.length,step:(done,_n,total)=>progress.push([done,total])},e=>e?reject(e):resolve()));
  assert.ok(f.uploaded.equals(f.binary));assert.deepEqual(progress.at(-1),[f.binary.length,f.binary.length]);
  await new Promise((resolve,reject)=>files.fastGet("/root/.klei/backups/file.zip",download,{expectedSize:f.binary.length},e=>e?reject(e):resolve()));
  assert.ok(fs.readFileSync(download).equals(f.binary));files.end();
});

test("root 文件流保留远程失败退出码",async t=>{
  const f=filesFixture(t,{failure:true}),files=openRootFiles(f.conn),local=path.join(f.directory,"input.zip");fs.writeFileSync(local,f.binary);
  await assert.rejects(new Promise((resolve,reject)=>files.fastPut(local,"/root/.dst-panel/uploads/file.zip",{},e=>e?reject(e):resolve())),/传输失败/);
  files.end();
});


test("取消 root 下载只结束本次文件流，不断开 SSH", async t=>{
  const f=filesFixture(t),files=openRootFiles(f.conn),local=path.join(f.directory,"cancel.zip");
  let disconnected=false;f.conn.end=()=>{disconnected=true;};
  const pending=new Promise((resolve,reject)=>files.fastGet("/root/.klei/backups/file.zip",local,{},e=>e?reject(e):resolve()));
  files.end();
  await assert.rejects(pending,/cancel|取消|传输失败|Premature/);
  assert.equal(disconnected,false);
});
