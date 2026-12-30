# 网关管理与回源

## 原地关联独立网关

如果站点已为存量网关准备接入包，打开「网关管理 → 节点详情 → 接入已有网关」。节点登记可以一直保留。等公网主机准备好后，再取命令并在该机执行。单次命令有效期 10 分钟，重新获取会作废旧命令。浏览页面、获取命令、下载脚本都不会创建 OIC、替换监听或启动线路。已有流量继续走原线路。

站点运维在 `edge_adoption` 中按 `network.edges` 的键配置受信安装包。所有管理器副本需访问同一受限目录。每项包含 `package`（绝对路径，已审核的独立 Python zipapp）、`sha256`、`manager_url` 和可选的 `notify_claim: true`。仅由操作员在目标机执行命令，Agent 只看状态。安装包不得携带管理员凭据或长期令牌。管理器会在授权和审批范围内签发一次性凭据，下载后再在目标机比对摘要。此路径用于已有网关，不启动第二个原生转发进程。

启用通知后，注册请求验证并提交后才会在安装包旁生成同名 `.request` 文件。站点配对服务按文件事件启动，复核请求摘要、有效期、设备和网关范围。只给本次申请提供权限为 0600 的同名 `.invite`，包含 claim、pairing_id、poll_token 和 expires_at。消费后清理临时文件。安装进度与正式关联分开核验。只有经过 OIS 身份、真实回源、应用入口和回退检查，再通过 `gateway_attach` 提交具体范围，才可把该网关列为本站托管。缺少站点配对服务时，仍可按下文准备独立 OIC。

