# Loom DevOps

## 从 OI 或 RA 开始

空机器上可以只克隆 [OI](https://github.com/wyw-ai/loom-oi) 或 [Remote Agent](https://github.com/wyw-ai/loom-remote-agent)，在仓库根目录运行 `docker compose up`。两者共用同一个标准安装。OI 入口默认提供 DevOps，RA 入口还会让 DevOps 安装 RA。已有标准 OI 时，优先在原管理台的应用商店安装所需应用。详见[标准 OI 的启动与复用](docs/spec/architecture/deployment.md#standard-seed)。

## 应用商店

从「应用商店」查看应用、工具包和套件。从「设置 → 软件源管理」订阅更多来源。官方目录来自 [wyw-ai/loom-app-center](https://github.com/wyw-ai/loom-app-center)。选定环境或节点后先预览，确认会复用和安装哪些内容。详见[管理台与 Agent 操作](docs/spec/reference/app-center.md)和[节点接入](docs/spec/reference/store-nodes.md)。

Loom DevOps 的目标是让人和 Agent 用同一套发布记录管理普通应用、Loom 服务和应用依赖。给定一个应用和目标环境，应当能解释当前运行的版本、谁可以改变它、下一次发布会影响谁，以及失败时如何恢复。

**接入应用**　参考[应用部署约定](docs/application-deployment.md)。同一个仓库可以分别发布多个应用。用管理台「应用 → 添加应用 → 组合部署」或 `inspect(view="assembly")` 查看授权环境的依赖顺序和缺项。参见[本机空白 Agent 验收](docs/ra-evaluation.md)。

**开发前查约定**　给 Agent 开通目标 DevOps 实例的只读 `docs` 后，它可在写部署文件前按需检索[开发指南](docs/agent-guide.md)、部署规范、共享契约和真实示例。`python start.py call docs` 在未启动站点时也可读取本地包目录。

## 第一次启动

**从 OIS 发现或接管已有部署**请先看[首次准备与交接](docs/host-management.md#handoff)。优先复用已发布的实例。设备安装通道不可用时，管理员可通过目标已有的运维能力委托首次准备。从核验过的宿主包执行 `python -I -B host/prepare.py /srv/devops-control/request.json` 只读预览。身份和运行情况不明时不能直接创建新实例。

**Docker 常驻部署**使用 `docker compose up -d --build --wait`，随后通过 DevOps 发布 DevOps 自己。双副本站点使用 `docker compose -f compose.cluster.yaml -p loom-cluster up -d --build --wait`。见[首次安装与不停机更新](docs/self-host.md)。用 `python cluster_compose.py 3 -o compose.three.yaml` 生成三组管理和执行节点，启动时将 `-f` 指向新文件。见 [N 副本接管与故障演练](docs/self-host.md#cluster)及[事件与多主机部署边界](docs/spec/architecture/distributed.md)。

**本机快速体验**可在仓库根目录用普通用户运行下面一条命令。需要 Python 3.10+、venv、pip 和首次下载依赖所需的网络。

```sh
python start.py demo
```

它会在本机启动私有 PostgreSQL、管理台与执行器，并通过正式发布流程上线示例应用 `hello`。输出的 `url` 是管理台地址，`login_file` 指向本机登录凭据，`example.url` 可直接访问。看到 `example.status=verified` 表示发布记录和 HTTP 检查都通过了。

只启动用 `python start.py`。查看现场用 `python start.py call inspect`。停止并保留数据用 `python start.py down`。默认目录为 `~/.loom-devops-local`，也可在第一次启动前把 `LOOM_DEVOPS_HOME` 设到其他盘。见 [Agent 快速操作](AGENTS.md) 和 [离线、外部库与正式接入](docs/running.md#local-start)。

## 适用范围

**已有可运行的站点管理器与独立 OIApp。** 管理台提供应用、环境、分发仓库、下载中心、根域名管理和网关管理。每份部署都能从应用和环境两处打开，依赖由管理器核对并装配。一个 OIApp 实例提供八个业务 Action 和只读 `docs`，管理器按业务动作独立授权。管理器支持本机 Docker、Kit 组合的逐副本发布、目标 OIC 的应用管理和站点提供的适配程序。已验证一个站点的独占执行、自动恢复与离线维护。跨物理主机的故障切换与所有上游的自动维护仍需独立验证。详见[安装、使用和验证](docs/running.md)。

**构建与下载。** 在应用的「构建」页查看来源、构建节点和历史。声明文件目标后，DevOps 从 OIS 自动匹配已授权的 build-use 实例，Executor 核验产物后生成私有 Release。可按文件[发布到下载中心](docs/console.md#构建和下载)或撤销链接。见[构建目标和站点配置](docs/spec/architecture/builds.md)。

**通过 DevOps 更新服务。** 接入[主干 CI](docs/update-sources.md#server-ci)后，推送到 `main` 会触发构建。站点逐件签收，同一仓库的管理器、入口和探针可各自发布。在「应用 → 详情 → 更新来源」检查目标部署，或让只获 DevOps 授权的 Agent 检查。核对候选、预览并确认后，按操作号验证运行版本和健康。后续更新无需开发工作区或 SSH。

**OIApp 与 Bundle 分发。** 在[已配置的站点](docs/registry.md#setup)，CI 交付受管候选。管理台「分发仓库」或 Agent 可预览、确认并查回执。以更新 filesystem 为例，DevOps 按已发布的依赖关系重建受影响的 Workspace Bundle，保留其他成员的版本和摘要。上架不会安装软件、重启实例或更改设备授权。普通本机启动不附带 Registry 发布身份。

**公网交付。** 管理员[登记可用域名、网关、线路和端点](docs/network-providers.md)后，Agent 发布时只需额外指定域名。每个公网节点与环境之间可[单独选择回源方式](docs/spec/reference/ingress.md#transport)，新建默认 WireGuard，也可选 FRP TCP、FRP WebSocket 或已获准的私网直连。用 `options(intent=line_bind)` 调整连接方式，托管入口用 `options(intent=route_set)` 调整路由与负载。线路离线时本地服务仍可先上线，公网验证通过后再返回可访问地址。见[交付验收与覆盖范围](docs/spec/goals/ingress.md)。

例如“给 One 装好 Minecraft，下次还能接着玩”。应用作者交付包、桌面模板和检查方法。Agent 选定获准环境，预览资源和影响，确认部署后凭操作号跟进。系统准备桌面、安装应用并重新挂载存档。下次换会话无需重装。

## 从哪里开始

- [向 Registry 分发软件包](docs/registry.md)说明 CI、发布进程和设备的分工。[Agent 契约](docs/spec/reference/actions.md#distribution)和[验收标准](docs/spec/goals/acceptance.md#distribution)说明怎样核对关联 Bundle 和设备隔离。
- [检查更新与追溯版本](docs/spec/reference/actions.md#updates)说明怎样核对运行制品和候选，确认后更新指定部署。管理员可[接入 CI 交付、工作区或固定镜像](docs/update-sources.md)。
- [添加应用 → 从模板选择](docs/console.md#添加应用)展示 Loom 和官方配套服务。站点[标记已批准的来源](docs/official-services.md)并分配运行位置后，在网页确认一次即可登记并上线。内置 [PostgreSQL 和 Redis 模板](docs/data-services.md)。
- [接入 GitHub 仓库](docs/console.md#添加应用)时，管理台和 Agent 都只需仓库 HTTPS 地址。公开源码可匿名读取，私仓自动匹配当前身份可用的[个人或组织 GitHub App 授权](docs/console.md#在设置中绑定-github-app)。默认由 DevOps 构建，也可指定 GitHub Actions 的工作流和产物。可先登记，再选择环境和域名发布。管理员负责[配置接入池](docs/spec/reference/projects.md#github)和[无人值守更新授权](docs/update-sources.md#github-use)。
- [One 项目发布](docs/iteration.md)说明离线申请、批准、Registry 分发、指定 Agent 验收、撤权与回退。维护者可以[按版本授权自动发布和持续探测](docs/iteration.md#supervision)。
- [规范入口](docs/spec/README.md)汇总目标、架构和验收。
- [本机 RA 验收](docs/ra-evaluation.md)从空白会话测试八种业务意图，并通过网页发送一句话完成真实发布。
- [Agent 调用契约](docs/spec/reference/actions.md)列出候选、预检、提交、追踪和内部授权。
- [网关接入与回源](docs/edge-setup.md)和[已有 edge-use 的配置归属](docs/spec/reference/ingress.md#gateway)和[管理台操作](docs/console.md#从零开通访问)说明如何选择回源方式、配置解析和应用路由。
- [域名、穿透与反向代理](docs/spec/architecture/ingress.md)说明流量如何从公网到达副本。[入口声明与变更](docs/spec/reference/ingress.md)给出部署和单独调整入口的参数。
- [运行环境与依赖声明](docs/spec/reference/runtime.md)说明怎样选择宿主、独占沙盒、共享资源和已有设备。
- [Minecraft 验收](docs/spec/goals/minecraft.md)从第一次分配电脑走到保留存档重建、独立升级与恢复。
- [部署拓扑与故障处理](docs/spec/architecture/deployment.md)说明管理器、执行器、OIC 和 Sandbox 怎样合作。
- [应用如何接入](docs/spec/reference/projects.md)说明应用作者、运维者和组合方案作者各自交付什么。
- [验收场景](docs/spec/goals/acceptance.md)从一台空机开始，覆盖普通网站、双副本服务、主机应用、隔离桌面和共享依赖。

## 代码归属

管理器和执行器在同一站点运行。管理器通过 `LOOM_DEVOPS_DATABASE_URL` 连接独立的 PostgreSQL 管理库。站点目录保留 `site.id`、`site.json` 和本机产物。OIC 上的应用仅访问管理 API。旧站点按[安装说明](docs/running.md)停写后导入一次。

| 目标路径 | 维护内容 |
| --- | --- |
| `manager/` | 项目和部署清单、依赖计划、授权范围、发布记录、维护策略、跨主机协调 |
| `ci/`、`services/` | 服务端制品的构建与交付、管理台入口和公网探针的通用镜像模板 |
| `catalog/` | 服务端制品签收，OIApp 和 Bundle 构建、候选签收、依赖验证、重组与 Registry 发布。站点进程单独安装 |
| `host/` | 受信来源导入、管理器版本暂存与切换 |
| `executor/` | 主机侧操作日志、执行权核验、检查点、切换、探测、回退和限定范围的产物清理 |
| `providers/` | Docker、原生服务、OIC、Sandbox 的调用适配。目标还包括 DNS、证书、网关与隧道适配 |
| `app/` | 普通 OIApp `loom-devops` 的清单、worker 和调用身份检查 |
| `devops.py`、`bundle.py`、`web/` | 本机引导、Kit 交接与回环管理台。共享管理接口和审计记录 |
| `release.py`、`sdk/`、`tests/` | 独立打包、部署描述与校验、执行一致性和故障演练 |

应用的构建、版本判断和业务探针放在应用自己的仓库。站点把多个项目组合起来时，拓扑、版本锁、升级顺序和联验放在组合方案仓库。部署一个新项目不应要求给管理器添加项目名分支。

OI 的[包管理与授权](https://github.com/wyw-ai/loom-oi/blob/main/docs/spec/reference/packages.md)由目标 OIC 执行。通用沙盒和桌面工具由 [loom-oi-apps](https://github.com/wyw-ai/loom-oi-apps) 维护。基础 Docker 项目可以独立部署，无需先安装 RA、One 或 OI。
