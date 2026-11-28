const LABELS = {start:"启动房间",stop:"关闭房间",restart:"保存并重启房间"};
export function operationText(operation) {
  if(operation?.status!=="running")return "";
  return operation.action==="start"?"开服中":operation.action==="restart"?"重启中":"关服中";
}

export function createRoomOperations(ctx) {
  const listeners=new Set();
  const key=name=>String(ctx.state.session?.id||"")+"::"+name;
  const get=name=>ctx.state.roomOperations?.[key(name)];
  function update(id,requestId,patch) {
    const previous=ctx.state.roomOperations?.[id];
    if(previous?.requestId!==requestId)return;
    ctx.setState({roomOperations:{...ctx.state.roomOperations,[id]:{...previous,...patch}}});
    for(const fn of listeners)fn();
  }
  const off=ctx.onEvent?.(event=>{
    const payload=event.type==="agent.event"?event.payload:event;
    if(payload?.event!=="server.progress")return;
    const id=key(payload.name),current=ctx.state.roomOperations?.[id];
    if(current?.status==="running" && current.requestId===payload.requestId)update(id,current.requestId,{stage:payload.stage,message:payload.message});
  });
  return {
    get,
    subscribe(fn){listeners.add(fn);return()=>listeners.delete(fn);},
    async run(action,{name,shards,options,saveFirst=false,validateMods=false,before}={}) {
      if(!LABELS[action])throw Error("不支持的房间操作");
      if(ctx.state.busy || get(name)?.status==="running")throw Error("操作正在进行，请等待完成");
      const id=key(name),sessionId=ctx.state.session?.id,requestId=crypto.randomUUID();
      const operation={requestId,name,action,status:"running",stage:"preparing",message:action==="start"?"正在准备开服":"正在准备操作"};
      ctx.setState({roomOperations:{...ctx.state.roomOperations,[id]:operation}});
      for(const fn of listeners)fn();
      try {
        return await ctx.runOp(LABELS[action],async()=>{
          await before?.();
          if(validateMods){
            update(id,requestId,{stage:"validating",message:"正在确认模组修改已保存并校验配置"});
            await ctx.call("mods.validate",{name,shards});
          }
          if(saveFirst){
            update(id,requestId,{stage:"saving",message:"正在保存游戏进度，等待写入完成"});
            await ctx.call("server.save",{name});
          }
          const result=await ctx.call("server."+action,{name,shards,...(options?{options}:{}),requestId});
          const failed=result.results?.filter(item=>item.state==="fail"||item.stopped===false)||[];
          if(failed.length)throw Error(failed.map(item=>item.message||"世界操作失败").join("；"));
          if(ctx.state.session?.id===sessionId)await ctx.reloadClusters({silent:true});
          update(id,requestId,{status:"done",stage:"done",message:"操作完成"});
          return result;
        });
      }catch(error){update(id,requestId,{status:"failed",stage:"failed",message:error.message||"操作失败"});throw error;}
    },
    disconnect(){
      for(const [id,op] of Object.entries(ctx.state.roomOperations||{})){
        if(op.status==="running")update(id,op.requestId,{status:"failed",message:"连接已断开，请重连后核对房间状态"});
      }
    },
    destroy(){off?.();listeners.clear();},
  };
}