独立网关先按 [edge-use 的 OIC 指引](https://github.com/wyw-ai/loom-oi-apps/blob/main/apps/edge-use/OIC.md) 准备现场投影、发布实例并向 DevOps 专用消费者授权。管理器只需要 OIS 消费端访问，不需要在站点存储 OIS 管理权限。专用授权文件由运行管理器的用户持有，仅本账户可读，所有副本使用同一套映射。以下为 site.json 的片段示例。站点与实例标识必须来自真实配对记录。

```json
{
  "edge_oi": {
    "url": "https://ois.example.org",
    "instance_id": "ois-production",
    "grant_file": "/etc/loom/edge-consumer.grant",
    "gateways": {
      "east": {
        "host": "host-east",
        "instance_ref": "inst-public-east",
        "roles": ["public"],
        "environments": ["production"],
        "readers": ["observer"]
      },
      "origin": {
        "host": "host-origin",
        "instance_ref": "inst-env-origin",
        "roles": ["environment"],
        "environments": ["production"]
      }
    }
  }
}
```

站点仅发现固定的 Host 和实例，设备在线与否由 OIS 查询。roles 和 environments 描述此站点的关联用途，允许兼具两种角色或为空。当前只按站点登记的范围发现，不自动接管 OIS 中的所有设备。相同名字的新实例不能替代旧实例。授权需要 status 和全部关联环境的可见权，且有对应 gateways 或 edges 范围。readers 可对指定查看者补充摘要可见性，不能绕过环境检查。管理还需明确授予并批准 manage_network。已有网关在「关联已有网关」内选择；「安装网关」延续本页原生转发进程的安装方式，两种流程不能同时绑定同一监听端口。

在界面选择已授权的配置范围或先仅关联。接管前核对 host、用途、修订、资源 ID 和影响，确认后核对双方回执及真实响应。已由原生部署引擎生成的 Nginx 仍由该引擎唯一写入。只读投影模式下，应用不会接收任意配置文本、信任私钥或系统命令，不能直接重写现有站点文件。投影按路由管理归属，转发与证书能力以实际适配器为准。

接管范围核实后，管理员可以对每个实例登记 route_owners，格式为 `{"api.example.org":"route/api.example.org"}`，值必须引用本站已接管的真实资源。原生部署在预览和执行时核对所有涉及网关上的委托。归还或解除关联后，已运行的业务继续转发，受保护路由的下一次变更会被阻止。需要解除保护时先单独审核站点映射。若 OIS 在确认过程中失联，使用原 plan_ref 重试恢复回执，不要替换实例。

## 本机闭环

在新的专用目录中执行。管理器、示例、节点和 FRP 都只监听回环地址。已启用的站点重启会复用第一次选定的管理端口和示例端口，遇到占用时停止并提示核对。

```powershell
$env:LOOM_DEVOPS_HOME = 'E:\loom-local-edge'
python start.py demo --edge-local --port 0
```

1. 打开返回的 `url`。用 `login_file` 指向的本机文件登录。接入 OIC 时使用独立的 `oi.grant_file`。
2. 在「公网节点管理」添加节点，地址填 `127.0.0.1`，关联环境 `local`。仅回环的 `--edge-local` 演练默认 **FRP TCP**，控制端口 17000，也可选 FRP WebSocket 或本机直连。在本机的独立私有目录里执行管理台提供的安装命令。
3. 节点和线路就绪后，进入应用 hello 的环境 local，在「域名与路由」选择裸 IP、上一步节点、HTTP、端口 18080 和端点 web。访问 [应用健康检查](http://127.0.0.1:18080/health) 确认应用和版本。发布 v2 或回滚后再次核对。
4. 需要演练域名时，在根域名管理添加自己可控的测试域名，关联节点并选择泛解析，再在应用里用完整主机名建路由。裸 IP 监听会独占所在节点的端口，可另用 18443。外部 DNS 模式需要在权威 DNS 完成解析，单次携带 Host 的 HTTP 请求只能验证路由。
5. `python start.py down` 停止管理器及其回源客户端。节点在安装目录下独立运行，状态目录为 `.loom-edge-<节点名>-<代次数字>`，例如 `.loom-edge-east-1`。要停止该进程，在此目录创建名为 `stop` 的空文件，等待进程消费后退出。不要删除身份文件。若身份丢失，由操作者重置配对并用新命令安装，旧身份失效。同步更新开机启动配置和证书目录到新代次。

第一次建立 FRP 线路时两端分别为当前平台下载校验过的 FRP 0.72.1。离线使用须在启动管理器前以及执行安装命令前分别设置 `LOOM_EDGE_FRP_DIR`，指向本地可信程序目录。管理器使用 frpc，公网节点使用 frps。管理器启动参数 `--offline` 还需按[首次启动说明](running.md#local-start)准备依赖。演练端口被占用时，可在首次启动前更改 `LOOM_DEVOPS_EDGE_PORTS`，用逗号分隔可选业务端口。

<a id="transport"></a>

## 回源方式与端口

先确认独立的管理回调入口可用，再选择公网节点和环境之间的连接方式。对外 HTTP、HTTPS 或其他业务端口独立配置。例如应用对外提供 HTTPS 443，回源可用 UDP 7000 上的 WireGuard，也可用 TCP 7000 上的 FRP。端口以预览为准。

| 选择 | 上线前准备 |
| --- | --- |
| WireGuard（新建默认） | 两端需 Linux 内核支持 WireGuard，提供 `ip`、`wg` 与管理专用网卡的权限。节点只对环境出口开放所选 UDP 端口。环境网关主动连接并保活。首次同步需双方生成并交换公钥，私钥留在各自的私有状态目录中 |
| FRP TCP | 节点运行 frps，环境网关运行 frpc。节点对环境出口开放所选 TCP 端口。FRP 代理的回源端口只监听回环 |
| FRP WebSocket | 与 FRP TCP 准备相同，链路须允许原生 WebSocket 握手，握手后在隧道内启用 FRP TLS。它与应用是否对外提供 WebSocket 无关 |
| 私网直连 | 管理员在站点 `edge_control.direct_origins` 登记环境网关的私网 IPv4，确保节点可以经可信网络访问该环境的回源端口。无需公网隧道接入口 |

WireGuard 的专用地址池与直连配置见[站点网络策略](network-providers.md#新建与调整线路)。调整已有关联时先确认受影响的业务和长连接。某一端缺少工具、权限或端口时，在「环境与回源线路」查看原因。修复后重新核对线路和业务访问，未经确认不要改用其他方式。

### 长连接验收

1. 在入口建立 WebSocket，记录连接标识和第一次回显。另开一路 SSE 观察连续序号，同时检查活跃连接数。在应用不发心跳的条件下让 WebSocket 空闲五分钟，再在原连接发送第二条消息。
2. 若回显失败，从公网节点本机走同一入口对照。分别检查客户端到节点、节点到环境和后端的空闲超时。网关在 TCP 各段启用系统保活，WireGuard 单独维持 UDP 映射。HTTP 代理主动关闭空闲流时，仍需调整代理策略或在应用层提供心跳。
3. 只在隔离实例上演练中断。记录旧连接是否保留、新请求首次成功的时间和事件是否缺失。节点进程重启会关闭原有套接字，配对和线路配置可复用。

## 正式站点

先准备一个稳定、能从待接入节点访问的 HTTPS 管理入口，反向代理到现有管理端口。管理回调不应依赖正在创建的业务线路。公网侧仅需放通 `GET /edge/runtime.py`、`POST /edge/enroll` 和 `POST /edge/sync` 到管理器，保留 Authorization 头，不记录请求体和凭据。管理页面和管理 API 仍由独立的访问策略保护。

在全新站点固定以下配置。长期保留相同的 Compose 项目、环境变量和数据卷。普通启动器同样识别这些环境变量，省略 `--edge-local` 即可。

```sh
export LOOM_DEVOPS_MANAGER_URL=https://control.example.com
export LOOM_DEVOPS_EDGE_PORTS=80,443,8080
export LOOM_DEVOPS_RESERVED_PORTS=2222,22022
```

**Compose 启用 WireGuard。** 在支持 WireGuard 的 Linux 宿主机上，按需选用下方一条命令。示例使用独立的新项目。已有站点升级时保留原项目名，先备份。

```sh
# 单管理器
docker compose -f compose.yaml -f compose.wireguard.yaml -p loom-site up -d --build --wait

# 双管理器
docker compose -f compose.cluster.yaml -f compose.cluster.wireguard.yaml -p loom-cluster up -d --build --wait
```

覆盖文件在镜像构建时额外需要 Debian 的 `iproute2`、`wireguard-tools` 和 `util-linux`。仅管理器使用 `setpriv` 切换到 `10001:10001` 并保留管理自身容器网络的 `NET_ADMIN`。入口、数据库和执行器不增加网络管理权限。之后维护该项目时沿用相同的两份 `-f` 和项目名，进入管理器容器时给 `exec` 加 `--user 10001:10001`。

基础 Compose 模板不授予网络管理权限。只用 FRP 或直连时，可以省略第二份覆盖文件，并在新建关联时显式选择相应方式或调整[站点默认值](network-providers.md#新建与调整线路)。已保存的 WireGuard 线路不会自动改走 FRP。

启用接入时，镜像构建阶段为只读管理器安装经内容摘要和版本验证的 frpc，两个管理器可出站。数据库、执行器与 Redis 仍仅连内部网络。离线构建须同时准备适用于目标 Linux 架构的 `host/wheels/frpc` 和 `host/wheels/frpc.LICENSE`，并传入独立核对的文件摘要 `DEVOPS_FRPC_SHA256`。已部署的固定宿主也需要更新，单独替换 manager.zip 无法增加宿主转发路径或安装网络工具。

- 公网节点运行 Python 3.10+。安装命令由操作者获取，10 分钟内有效且只能兑换一次。它会启动后台进程。开机自启由宿主服务管理器负责，可用 `python edge_runtime.py --manager https://control.example.com --edge east --state <原状态目录>` 复用配对。
- 业务监听端口必须位于允许列表。80/443 需要节点运行账号有对应的低端口绑定权限。HTTPS 在该节点私有状态目录下准备 `certs/<证书名>.crt` 和 `certs/<证书名>.key`，并在站点的 `edge_control.certificates` 里配置证书名称对应的允许主机名。私钥留在节点本机。
- 默认保留 22、65533、5432、6379、8850。请把其他既有入口加入保留列表。首条隧道接入口默认 7000，后续从 24300 起的分配区间按可用端口分配。原生 TCP、UDP 入口可能有独立线路，WireGuard 在同一对节点和环境上共享接口与 UDP 端口，FRP 专线须核对各自的 TCP 接入口。
- 首次只给 `local` 环境授权。Compose 初始仅批准管理器自身发布，业务应用仍须有站点批准的来源、运行位置、后端和端点。其他环境需管理员扩展 `edge_control.environments` 和对应授权。采用[原生站点接管](self-host.md)时保持既有站点策略。
- 正式站点默认回调 URL 不从请求头推断。未设置 URL 的普通站点不启用接入。已有站点不根据环境变量新增授权，迁移前备份站点文件并由管理员显式配置。站点的 `edge_control` 需要 `manager_url`、`ports`、`reserved_ports`、`allow_endpoints`、`environments`，可指定绝对路径 `frp_dir`。正式站点关闭 `allow_loopback` 和 `loopback_only`。原有安装若未预置 frpc，应先更新固定宿主和镜像。
- 新站点操作者和 Agent 的网络权限都包含 `manage_network` 和 `set_ingress` 的操作与审批。还需通过原有应用、环境、部署及 `edges`、`zones`、`domains`、`endpoints` 范围检查。可按组织收窄范围。仅操作者另有 `edge_installer` 的操作及审批权。Agent 无法自行签发，即使能登记节点。

## 已接入节点升级

既有 FRP TCP 线路保留。切换连接方式前先升级管理器和公网节点的接入程序。若出现 `edge_runtime_upgrade`，请管理员在维护窗口内备份原程序与私有状态目录，先转移受影响的业务。仅停止本节点的受管接入程序，使用与管理器同版本的可信 `providers/edge_runtime.py`，按原管理地址、节点名和状态目录重新运行。保留原配对，无需重置身份或重新签发接入命令。若使用开机自启，请同步更新启动路径。先验证原线路仍可用，再预览和提交方式变更。
