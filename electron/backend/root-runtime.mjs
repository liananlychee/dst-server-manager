import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import crypto from "node:crypto";
import { execCommand, openChannel } from "./ssh.mjs";
import { execPrivileged } from "./privilege.mjs";

export const ROOT_LAUNCHER = "/usr/local/sbin/linux-dst-panel";
export const quote = value => "'" + String(value).replace(/'/g, "'\\''") + "'";
export const rootCommand = (operation, argument) => "sudo -n -H -- " + ROOT_LAUNCHER + " " + operation + (argument === undefined ? "" : " " + quote(argument));

function runtimeSource() {
  const here=path.dirname(fileURLToPath(import.meta.url));
  for(const file of [path.join(here,"../../agent/root_runtime.py"),path.join(process.resourcesPath||"","app.asar.unpacked/agent/root_runtime.py")]) {
    if(fs.existsSync(file))return fs.readFileSync(file,"utf8");
  }
  throw Error("安装包缺少 root 管理入口");
}

export function buildRootInstaller(username, source=runtimeSource()) {
  if(!/^[a-z_][a-z0-9_-]*\$?$/i.test(username||"") || username==="root")throw Error("当前 SSH 用户名不支持此授权方式");
  const installer=[
    "import os,sys,pwd,base64,subprocess,tempfile,shutil",
    "assert os.geteuid()==0",
    "user="+JSON.stringify(username),
    "assert pwd.getpwnam(user).pw_uid!=0",
    "source=base64.b64decode("+JSON.stringify(Buffer.from(source).toString("base64"))+")",
    "compile(source,'root_runtime.py','exec')",
    "def secure_dir(p):",
    " if os.path.islink(p):raise ValueError('root 管理目录不能是符号链接')",
    " os.makedirs(p,mode=0o755,exist_ok=True)",
    " s=os.stat(p)",
    " if s.st_uid!=0 or s.st_mode&0o022:raise ValueError('root 管理目录必须由 root 持有且不可被普通用户写入')",
    "for p in ['/usr','/usr/local','/usr/local/libexec','/usr/local/libexec/linux-dst-panel','/usr/local/sbin','/etc/sudoers.d']:secure_dir(p)",
    "def atomic(p,data,mode):",
    " if os.path.lexists(p) and (os.path.islink(p) or not os.path.isfile(p)):raise ValueError('root 管理文件路径异常')",
    " fd,tmp=tempfile.mkstemp(prefix='.dst-',dir=os.path.dirname(p))",
    " try:",
    "  with os.fdopen(fd,'wb') as h:h.write(data);h.flush();os.fsync(h.fileno())",
    "  os.chmod(tmp,mode);os.chown(tmp,0,0)",
    "  if os.path.exists(p):shutil.copy2(p,p+'.bak')",
    "  os.replace(tmp,p)",
    " finally:",
    "  if os.path.exists(tmp):os.unlink(tmp)",
    "atomic('/usr/local/libexec/linux-dst-panel/root_runtime.py',source,0o755)",
    "wrapper=('#!/bin/sh\\nexec '+sys.executable+' -I /usr/local/libexec/linux-dst-panel/root_runtime.py \"$@\"\\n').encode()",
    "atomic('/usr/local/sbin/linux-dst-panel',wrapper,0o755)",
    "policy='/etc/sudoers.d/linux-dst-panel-'+user",
    "rule=(user+' ALL=(root) NOPASSWD: /usr/local/sbin/linux-dst-panel\\n').encode()",
    "fd,tmp=tempfile.mkstemp(prefix='.dst-policy-',dir='/etc/sudoers.d')",
    "try:",
    " with os.fdopen(fd,'wb') as h:h.write(rule)",
    " os.chmod(tmp,0o440)",
    " subprocess.run(['visudo','-c','-f',tmp],check=True)",
    " previous=open(policy,'rb').read() if os.path.isfile(policy) and not os.path.islink(policy) else None",
    " atomic(policy,rule,0o440)",
    " try:subprocess.run(['visudo','-c'],check=True)",
    " except Exception:",
    "  if previous is None:os.unlink(policy)",
    "  else:atomic(policy,previous,0o440)",
    "  raise",
    "finally:",
    " if os.path.exists(tmp):os.unlink(tmp)",
    "print('sudo 与 root 管理入口已就绪')",
  ].join("\n");
  const encoded=Buffer.from(installer).toString("base64");
  const python="import base64;exec(compile(base64.b64decode("+JSON.stringify(encoded)+"),'install_root_runtime','exec'))";
  return "set -e\nPATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin; export PATH\n"+
    "if ! command -v sudo >/dev/null 2>&1; then\n"+
    " if command -v apt-get >/dev/null 2>&1; then apt-get -o DPkg::Lock::Timeout=120 update; DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=120 install -y sudo;\n"+
    " elif command -v dnf >/dev/null 2>&1; then dnf install -y sudo;\n"+
    " elif command -v yum >/dev/null 2>&1; then yum install -y sudo;\n"+
    " elif command -v zypper >/dev/null 2>&1; then zypper --non-interactive install sudo;\n"+
    " elif command -v pacman >/dev/null 2>&1; then pacman -S --noconfirm --needed sudo;\n"+
    " else echo '此系统不支持自动安装 sudo'; exit 1; fi\nfi\n"+
    "python3 -I -c "+quote(python);
}

export async function inspectRootRuntime(conn, {execute=execCommand}={}) {
  const result=await execute(conn,rootCommand("info"),{timeout:15000});
  if(result.code!==0)return null;
  try {const info=JSON.parse(result.stdout);return info.user==="root"&&info.protocol===1?info:null;}catch{return null;}
}

export async function installRootRuntime(conn, username, {auth,onLog,execute=execCommand,privileged=execPrivileged}={}) {
  const script=buildRootInstaller(username);
  const result=auth?.method&&auth.method!=="auto"
    ?await privileged(conn,script,{auth,onOutput:onLog,timeout:20*60*1000})
    :await execute(conn,"sudo -n -- /bin/sh -c "+quote(script),{onOutput:onLog,timeout:20*60*1000});
  if(result.code!==0)throw Error("安装 sudo／授权失败："+(result.stderr||result.stdout||"请检查管理员权限和软件源网络").trim().slice(-3000));
  const info=await inspectRootRuntime(conn,{execute});
  if(!info)throw Error("sudo 已安装，但 root 入口验证失败；请检查 sudoers 是否加载 /etc/sudoers.d");
  return info;
}

export async function deployRootAgent(conn, text, {onLog,open=openChannel}={}) {
  onLog?.("正在同步 root 管理脚本...");
  const stream=await open(conn,rootCommand("install"));
  const hash=crypto.createHash("sha256").update(text).digest("hex");
  const result=await new Promise((resolve,reject)=>{
    let stdout="",stderr="";const timer=setTimeout(()=>{stream.close();reject(Error("root 脚本同步超时"));},60000);
    stream.on("data",chunk=>stdout+=chunk);stream.stderr.on("data",chunk=>stderr+=chunk);
    stream.once("error",error=>{clearTimeout(timer);reject(error);});
    stream.once("close",code=>{clearTimeout(timer);if(code!==0)return reject(Error(stderr||"root 脚本同步失败"));try{resolve(JSON.parse(stdout));}catch{reject(Error("root 脚本同步结果无效"));}});
    stream.end(text,"utf8");
  });
  if(result.hash!==hash||result.user!=="root")throw Error("root 管理脚本校验失败");
  return {home:result.home,remoteFile:result.home+"/.dst-panel/dst_agent.py",python:"python3",hash,root:true};
}
