import { randomUUID } from "node:crypto";

const quote = value => `'${String(value).replace(/'/g, "'\\''")}'`;

/** Python 尚未安装时，通过 SSH 终端临时认证。密码不进入命令或文件。 */
export function execPrivileged(conn, script, { auth, timeout = 20 * 60 * 1000, onOutput } = {}) {
  if (!auth || !["sudo", "su"].includes(auth.method) || typeof auth.password !== "string" || !auth.password || /[\r\n\0]/.test(auth.password)) {
    return Promise.reject(new Error("请选择 sudo／root 密码方式并填写本次安装密码"));
  }
  const marker = `__DSTP_BOOT_${randomUUID().replaceAll("-", "")}__`;
  const program = `PATH=/usr/sbin:/usr/bin:/sbin:/bin; export PATH LC_ALL=C; [ "$(id -u)" = 0 ] || exit 126; printf '${marker}\\n';\n${script}`;
  const command = auth.method === "su"
    ? `LC_ALL=C su - root -c ${quote(program)}`
    : `LC_ALL=C sudo -k -S -p 'Password: ' -- /bin/sh -c ${quote(program)}`;
  const redact = value => String(value).split(auth.password).join("[已隐藏]");
  return new Promise((resolve, reject) => {
    conn.exec(command, { pty: true }, (error, stream) => {
      if (error) return reject(error);
      let authenticated = false, sent = false, settled = false, pending = "", output = "";
      const finish = (error, code) => {
        if (settled) return;
        settled = true;
        clearTimeout(totalTimer);clearTimeout(authTimer);
        if (error) { try { stream.close(); } catch {} reject(error); }
        else resolve({code,stdout:output,stderr:""});
      };
      const totalTimer = setTimeout(() => finish(new Error("Python 安装超时，可重新连接后继续")), timeout);
      const authTimer = setTimeout(() => finish(new Error("管理员认证超时，请检查密码与安装权限")), 15000);
      const emit = text => { const safe = redact(text);output += safe;onOutput?.(safe); };
      const read = chunk => {
        if (settled) return;
        pending += chunk.toString();
        if (!authenticated) {
          if (pending.includes(marker)) { pending = pending.split(marker).slice(1).join(marker).replace(/^\r?\n/, "");authenticated = true;clearTimeout(authTimer); }
          else if (/password\s*:|密码\s*[:：]/i.test(pending)) {
            if (sent) return finish(new Error("管理员认证失败，请检查密码与 sudo／su 权限"));
            sent = true;pending = "";stream.write(auth.password + "\n");
          }
        }
        if (authenticated) while (pending.includes("\n")) { const index=pending.indexOf("\n");emit(pending.slice(0,index+1));pending=pending.slice(index+1); }
      };
      stream.on("data",read);stream.stderr?.on("data",read);
      stream.once("error",error=>finish(new Error(redact(error.message))));
      stream.once("close",code=>{
        if (!authenticated) return finish(new Error("管理员认证失败，请检查密码与 sudo／su 权限"));
        if (pending) emit(pending);
        finish(null,code ?? 1);
      });
    });
  });
}
