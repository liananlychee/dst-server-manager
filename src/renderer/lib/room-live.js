import { delegate, esc, setHTML } from "./dom.js";
import { characterName } from "./format.js";
import { noteHtml, panel } from "./widgets.js";

export function mountRoomLive(root,ctx,name) {
  let disposed=false,pending=null,mods=null,players=null,modsError="",playersError="",lastMods=0;
  const sessionId=ctx.state.session?.id;
  const valid=()=>!disposed && root.isConnected && ctx.state.session?.id===sessionId && (ctx.cluster?.()?.name ?? name)===name;
  function renderMods(){
    const body=root.querySelector("[data-room-live-mods]");
    if(!body||!valid())return;
    if(modsError){body.innerHTML=noteHtml(esc(modsError),"warn","alert");return;}
    if(!mods){body.innerHTML='<div class="loading"><span class="spinner"></span>正在读取启用模组…</div>';return;}
    const merged=new Map(),errors=[];
    for(const [shard,world] of Object.entries(mods.worlds||{})){
      if(world.error){errors.push((shard==="Master"?"地面":"洞穴")+"："+world.error);continue;}
      for(const mod of world.mods||[]){
        if(!mod.enabled)continue;
        const item=merged.get(mod.id)||{...mod,worlds:[]};item.worlds.push(shard==="Master"?"地面":"洞穴");merged.set(mod.id,item);
      }
    }
    body.innerHTML=(errors.length?noteHtml(esc(errors.join("；")),"warn","alert"):"")+
      '<div class="hint room-live-summary">按配置开关统计；'+merged.size+' 个启用模组，修改后重启对应世界生效</div>'+
      (merged.size?'<div class="room-live-list">'+[...merged.values()].map(mod=>'<div class="room-live-mod" data-room-enabled-mod="'+esc(mod.id)+'"><div class="grow"><strong>'+esc(mod.name||"Workshop "+mod.id)+'</strong><div class="mono-sm hint">workshop-'+esc(mod.id)+'</div></div><span class="badge">'+esc(mod.worlds.join(" / "))+'</span></div>').join("")+'</div>':'<div class="empty">当前没有启用的模组</div>');
  }
  function renderPlayers(){
    const body=root.querySelector("[data-room-live-players]");
    if(!body||!valid())return;
    if(playersError){body.innerHTML=noteHtml(esc(playersError),"warn","alert");return;}
    if(!players){body.innerHTML='<div class="loading"><span class="spinner"></span>正在读取在线玩家…</div>';return;}
    if(!players.running){body.innerHTML='<div class="empty">房间未运行，启动后显示在线玩家</div>';return;}
    if(players.playersAvailable===false||players.count===null){body.innerHTML=noteHtml(esc(players.playersError||"暂时无法读取在线玩家，请刷新重试"),"warn","alert");return;}
    body.innerHTML='<div class="hint room-live-summary">'+esc(players.count??players.players?.length??0)+' 位在线玩家 · 每 5 秒刷新</div>'+
      (players.players?.length?'<div class="room-live-list">'+players.players.map(player=>{
        const world=player.shard==="Master"?"地面":player.shard==="Caves"?"洞穴":player.state==="migrating"?"切换世界中":"选角或连接中";
        return '<div class="room-live-player" data-room-live-player="'+esc(player.klei)+'"><div class="room-live-player-head"><div class="grow"><strong>'+esc(player.name||"未记录昵称")+'</strong> '+(player.admin?'<span class="badge amber">管理员</span>':"")+'</div><span class="badge">'+esc(world)+'</span></div><div class="room-player-character">'+esc(characterName(player.prefab))+(player.prefab?' <span class="mono-sm hint">'+esc(player.prefab)+'</span>':"")+'</div><dl class="room-player-identifiers"><dt>Klei ID</dt><dd>'+esc(player.klei||"—")+'</dd><dt>Steam ID</dt><dd>'+esc(player.steam||"—")+'</dd></dl></div>';
      }).join("")+'</div>':'<div class="empty">当前没有玩家在线</div>');
  }
  setHTML(root,'<div class="room-live-grid">'+panel({title:"启用的模组",actions:'<button class="btn sm" data-room-live-action="mods">管理模组</button>',body:'<div data-room-live-mods></div>'})+
    panel({title:"在线玩家与角色",actions:'<button class="btn sm" data-room-live-action="refresh">刷新列表</button>',body:'<div data-room-live-players></div>'})+'</div>');
  renderMods();renderPlayers();
  async function refresh(force=false){
    if(!valid())return;
    if(pending)return pending;
    const loadMods=force||!mods||Date.now()-lastMods>20000;
    const button=root.querySelector('[data-room-live-action="refresh"]');button.disabled=true;
    pending=(async()=>{
      const tasks=[Promise.resolve().then(()=>ctx.call("players.list",{name,refresh:force}))];
      if(loadMods)tasks.push(Promise.resolve().then(()=>ctx.call("mods.list",{name})));
      const results=await Promise.allSettled(tasks);
      if(!valid())return;
      if(results[0].status==="fulfilled"){players=results[0].value;playersError="";}else{playersError=results[0].reason?.message||"读取玩家失败";}
      if(loadMods){
        if(results[1].status==="fulfilled"){mods=results[1].value;modsError="";lastMods=Date.now();}else{modsError=results[1].reason?.message||"读取模组失败";}
      }
      renderMods();renderPlayers();
    })().finally(()=>{pending=null;if(valid())button.disabled=false;});
    return pending;
  }
  const remove=delegate(root,"click","[data-room-live-action]",(_event,node)=>node.dataset.roomLiveAction==="mods"?ctx.navigate("mods"):refresh(true));
  refresh();
  return {refresh,destroy(){disposed=true;remove();}};
}
