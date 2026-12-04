import { delegate, el, esc, openModal, setHTML, toast, confirmDialog } from "../lib/dom.js";
import { icon } from "../lib/icons.js";
import { buttonHtml, fieldHtml, inputHtml, noteHtml, pageHead, panel, readForm, selectHtml, textareaHtml } from "../lib/widgets.js";

const AUTH = [["password", "密码"], ["key", "私钥"]];

function formHtml(record = {}) {
  return `
    <div class="stack">
      <div class="field-row">
        ${fieldHtml("备注名称", inputHtml("label", record.label || "", { placeholder: "例如：腾讯云-主力服" }), "只是本地显示的名字")}
        ${fieldHtml("服务器 IP / 域名", inputHtml("host", record.host || "", { placeholder: "123.45.67.89" }))}
      </div>
      <div class="field-row c3">
        ${fieldHtml("SSH 端口", inputHtml("port", record.port || 22, { type: "number" }))}
        ${fieldHtml("登录用户", inputHtml("username", record.username || "root", { placeholder: "root / ubuntu / dst" }))}
        ${fieldHtml("认证方式", selectHtml("authType", AUTH, record.authType || "password"))}
      </div>
      <div data-auth="password">
        ${fieldHtml("登录密码", inputHtml("password", "", { type: "password", placeholder: record.hasPassword ? "已保存，留空则不修改" : "" }), "使用系统钥匙串加密保存。钥匙串不可用时，密码只在本次打开面板期间有效，不会上传")}
      </div>
      <div data-auth="key" hidden>
        ${fieldHtml("私钥内容", textareaHtml("privateKey", "", { rows: 5, placeholder: record.hasPrivateKey ? "已保存私钥，留空则不修改" : "-----BEGIN OPENSSH PRIVATE KEY-----" }), "粘贴 id_rsa / id_ed25519 的完整内容")}
        ${fieldHtml("私钥口令", inputHtml("passphrase", "", { type: "password", placeholder: record.id ? "留空则保留已保存的口令" : "没有可留空" }))}
      </div>
      ${fieldHtml("备注", inputHtml("note", record.note || "", { placeholder: "可选" }))}
    </div>`;
}

function openEditor(ctx, record, { onSaved, onConnect, onClose }) {
  let current = record || {};
  let pending = false;
  let closed = false;
  const editing = Boolean(current.id);
  const body = el("div", "", `${formHtml(current)}<div class="connection-editor-error mt12" data-editor-error role="alert" hidden></div><div class="hint mt12" data-editor-status role="status" hidden></div>`);
  const footer = el("div", "");
  footer.innerHTML = `${buttonHtml({ label: "取消", kind: "ghost", action: "cancel" })}
    ${buttonHtml({ label: editing ? "保存修改" : "仅保存", iconName: "save", kind: editing ? "primary" : "", action: "save" })}
    ${editing ? "" : buttonHtml({ label: "添加并连接", iconName: "link", kind: "primary", action: "save-connect" })}`;
  const modal = openModal({ title: editing ? "编辑服务器" : "添加服务器", body, footer, size: "md", onClose: () => { closed = true; onClose?.(); } });
  const errorBox = body.querySelector("[data-editor-error]");
  const status = body.querySelector("[data-editor-status]");
  const showError = (message, field) => {
    errorBox.textContent = message;
    errorBox.hidden = false;
    if (field) body.querySelector(`[data-field="${field}"]`)?.focus();
  };

  const syncAuth = () => {
    const value = body.querySelector('[data-field="authType"]').value;
    body.querySelector('[data-auth="password"]').hidden = value !== "password";
    body.querySelector('[data-auth="key"]').hidden = value !== "key";
  };
  body.querySelector('[data-field="authType"]').addEventListener("change", syncAuth);
  syncAuth();

  footer.querySelector('[data-action="cancel"]').addEventListener("click", () => modal.close());
  async function save(event) {
    if (pending || closed) return;
    const values = readForm(body);
    values.host = values.host.trim();
    values.username = values.username.trim();
    if (!values.host) return showError("请填写服务器 IP 或域名", "host");
    if (!values.username) return showError("请填写登录用户", "username");
    if (!Number.isInteger(values.port) || values.port < 1 || values.port > 65535) return showError("SSH 端口应为 1–65535 的整数", "port");
    if (values.authType === "key" && !values.privateKey.trim() && !current.hasPrivateKey) return showError("请粘贴完整的 SSH 私钥内容", "privateKey");
    const button = event.currentTarget;
    const connect = button.dataset.action === "save-connect";
    pending = true;
    errorBox.hidden = true;
    status.hidden = false;
    status.textContent = "正在保存服务器档案…";
    footer.querySelectorAll("button").forEach(node => { node.disabled = true; });
    body.querySelectorAll("input, select, textarea").forEach(node => { node.disabled = true; });
    button.classList.add("busy");
    let saved;
    let stage = "save";
    try {
      const payload = { ...values, ...(current.id ? { id: current.id } : {}) };
      for (const key of ["password", "passphrase", "privateKey"]) if (!payload[key]) delete payload[key];
      saved = await ctx.invoke("connections.save", payload);
      current = saved;
      if (saved.temporaryCredentials) toast("系统钥匙串不可用，凭据仅在本次打开面板期间有效", "warn", 6500);
      stage = "refresh";
      await onSaved?.(saved);
      if (closed) return;
      if (connect) {
        status.textContent = "档案已保存，正在连接服务器…";
        stage = "connect";
        await onConnect(saved);
        if (closed) return;
      } else toast("服务器档案已保存", "ok");
      modal.close();
    } catch (error) {
      if (!closed) showError(saved ? `服务器档案已保存，${stage === "connect" ? "连接" : "刷新列表"}失败：${error.message}。可重试，或关闭后从列表连接。` : error.message);
    } finally {
      pending = false;
      status.hidden = true;
      footer.querySelectorAll("button").forEach(node => { node.disabled = false; });
      body.querySelectorAll("input, select, textarea").forEach(node => { node.disabled = false; });
      button.classList.remove("busy");
    }
  }
  footer.querySelectorAll('[data-action="save"],[data-action="save-connect"]').forEach(button => button.addEventListener("click", save));
  body.addEventListener("keydown", event => {
    if (event.key === "Enter" && !event.isComposing && event.target.tagName === "INPUT") {
      event.preventDefault();
      footer.querySelector(editing ? '[data-action="save"]' : '[data-action="save-connect"]').click();
    }
  });
  body.querySelector('[data-field="host"]').focus();
  return modal;
}

