# DST 云服务器管理面板

通过 SSH 管理 Linux 上的《饥荒联机版》专用服务器。支持 Windows、macOS 和 Linux 桌面，应用内名称为 **Linux_DST服务管理**。

**模组一键管理，世界自由配置。** 从空白服务器部署，到开服、查看玩家、备份和维护，都可以在图形界面完成。

## 下载

当前 Windows / macOS / Linux 桌面客户端版本：**v0.1.5**，包含服务端管理脚本 **0.1.22**。修复关服时误判进程归属、无法识别带创建时间的 screen 会话的问题。[查看更新记录](CHANGELOG.md)

| 系统 | 安装包 | 安装方式 |
| --- | --- | --- |
| macOS · Apple Silicon / Intel 通用版 | [下载 DMG](https://github.com/liananlychee/dst-server-manager/releases/download/v0.1.5/DST-Server-Manager-macOS-universal-20261129.dmg) | 挂载后，将应用拖入 Applications |
| Windows · x64 | [下载安装程序 EXE](https://github.com/liananlychee/dst-server-manager/releases/download/v0.1.5/DST-Server-Manager-Windows-x64-20261129.exe) | 运行安装程序，可选择安装位置 |
| Linux · x86_64 便携版 | [下载 AppImage](https://github.com/liananlychee/dst-server-manager/releases/download/v0.1.5/DST-Server-Manager-Linux-x86_64-v0.1.5.AppImage) | 添加执行权限后运行 |
| Ubuntu / Debian · amd64 | [下载 DEB 安装包](https://github.com/liananlychee/dst-server-manager/releases/download/v0.1.5/DST-Server-Manager-Linux-amd64-v0.1.5.deb) | 使用软件安装器安装 |

[所有版本与文件校验值](https://github.com/liananlychee/dst-server-manager/releases)

macOS 应用使用本地 ad-hoc 签名，未做 Apple Developer ID 签名和公证；Windows 安装程序未做代码签名。macOS 两种架构均做启动验证，其中 Intel 架构通过 Rosetta 验证；通过 Mac 原生界面实际连接 Debian 虚拟机，验证地面和洞穴先保存再正常关闭。Windows v0.1.5 已做安装包完整性与内容校验，尚未重新做 Windows 实机验证；此前 v0.1.3 已由用户完成实机安装和连接验证。

macOS 连接局域网服务器或虚拟机时，按系统提示允许「本地网络」访问。若终端 SSH 正常、面板却提示主机不可达，请检查「系统设置 → 隐私与安全性 → 本地网络」中本应用的授权，再重新连接。更新后系统也可能要求授权应用读取钥匙串中的已保存凭据；在系统弹窗中完成授权，若要求密码则输入 Mac 登录密码，无需修改虚拟机密码。v0.1.4 修复了程序标识与其他 Electron 应用共用 UUID 的问题，补充权限用途说明，连接失败原因会保留在日志中。

Linux v0.1.5 两种包已完成归档完整性、x86_64 架构、应用源码和资源一致性校验，53 个运行文件与 v0.1.5 标签一致，包含世界配置解析及保存关服修复。尚未完成 Linux 桌面启动验证。需要图形桌面；无桌面的游戏服务器继续由桌面客户端通过 SSH 管理。

AppImage 运行方法：

```sh
chmod +x DST-Server-Manager-Linux-x86_64-v0.1.5.AppImage
./DST-Server-Manager-Linux-x86_64-v0.1.5.AppImage
```

如果系统提示缺少 FUSE，可使用 DEB，或执行 `./DST-Server-Manager-Linux-x86_64-v0.1.5.AppImage --appimage-extract-and-run`。

## 主要功能

- **模组管理**：创意工坊名称搜索和添加、下载、逐个启停、图形化配置、原始 Lua 编辑、地面与洞穴配置同步、保存并重启。
- **世界设置**：从游戏服务端读取完整选项，统一下拉配置、搜索、保存和套用本机配置库；兼容导入世界的完整关卡定义。
- **本地存档传输**：上传 ZIP / TAR.GZ 后自动新增存档位，保留房间设置、世界、模组及角色进度；下载已有备份或打包到本机。
- **服务器与房间**：SSH 密码／私钥连接、空白服务器环境检测和部署、多存档位、地面与洞穴启停、实时日志和公告。
- **玩家与资源**：在线人数、角色及世界、历史玩家与名单管理、踢出与封禁、CPU 各核占用、内存和磁盘状态。
- **维护与外观**：保存与备份、恢复和回档、磁盘清理、资源优化、定时任务、安全更新；五套主题、明暗模式和自定义配色。

## 第一次开服

游戏服务器需要 x86_64 架构及 SteamCMD 所需的 32 位运行库，可使用 Ubuntu 24.04 LTS、Debian 12/13 或提供兼容库的 EL9 系统。EL10 系列默认软件源已移除 i686 库，面板会在部署前提示这一限制；切换为 64 位游戏服务端仍不能免除 SteamCMD 的 32 位依赖。EL 系列系统的软件源若缺少 screen，还需启用对应版本的 Fedora EPEL 软件源。

1. 添加 Linux 服务器的 SSH 地址、端口和登录方式。
2. 在「环境部署」检测服务器，一键补齐依赖、SteamCMD 和游戏服务端。
3. 新建房间，或直接上传原来的完整存档包。
4. 在「房间设置」填写自己的 Klei 集群令牌，检查世界和模组配置，然后启动房间。

本地客户端存档通常不带 `cluster_token.txt`。导入成功后如果提示缺少令牌，填写并保存即可，不需要重新上传。上传的新房间默认关闭；已有房间不覆盖，冲突端口自动避让。

服务端管理脚本使用 Python 3.6+ 标准库，通过 SSH 按内容哈希同步。普通账号可使用临时 sudo／su 权限部署；也支持通过面板固定入口管理 root 下的游戏。无需开放 root SSH 密码登录。

[完整使用说明](docs/usage.md)

## 本地开发

使用 Node.js 24 和 pnpm。

```sh
corepack enable
pnpm install --frozen-lockfile
pnpm start
```

```sh
pnpm test
# 服务端测试需要 macOS / Linux；全部使用临时目录和测试数据
pnpm run test:agent
```

## 自行打包

```sh
# Windows x64 安装程序
pnpm run build:win -- --installer-only

# macOS 通用版拖拽安装 DMG，需要在 Mac 上构建
pnpm run build:mac

# Linux x64 AppImage 与 DEB
pnpm run build:linux
```

产物默认写入 `dist/`，可用 `OUTPUT_DIR` 指定输出目录。构建过程使用独立临时目录并自动清理。也可直接使用 `pnpm run dist:win -- --win nsis --x64`、`pnpm run dist:mac`。

后续发行包统一以版本号结尾，不再使用日期后缀。例如 `DST-Server-Manager-Windows-x64-v0.1.6.exe`、`DST-Server-Manager-macOS-universal-v0.1.6.dmg`；Linux 包同样使用版本号后缀。已发布的 v0.1.5 下载链接保留原文件名。

## 项目结构

```text
agent/       Linux 端 Python 管理脚本与固定 root 入口
electron/    主进程、SSH、文件传输和本机存储
src/         界面、主题和应用图标
build/       各平台应用图标与 macOS 打包标识钩子
scripts/     发行包构建脚本
tests/       Python 与 Node 回归测试
docs/        使用说明
```

连接信息和世界配置库保存在用户电脑，不包含在源码或发行包中。连接凭据优先使用系统安全存储。删除、恢复、回档等操作请先查看界面提示；重要存档建议保留独立备份。

## 反馈与贡献

欢迎在 [Issues](https://github.com/liananlychee/dst-server-manager/issues) 描述问题、复现步骤和系统版本。提交日志前请去掉密码、令牌、私钥和其他个人信息。也欢迎提交改进和修复。

作者：**梨安**。代码采用 [MIT License](LICENSE)，第三方依赖及素材遵循各自许可。
