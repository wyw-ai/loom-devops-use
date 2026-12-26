# 启用公网节点与回源

## 本机闭环

在新的专用目录中执行。管理器、示例、节点和 FRP 都只监听回环地址。已启用的站点重启会复用第一次选定的管理端口和示例端口，遇到占用时停止并提示核对。

```powershell
$env:LOOM_DEVOPS_HOME = 'E:\loom-local-edge'
python start.py demo --edge-local --port 0
```

1. 打开返回的 `url`。用 `login_file` 指向的本机文件登录。接入 OIC 时使用独立的 `oi.grant_file`。
2. 在「公网节点」添加节点，地址填 `127.0.0.1`，关联环境 `local`，使用默认控制端口 17000。在本机的独立私有目录里执行管理台提供的安装命令。
3. 节点和线路就绪后，进入应用 hello 的环境 local，在「域名与路由」选择裸 IP、上一步节点、HTTP、端口 18080 和端点 web。访问 [应用健康检查](http://127.0.0.1:18080/health) 确认应用和版本。发布 v2 或回滚后再次核对。
4. 需要演练域名时，在根域名管理添加自己可控的测试域名，关联节点并选择泛解析，再在应用里用完整主机名建路由。裸 IP 监听会独占所在节点的端口，可另用 18443。外部 DNS 模式需要在权威 DNS 完成解析，单次携带 Host 的 HTTP 请求只能验证路由。
5. `python start.py down` 停止管理器及其回源客户端。节点在安装目录下独立运行，状态目录为 `.loom-edge-<节点名>-<代次数字>`，例如 `.loom-edge-east-1`。要停止该进程，在此目录创建名为 `stop` 的空文件，等待进程消费后退出。不要删除身份文件。若身份丢失，由操作者重置配对并用新命令安装，旧身份失效。同步更新开机启动配置和证书目录到新代次。

第一次建立线路时两端分别为当前平台下载校验过的 FRP 0.72.1。离线使用须在启动管理器前以及执行安装命令前分别设置 `LOOM_EDGE_FRP_DIR`，指向本地可信程序目录。管理器使用 frpc，公网节点使用 frps。管理器启动参数 `--offline` 还需按[首次启动说明](running.md#local-start)准备依赖。演练端口被占用时，可在首次启动前更改 `LOOM_DEVOPS_EDGE_PORTS`，用逗号分隔可选业务端口。

## 正式站点

先准备一个稳定、能从待接入节点访问的 HTTPS 管理入口，反向代理到现有管理端口。管理回调不应依赖正在创建的业务线路。公网侧仅需放通 `GET /edge/runtime.py`、`POST /edge/enroll` 和 `POST /edge/sync` 到管理器，保留 Authorization 头，不记录请求体和凭据。管理页面和管理 API 仍由独立的访问策略保护。

在全新站点固定以下配置。长期保留相同的 Compose 项目、环境变量和数据卷。普通启动器同样识别这些环境变量，省略 `--edge-local` 即可。

```sh
export LOOM_DEVOPS_MANAGER_URL=https://control.example.com
export LOOM_DEVOPS_EDGE_PORTS=80,443,8080
export LOOM_DEVOPS_RESERVED_PORTS=2222,22022
docker compose -p loom-site up -d --build --wait
```

双管理器使用独立的空项目执行 `docker compose -f compose.cluster.yaml -p loom-cluster up -d --build --wait`。启用接入时，镜像构建阶段为只读管理器安装经内容摘要和版本验证的 frpc，两个管理器可出站。数据库、执行器与 Redis 仍仅连内部网络。离线构建须同时准备适用于目标 Linux 架构的 `host/wheels/frpc` 和 `host/wheels/frpc.LICENSE`，并传入独立核对的文件摘要 `DEVOPS_FRPC_SHA256`。已部署的固定宿主也需要更新，单独替换 manager.zip 无法增加宿主转发路径或安装 frpc。

- 公网节点运行 Python 3.10+。安装命令由操作者获取，10 分钟内有效且只能兑换一次。它会启动后台进程。开机自启由宿主服务管理器负责，可用 `python edge_runtime.py --manager https://control.example.com --edge east --state <原状态目录>` 复用配对。
- 业务监听端口必须位于允许列表。80/443 需要节点运行账号有对应的低端口绑定权限。HTTPS 在该节点私有状态目录下准备 `certs/<证书名>.crt` 和 `certs/<证书名>.key`，并在站点的 `edge_control.certificates` 里配置证书名称对应的允许主机名。私钥留在节点本机。
- 默认保留 22、65533、5432、6379、8850。请把其他既有入口加入保留列表。从管理器到节点还需允许实际分配的 FRP 控制端口，首条默认 7000，后续从 24300 起的分配区间按可用端口分配。仅放通必要来源。回源端口只监听回环。
- 首次只给 `local` 环境授权。Compose 初始仅批准管理器自身发布，业务应用仍须有站点批准的来源、运行位置、后端和端点。其他环境需管理员扩展 `edge_control.environments` 和对应授权。采用[原生站点接管](self-host.md)时保持既有站点策略。
- 正式站点默认回调 URL 不从请求头推断。未设置 URL 的普通站点不启用接入。已有站点不根据环境变量新增授权，迁移前备份站点文件并由管理员显式配置。站点的 `edge_control` 需要 `manager_url`、`ports`、`reserved_ports`、`allow_endpoints`、`environments`，可指定绝对路径 `frp_dir`。正式站点关闭 `allow_loopback` 和 `loopback_only`。原有安装若未预置 frpc，应先更新固定宿主和镜像。
- 新站点操作者和 Agent 的网络权限都包含 `manage_network` 和 `set_ingress` 的操作与审批。还需通过原有应用、环境、部署及 `edges`、`zones`、`domains`、`endpoints` 范围检查。可按组织收窄范围。仅操作者另有 `edge_installer` 的操作及审批权。Agent 无法自行签发，即使能登记节点。