export default {
  id: "connections",
  label: "服务器连接",
  icon: "link",
  group: "连接",
  needsSession: false,
  async mount(root, ctx) {
    let disposed = false;
    let renderVersion = 0;
    let editor = null;
    let bootstrapDialog = null;
    let connecting = false;
    const requestBootstrapAuth = (rootRuntime = false) => new Promise(resolve => {
      const body=el("div","stack",`${noteHtml(rootRuntime ? "此档案使用 root 管理，但服务器上的授权入口尚未就绪。将安装 sudo 并授予当前 SSH 用户通过本面板管理 root 游戏的权限；不开放 root SSH 登录，密码仅本次使用。" : "服务器缺少 Python，当前账号没有自动安装权限。可使用本次 sudo／root 密码补齐 Python 后继续连接；密码不保存，不修改 SSH 或 sudo 策略。")}
        ${fieldHtml("安装权限",selectHtml("bootstrap-method",[["su","root 密码（su）"],["sudo","当前用户密码（sudo）"]],"su"))}
        <input class="input" type="password" data-bootstrap-password autocomplete="off" placeholder="本次安装所需的管理员密码">
        <div class="connection-editor-error" data-bootstrap-error role="alert" hidden></div>`);
      const footer=el("div","",'<button class="btn ghost" data-bootstrap-cancel>取消</button><button class="btn primary" data-bootstrap-install>安装 Python 并继续连接</button>');
      if(rootRuntime)footer.querySelector('[data-bootstrap-install]').textContent="安装 sudo 并恢复 root 连接";
      bootstrapDialog=openModal({title:rootRuntime?"恢复 root 管理授权":"首次连接：补齐 Python",body,footer,onClose:value=>{body.querySelector('[data-bootstrap-password]').value="";bootstrapDialog=null;resolve(value || null);}});
      footer.querySelector('[data-bootstrap-cancel]').onclick=()=>bootstrapDialog?.close();
      footer.querySelector('[data-bootstrap-install]').onclick=()=>{
        const password=body.querySelector('[data-bootstrap-password]').value;
        if(!password){const box=body.querySelector('[data-bootstrap-error]');box.hidden=false;box.textContent="请输入本次安装密码";return;}
        bootstrapDialog.close({method:body.querySelector('[data-field="bootstrap-method"]').value,password});
      };
      body.querySelector('[data-bootstrap-password]').focus();
    });
    const connect = async record => {
      if (disposed) return;
      if (connecting) throw new Error("正在连接服务器，请稍候");
      connecting = true;
      ctx.setState({ session: { state: "connecting", id: record.id, label: record.label } });
      try {
        await ctx.invoke("connections.setActive", { id: record.id });
        let status;
        try {
          status = await ctx.invoke("session.connect", { id: record.id });
        } catch(error) {
          if(!["bootstrap_privilege","root_runtime_privilege"].includes(error.code) || disposed) throw error;
          const rootRuntime=error.code==="root_runtime_privilege";
          const auth=await requestBootstrapAuth(rootRuntime);
          if(!auth || disposed) throw Error(rootRuntime?"已取消 root 管理授权，服务器档案已保留":"已取消首次 Python 安装，服务器档案已保留");
          try { status=await ctx.invoke("session.connect",{id:record.id,[rootRuntime?"rootAuth":"bootstrapAuth"]:auth}); }
          finally { auth.password=""; }
        }
        if (disposed) return;
        if (status?.state && (ctx.state.session?.state !== status.state || ctx.state.session?.id !== status.id)) ctx.setState({ session: status });
        toast(`已连接到 ${record.label}`, "ok");
      } catch (error) {
        if (!disposed) ctx.setState({ session: { state: "error", error: error.message } });
        throw error;
      } finally { connecting = false; }
    };
    const render = async () => {
      if (disposed) return;
      const version = ++renderVersion;
      const stored = await ctx.invoke("connections.list");
      if (disposed || version !== renderVersion) return;
      ctx.setState({ connections: stored.connections || [], activeConnectionId: stored.activeId });
      const rows = (stored.connections || []).map((item) => `
        <tr data-id="${esc(item.id)}">
          <td>
            <div class="row"><span class="status-dot ${ctx.state.session?.id === item.id && ctx.state.session?.state === "ready" ? "ok" : ""}"></span>
              <div><div>${esc(item.label)}</div><div class="hint">${esc(item.note || "")}</div></div>
            </div>
          </td>
          <td class="mono-sm">${esc(item.username)}@${esc(item.host)}:${esc(item.port)}</td>
          <td><span class="badge ${item.authType === "key" ? "info" : ""}">${item.authType === "key" ? "私钥" : "密码"}</span></td>
          <td class="num mono-sm">${esc(item.id)}</td>
          <td><div class="actions">
            <button class="btn sm primary" data-action="connect">${icon("link")}连接</button>
            <button class="btn sm" data-action="edit">${icon("sliders")}编辑</button>
            <button class="btn sm danger" data-action="delete">${icon("trash")}</button>
          </div></td>
        </tr>`).join("");

      setHTML(root, `
        ${pageHead({
          title: "服务器连接",
          desc: "添加 Linux 服务器档案，通过 SSH 连接后即可管理饥荒开服。凭据只保存在本机。",
          actions: buttonHtml({ label: "添加服务器", iconName: "plus", kind: "primary", action: "add" }),
        })}
        ${panel({
          title: "已保存的服务器",
          sub: `${(stored.connections || []).length} 个档案`,
          tight: true,
          body: rows ? `<div class="table-wrap"><table class="table">
            <thead><tr><th>名称</th><th>地址</th><th>认证</th><th class="num">档案 ID</th><th style="text-align:right">操作</th></tr></thead>
            <tbody>${rows}</tbody></table></div>`
            : `<div class="empty">${icon("server")}<div class="empty-title">还没有服务器档案</div><div class="empty-hint">点击右上角「添加服务器」开始</div></div>`,
        })}
        ${panel({
          title: "连接前准备",
          body: `<div class="stack">
            ${noteHtml("服务器需要能访问 Steam（国内机器建议使用可直连的线路，或提前用其他机器下载好服务端）。首次连接会自动上传一个约 90KB 的管理脚本到 <code>~/.dst-panel/</code>。")}
            ${noteHtml("面板兼容 <code>z.sh</code> 脚本开出来的存档：目录同样是 <code>~/.klei/DST_存档位/Cluster_1</code>，进程会话名同样是「地面 x / 洞穴 x」，可以直接接管。", "", "info")}
            ${noteHtml("普通用户也可连接。在「环境部署」中可用一次性 root 密码安装依赖，或安装 sudo 并启用 root 部署；启用后游戏和存档归 root 管理，无需开放 root SSH 登录。", "", "info")}
          </div>`,
        })}`);

      delegate(root, "click", "[data-action]", async (event, node) => {
        const action = node.dataset.action;
        const row = node.closest("tr[data-id]");
        const record = row ? (stored.connections || []).find((item) => item.id === row.dataset.id) : null;
        if (action === "add" || action === "edit") {
          if (editor) return;
          editor = openEditor(ctx, action === "add" ? null : record, {onSaved:render, onConnect:connect, onClose:() => { editor = null; }});
          return;
        }
        if (action === "delete") {
          const ok = await confirmDialog({ title: "删除档案", message: `确定删除「${record.label}」吗？只删除本机保存的凭据。`, confirmText: "删除", danger: true });
          if (!ok || disposed) return;
          await ctx.invoke("connections.delete", { id: record.id });
          toast("已删除", "ok");
          return render();
        }
        if (action === "connect") {
          if (connecting) return;
          node.classList.add("busy");
          node.disabled = true;
          try {
            await connect(record);
          } catch (error) {
            toast(error.message, "err", 6000);
          } finally {
            node.classList.remove("busy");
            node.disabled = false;
            render();
          }
        }
      });
    };

    await render();
    return { refresh: render, destroy() { disposed = true; ++renderVersion; editor?.close(); bootstrapDialog?.close(); } };
  },
};
