import { execCommand } from "./ssh.mjs";
import { execPrivileged } from "./privilege.mjs";

const pythonProbe = `for c in python3 python3.11 python3.10 python3.9 python3.8 python3.6 python; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; exit(0 if sys.version_info >= (3, 6) else 1)' 2>/dev/null; then
    printf '%s' "$c"
    exit 0
  fi
done
exit 1`;

const pythonInstall = `set -e
if [ "$(id -u)" = 0 ]; then
  installer=''
elif command -v sudo >/dev/null 2>&1 && sudo -n true; then
  installer='sudo -n'
else
  echo '安装 Python 需要 root 或免密 sudo 权限' >&2
  exit 1
fi
if command -v apt-get >/dev/null 2>&1; then
  $installer apt-get update
  $installer env DEBIAN_FRONTEND=noninteractive apt-get install -y python3
elif command -v dnf >/dev/null 2>&1; then
  $installer dnf install -y python3
elif command -v yum >/dev/null 2>&1; then
  $installer yum install -y python3
elif command -v zypper >/dev/null 2>&1; then
  $installer zypper --non-interactive install python3
elif command -v pacman >/dev/null 2>&1; then
  $installer pacman -S --noconfirm python
elif command -v apk >/dev/null 2>&1; then
  $installer apk add python3
else
  echo '无法识别包管理器，请先安装 Python 3.6 或更新版本' >&2
  exit 1
fi`;

export async function ensurePython(conn, { onLog, execute = execCommand, auth, executePrivileged = execPrivileged } = {}) {
  let result = await execute(conn, pythonProbe);
  if (result.code === 0 && result.stdout.trim()) return result.stdout.trim();
  onLog?.("服务器缺少 Python，正在安装连接面板所需的运行环境...");
  const installed = auth?.method && auth.method !== "auto"
    ? await executePrivileged(conn,pythonInstall,{auth,timeout:20*60*1000,onOutput:onLog})
    : await execute(conn, pythonInstall, { timeout: 20 * 60 * 1000, onOutput: onLog });
  if (installed.code !== 0) {
    const detail=installed.stderr?.trim() || installed.stdout?.trim() || "请检查安装权限与软件源网络";
    throw Object.assign(new Error(`Python 安装失败：${detail}`),{code:/需要 root|免密 sudo/.test(detail)?"bootstrap_privilege":"bootstrap_install"});
  }
  result = await execute(conn, pythonProbe);
  if (result.code !== 0 || !result.stdout.trim()) throw new Error("需要 Python 3.6 或更新版本，请检查服务器的软件源");
  return result.stdout.trim();
}
