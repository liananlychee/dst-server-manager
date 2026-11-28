import { delegate, el, esc, openModal, setHTML, toast, confirmDialog } from "./dom.js";
import { fieldHtml, noteHtml, panel, selectHtml } from "./widgets.js";

export function mountRootRuntime(root,ctx,{onBusyChanged,onChanged,isBlocked}={}) {
  let disposed=false,busy=false,dialog=null;
  function render(){
    if(disposed)return;
    const session=ctx.state.session||{},user=session.sshUser||ctx.state.system?.user||"当前 SSH 用户";
    const enabled=Boolean(session.runAsRoot || user==="root");
    setHTML(root,panel({title:"sudo 与游戏运行账号",sub:"SSH 登录账号和游戏运行账号可以分别设置",body:
      '<div class="stack"><dl class="kv"><dt>SSH 登录用户</dt><dd>'+esc(user)+'</dd><dt>游戏运行用户</dt><dd><strong>'+esc(enabled?"root":user)+'</strong></dd><dt>游戏与存档目录</dt><dd class="mono-sm">'+esc(enabled?"/root/Steam · /root/.klei":(ctx.state.system?.home||"~")+"/Steam · "+(ctx.state.system?.home||"~")+"/.klei")+'</dd></dl>'+
      noteHtml("安装 sudo 后，仅授权当前 SSH 用户使用本面板的 root 管理入口；无需开放 root 的 SSH 密码登录。启用后，游戏、模组、存档、备份和定时任务统一归 root 管理。切换账号不会自动迁移其他用户的文件。")+
      '<div class="row wrap">'+(user==="root"?'<span class="badge ok">当前已直接以 root 登录，无需 sudo</span>':
        '<button class="btn '+(enabled?"":"primary")+'" data-root-action="enable" '+(busy?'disabled':'')+'>'+(enabled?"修复 sudo 与 root 管理入口":"安装 sudo 并启用 root 部署")+'</button>'+
        (enabled?'<button class="btn" data-root-action="disable" '+(busy?'disabled':'')+'>撤销 root 管理授权</button>':""))+
      '<span class="hint">此设置按服务器保存，重连后继续使用所选账号。</span></div></div>'}));
  }
  function setBusy(value){busy=value;onBusyChanged?.(value);render();}
  async function configure(enabled,auth){
    if(busy||disposed||isBlocked?.())return;
    setBusy(true);
    try{
      const status=await ctx.runOp(enabled?"安装 sudo 并启用 root 管理":"撤销 root 管理授权",()=>ctx.invoke("session.configureRoot",{enabled,auth}));
      if(disposed)return;
      ctx.setState({session:status,system:status.system});
      dialog?.close();
      toast(enabled?"sudo 已就绪，当前以 root 管理；下一步可一键部署游戏":"已恢复当前 SSH 用户管理，root 游戏数据保留","ok",6000);
      await onChanged?.();
    }finally{if(auth)auth.password="";if(!disposed)setBusy(false);}
  }
  function authorize(){
    if(dialog)return;
    const body=el("div","stack",noteHtml("将安装 sudo，并授予当前 SSH 用户通过面板以 root 管理游戏的权限。只安装 sudo 和管理入口；游戏由你随后点击一键部署。root 密码仅用于本次认证，不保存。")+
      fieldHtml("本次安装权限",selectHtml("root-auth",[["su","root 密码（su）"],["sudo","当前用户密码（sudo）"],["auto","已有免密 sudo 权限"]],"su"))+
      '<input class="input" type="password" data-root-password autocomplete="off" placeholder="填写 root 密码">'+
      '<div class="connection-editor-error" data-root-error role="alert" hidden></div>');
    const footer=el("div","","<button class='btn ghost' data-root-cancel>取消</button><button class='btn primary' data-root-submit>安装 sudo 并启用 root</button>");
    dialog=openModal({title:"安装 sudo 并启用 root 部署",body,footer,size:"md",onClose:()=>{body.querySelector("[data-root-password]").value="";dialog=null;}});
    const method=body.querySelector('[data-field="root-auth"]'),password=body.querySelector("[data-root-password]"),error=body.querySelector("[data-root-error]");
    method.onchange=()=>{password.value="";password.hidden=method.value==="auto";password.placeholder=method.value==="sudo"?"填写当前用户的 sudo 密码":"填写 root 密码";};
    footer.querySelector("[data-root-cancel]").onclick=()=>dialog?.close();
    footer.querySelector("[data-root-submit]").onclick=async()=>{
      if(busy)return;
      if(method.value!=="auto"&&!password.value){error.hidden=false;error.textContent="请填写本次安装密码";return;}
      const auth={method:method.value,password:password.value};password.value="";error.hidden=true;
      footer.querySelectorAll("button").forEach(n=>n.disabled=true);method.disabled=true;password.disabled=true;
      try{await configure(true,auth);}
      catch(err){if(dialog){error.hidden=false;error.textContent=err.message;}else toast(err.message,"err");}
      finally{auth.password="";footer.querySelectorAll("button").forEach(n=>n.disabled=false);method.disabled=false;password.disabled=false;}
    };
    password.focus();
  }
  delegate(root,"click","[data-root-action]",async(_event,node)=>{
    if(busy||disposed)return;
    if(isBlocked?.())return toast("正在检测或执行操作，请完成后再切换运行账号","warn");
    if(node.dataset.rootAction==="enable")return authorize();
    const ok=await confirmDialog({title:"撤销 root 管理授权",message:"恢复使用 SSH 登录用户管理，并删除本面板授予该用户的 sudo 规则。root 下的存档和游戏保留，运行中的房间继续运行；sudo 软件保留。",confirmText:"撤销授权"});
    if(!ok||disposed)return;
    try{await configure(false);}catch(err){toast(err.message,"err");}
  });
  render();
  return {refresh:render,isBusy:()=>busy,destroy(){disposed=true;dialog?.close();}};
}
