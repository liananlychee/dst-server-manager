import { delegate, esc, setHTML, toast } from "./dom.js";
import { icon } from "./icons.js";
import { humanSize } from "./format.js";
import { fieldHtml, noteHtml, panel, selectHtml, statHtml } from "./widgets.js";

const STEPS = [["preflight", "部署前体检"], ["packages", "补齐系统依赖"], ["steamcmd", "安装并初始化 SteamCMD"], ["game", "下载游戏服务端"], ["verify", "验证开服环境"]];
const METHODS = [["auto", "自动（root / 免密 sudo）"], ["sudo", "当前用户密码（sudo）"], ["su", "root 密码（su 临时安装）"]];

export function mountEnvironmentDeployment(root, ctx, { onChecked, onDeployed, getBeta, onBusyChanged } = {}) {
  let check = null;
  let job = null;
  let jobId = "";
  let inspecting = false;
  let deploying = false;
  let disposed = false;
  let error = "";
  let method = "auto";
  let password = "";
  const busy = () => inspecting || deploying || job?.status === "running";

  function renderProgress() {
    const box = root.querySelector("[data-deploy-progress]");
    if (!box || disposed) return;
    const steps = job?.steps?.length ? job.steps : STEPS.map(([id, label]) => ({id, label, status:"pending"}));
    box.innerHTML = steps.map((step, index) => `<div class="deploy-step" data-deploy-step="${esc(step.id)}">
      <span class="deploy-step-mark ${esc(step.status)}">${step.status === "running" ? '<span class="spinner"></span>' : step.status === "done" ? icon("check", "sm") : step.status === "failed" ? icon("alert", "sm") : index + 1}</span>
      <span class="grow"><strong>${esc(step.label)}</strong><span class="hint">${esc(step.message || "等待执行")}</span></span>
      <span class="badge ${step.status === "done" ? "ok" : step.status === "failed" ? "err" : ""}">${({pending:"待执行",running:"进行中",done:"完成",skipped:"已具备",failed:"失败"})[step.status] || "待执行"}</span>
    </div>`).join("");
    const result = root.querySelector("[data-deploy-result]");
    if (result) {
      result.hidden = !job || job.status === "running" || job.status === "idle";
      result.className = `section-note mt12 ${job?.status === "failed" || job?.status === "interrupted" ? "warn" : ""}`;
      result.textContent = job?.message || "";
    }
  }

  function render() {
    if (disposed) return;
    const info = check?.system || {};
    const plan = check?.deployment || {canDeploy:true,needsPackages:false,needsPrivilege:false,methods:["auto"]};
    const methods = METHODS.filter(([key]) => (plan.methods || ["auto"]).includes(key));
    const rows = (check?.checks || []).map(item => `<div class="check-row">
      <span class="badge ${item.ok ? "ok" : item.required === false ? "warn" : item.fixable ? "warn" : "err"}">${icon(item.ok ? "check" : "alert", "sm")}${item.ok ? "正常" : item.required === false ? "提示" : item.fixable ? "待部署" : "需处理"}</span>
      <span class="label">${esc(item.label)}</span><span class="detail">${esc(item.detail || "")}</span></div>`).join("");
    setHTML(root, `<div class="grid c3 mb12">
      ${statHtml({label:"服务器架构",value:info.arch || "—",note:info.cpuCores ? `${info.cpuCores} 核 · ${info.os || ""}` : "检测系统与处理器",iconName:"cpu"})}
      ${statHtml({label:"可用内存",value:info.mem ? humanSize(info.mem.free) : "—",note:info.mem ? `总计 ${humanSize(info.mem.total)}` : "检测内存容量",iconName:"server"})}
      ${statHtml({label:"可用磁盘",value:info.disk ? humanSize(info.disk.free) : "—",note:info.home ? `安装用户目录 ${info.home}` : "检测安装位置与磁盘",iconName:"disk"})}
    </div>
    ${panel({title:"一键部署到可开服状态",sub:"只补齐缺失项目，完成后重新验证；可保留已完成的阶段并重试",body:`<div class="stack">
      ${noteHtml("自动补齐系统依赖和 32 位运行库、安装并初始化 SteamCMD、下载并校验游戏服务端。文件放在上方所选游戏运行用户的目录，不自动创建房间或启动游戏。", "", "info")}
      ${plan.needsPackages ? `<div class="field-row">${fieldHtml("本次系统依赖安装权限",selectHtml("deploy-method",methods,method,{disabled:busy()}))}
        ${method !== "auto" ? fieldHtml(method === "su" ? "root 密码" : "当前登录用户的 sudo 密码",`<input type="password" class="input" data-deploy-password autocomplete="off" ${busy() ? "disabled" : ""} placeholder="仅用于本次安装，不保存">`,"通过 SSH 加密传输；不会开启 root 密码登录或修改 sudo 配置") : '<div class="hint">已有 root 或免密 sudo 权限时直接安装；普通用户可选择一次性密码安装。</div>'}</div>` : '<div class="hint">当前系统依赖已齐全，下载或验证游戏不需要管理员密码。</div>'}
      ${(plan.blockers || []).map(message=>noteHtml(esc(message),"danger","alert")).join("")}
      <div class="row wrap"><button class="btn primary" data-deploy-action="deploy" ${busy() || !check || error || !plan.canDeploy ? "disabled" : ""}>${icon("download")}${deploying || job?.status === "running" ? "正在部署…" : job?.status === "failed" || job?.status === "interrupted" ? "继续补齐环境" : "一键部署到可开服状态"}</button>
        ${check?.ready ? '<button class="btn" data-deploy-action="rooms">新建／管理房间</button>' : ""}<span class="hint">详细下载进度显示在操作日志中</span></div>
      <div class="deploy-inline-error" data-deploy-error role="alert" hidden></div>
      <div class="deployment-progress" data-deploy-progress></div><div data-deploy-result hidden></div>
    </div>`})}
    ${panel({title:"服务器状态检测",sub:check?.ready ? "基础环境已就绪，可新建房间并填写 Klei 令牌" : inspecting ? "正在检测系统、运行库与外网连接…" : "逐项检测，缺少运行库或程序不完整时不会显示就绪",actions:`<button class="btn sm" data-deploy-action="check" ${inspecting || deploying ? "disabled" : ""}>${icon("refresh")}检测服务器状态</button><span class="badge ${check?.ready ? "ok" : "warn"}">${check?.ready ? "环境就绪" : inspecting ? "检测中" : "待处理"}</span>`,tight:true,
      body:`${error ? `<div class="panel-body">${noteHtml(esc(error),"danger","alert")}</div>` : ""}<div class="check-list">${rows || '<div class="loading"><span class="spinner"></span>正在获取服务器配置…</div>'}</div>`})}`);
    const input = root.querySelector("[data-deploy-password]");
    if (input) input.value = password;
    renderProgress();
    onBusyChanged?.(busy());
  }

  function accept(data) {
    check = data;
    onChecked?.(data);
    const methods = data.deployment?.methods || ["auto"];
    if (data.deployment?.needsPrivilege && method === "auto") method = methods.includes("su") ? "su" : methods.includes("sudo") ? "sudo" : "auto";
    if (!methods.includes(method)) method = "auto";
    if (!data.deployment?.needsPackages) { method = "auto"; password = ""; }
    if (!deploying && data.lastDeployment?.status && data.lastDeployment.status !== "idle") {
      job = data.lastDeployment;
      jobId = job.jobId || "";
    }
  }

  async function refresh() {
    if (inspecting || deploying || disposed) return;
    inspecting = true;error = "";render();
    try {
      const result = await ctx.call("env.check", {network:true});
      if (!disposed) accept(result);
    } catch (err) { if (!disposed) error = err.message; }
    finally { inspecting = false;render(); }
  }

  function getAuth(required = true) {
    if (!required) return {method:"auto",password:""};
    if (check?.deployment?.needsPrivilege && method === "auto") throw Error("当前没有自动安装权限，请选择 sudo 密码或 root 密码方式");
    if (method !== "auto" && !password) throw Error("请填写本次安装所需的管理员密码");
    return {method,password};
  }

  function clearAuth() {
    password = "";
    const input = root.querySelector("[data-deploy-password]");
    if (input) input.value = "";
  }

  delegate(root,"input","[data-deploy-password]",(_event,node)=>{password=node.value;});
  delegate(root,"change",'[data-field="deploy-method"]',(_event,node)=>{method=node.value;password="";render();});
  delegate(root,"click","[data-deploy-action]",async(_event,node)=>{
    if (node.dataset.deployAction === "check") return refresh();
    if (node.dataset.deployAction === "rooms") return ctx.navigate("clusters");
    if (node.dataset.deployAction !== "deploy" || busy() || !check || !check.deployment?.canDeploy || disposed) return;
    let auth;
    try { auth = getAuth(check.deployment.needsPackages); }
    catch (err) { const box=root.querySelector("[data-deploy-error]");box.hidden=false;box.textContent=err.message;return; }
    deploying = true;clearAuth();error = "";
    jobId = crypto.randomUUID();job={jobId,status:"running",steps:[]};render();
    try {
      const result = await ctx.runOp("一键部署服务器环境",()=>ctx.call("env.deploy",{jobId,auth,beta:getBeta?.() || ""}));
      if (disposed) return;
      job = result.deployment;
      accept(result.check);
      toast(result.ok ? "开服环境已就绪" : `部署未完成：${job?.message || "请查看阶段结果"}`,result.ok ? "ok" : "warn",6000);
      await onDeployed?.(result);
    } catch (err) {
      if (!disposed) { error=err.message;job={...job,status:"failed",message:err.message}; }
    } finally { auth.password="";deploying=false;clearAuth();render(); }
  });
  const unsubscribe = ctx.onEvent?.(event=>{
    const payload=event.type === "agent.event" ? event.payload : event;
    if (disposed || payload?.event !== "deploy.progress" || payload.jobId !== jobId) return;
    job=payload.deployment;
    renderProgress();
    if (!deploying && job.status !== "running") refresh();
  });
  render();
  return {refresh,getCheck:()=>check,getAuth,clearAuth,isBusy:busy,destroy(){disposed=true;clearAuth();unsubscribe?.();}};
}
