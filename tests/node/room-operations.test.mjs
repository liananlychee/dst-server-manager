import test from "node:test";
import assert from "node:assert/strict";
import {createRoomOperations,operationText} from "../../src/renderer/lib/room-operations.js";

function fixture(){
  const state={session:{id:"fixture"},busy:null,roomOperations:{}},calls=[],listeners=new Set();
  const ctx={state,setState:patch=>Object.assign(state,patch),onEvent:fn=>{listeners.add(fn);return()=>listeners.delete(fn);},
    runOp:async(_label,fn)=>{state.busy="running";try{return await fn();}finally{state.busy=null;}},
    call:async(method,params)=>{calls.push({method,params});if(method==="server.start"||method==="server.restart")return new Promise((resolve,reject)=>{ctx.finish=resolve;ctx.fail=reject;});return {valid:true};},
    reloadClusters:async()=>{calls.push({method:"reload"});}};
  const operations=createRoomOperations(ctx);
  return {ctx,state,calls,operations,emit:payload=>{for(const fn of listeners)fn({type:"agent.event",payload});}};
}

test("开服只提交一次，进度按请求匹配，完成后解除忙碌状态",async()=>{
  const f=fixture(),job=f.operations.run("start",{name:"3",shards:["Master","Caves"]});
  await new Promise(resolve=>setTimeout(resolve,0));
  await assert.rejects(f.operations.run("start",{name:"3"}),/进行/);
  assert.equal(f.calls.filter(c=>c.method==="server.start").length,1);
  const id=f.operations.get("3").requestId;
  f.emit({event:"server.progress",name:"3",requestId:"unrelated",message:"wrong"});
  assert.notEqual(f.operations.get("3").message,"wrong");
  f.emit({event:"server.progress",name:"3",requestId:id,stage:"mods",message:"正在下载模组"});
  assert.equal(f.operations.get("3").message,"正在下载模组");assert.equal(operationText(f.operations.get("3")),"开服中");
  f.ctx.finish({results:[{state:"ok"}]});await job;
  assert.equal(f.operations.get("3").status,"done");assert.equal(f.state.busy,null);
});

test("保存并重启先验证配置再等待保存，保存失败不执行重启",async()=>{
  const f=fixture();
  f.ctx.call=async(method,params)=>{f.calls.push({method,params});if(method==="server.save")throw Error("保存未完成");return {valid:true};};
  await assert.rejects(f.operations.run("restart",{name:"3",validateMods:true,saveFirst:true}),/保存未完成/);
  assert.deepEqual(f.calls.map(c=>c.method),["mods.validate","server.save"]);
  assert.equal(f.operations.get("3").status,"failed");assert.equal(f.state.busy,null);
});

test("模组写入或配置校验失败时停止流程，不保存、不关服",async()=>{
  const f=fixture();
  await assert.rejects(f.operations.run("restart",{name:"3",validateMods:true,saveFirst:true,before:async()=>{throw Error("模组保存失败");}}),/模组保存失败/);
  assert.deepEqual(f.calls,[]);
  f.ctx.call=async(method)=>{f.calls.push({method});throw Error("Lua 配置不正确");};
  await assert.rejects(f.operations.run("restart",{name:"3",validateMods:true,saveFirst:true}),/Lua/);
  assert.deepEqual(f.calls.map(c=>c.method),["mods.validate"]);
});

test("服务端返回世界启动失败时显示失败并允许重试",async()=>{
  const f=fixture(),first=f.operations.run("start",{name:"3"});
  await new Promise(resolve=>setTimeout(resolve,0));f.ctx.finish({results:[{state:"fail",message:"端口被占用"}]});
  await assert.rejects(first,/端口被占用/);assert.equal(f.operations.get("3").status,"failed");
  const second=f.operations.run("start",{name:"3"});await new Promise(resolve=>setTimeout(resolve,0));f.ctx.finish({results:[{state:"ok"}]});await second;
  assert.equal(f.calls.filter(c=>c.method==="server.start").length,2);
});
