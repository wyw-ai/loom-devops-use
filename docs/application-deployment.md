# Loom 应用部署与组合装配约定

**每个能独立发布、回滚和停机的应用有一份有效的部署清单。** 多个应用可以共用仓库、Compose、Dockerfile 和镜像。每个运行单元只有一个负责启停它的应用，其他应用通过依赖使用它。

本文定义[官方目录](../manager/catalog.py)中的 6 个 Loom 产品和 7 个配套产品的管理边界。[默认组合](../catalog/loom.yaml)包括 6 个 Loom 产品、PostgreSQL 和 Redis，共 8 项。其余 5 个可选基础设施条目不随默认组合部署。产品标识、仓库名和可独立交付的目标并非一一对应。

## 当前可执行范围

[发现器](../sdk/discovery.py)从固定快照解析 v2 清单和可推断的候选，[编译器](../sdk/applications.py)只生成所选应用的执行计划。GitHub 路径能直接发布站点允许的静态网页和简单容器。需要挂载、复杂 Compose 配置、初始化或多单元协作的应用必须有获准的运行位置与交付适配器，预览会说明未满足的输入。仓库不能下发宿主命令，管理器不对共享 Compose 执行整套启停。

组合维护者把 `catalog/loom.yaml` 的 `contracts` 和 `suites` 放入目标环境。环境所有者提供获准来源、运行位置、资源输出、分配方式与身份。参见[运行配置](spec/reference/runtime.md)和[隔离验收示例](../tests/ra_family.py)。控制台与 Agent 读取同一份组合预览，按应用分别确认。空环境指没有已部署的目标应用。只拿到仓库地址不能替代准备运行设施、批准权限或配置密钥。

仓库同时提供整套自举入口和单独的应用清单时，可以在自举 Compose 顶层声明 `x-loom-discovery: {infer: false}`。仓库须有显式清单。发现器仍校验被引用的服务，跳过该文件中未被认领的服务，避免把整套自举环境再导入一次。

在本仓执行 `python catalog/check_family.py --root <关联仓库父目录> --devops .` 验证跨仓清单、组合与 CI 目标。检查清单通过只证明结构和引用有效。下文的验收场景还需要实际环境、交付适配器和运行回执。

## 最小示例 · Dockerfile 与 deployment.yaml

下面两个文件即可声明一个独立 HTTP 服务。示例镜像在构建时生成页面，启动时只提供此目录的内容。构建环境须能拉取基础镜像。

~~~dockerfile
# Dockerfile
FROM python:3.13-alpine
WORKDIR /srv/site
RUN echo ok > index.html
EXPOSE 8080
HEALTHCHECK CMD wget -qO- http://127.0.0.1:8080/ || exit 1
CMD ["python", "-m", "http.server", "8080", "--bind", "0.0.0.0"]
~~~

~~~yaml
# deploy/deployment.yaml
version: 2
project: hello-web
units:
  web:
    dockerfile: {file: Dockerfile, context: .}
endpoints:
  public: {unit: web, protocol: http, port: 8080, health: /, default: true}
~~~

构建上下文是仓库根目录。`public` 是端点名，不自动开放公网。容器端口和 HTTP 探针都可从这份 Dockerfile 推断，示例显式写出便于核对。端口、健康路径或应用标识变化时一起复查。

## build.targets

只构建安装包或可下载文件时可在仓库根目录使用下方清单。附带服务时保留服务的 units。构建节点以获准仓库与指定提交为输入，清单引用构建机预置的配方，outputs 填文件名。下载目标不分配环境、端口或域名。

~~~yaml
version: 2
project: desktop
units: {}
build:
  targets:
    windows-x64:
      platform: windows/amd64
      recipe: desktop-win
      requires: [node, rust]
      outputs: [setup.exe]
      distribution: download
~~~

登记后用 inspect(view="builds", application="desktop") 查看实际匹配节点。用 options(intent="build", target="download", application="desktop") 预览并提交构建，按 operation_id 确认结果，文件默认私有。仅在明确需要公开下载时预览并提交 distribute, target=download。查看下载中心用 inspect(view="downloads")，撤销用 withdraw, target=download。OIApp 及 Bundle 的 Registry 发布继续使用 distribute, target=registry。

## 清单字段 · 单元、输入与端点

- 每个文件只放一份 YAML 或 JSON 映射。必填 `version: 2`、`project` 和非空 `units`。应用标识和依赖别名用字母或数字开头，后续允许字母、数字及 `_.@-`，总长不超过 127。清单不支持 YAML 锚点、别名或重复键。
- `units.<名称>` 必须且只能指定一种运行来源。`dockerfile` 要求 `file` 和 `context`，`compose` 要求 `file` 和 `service`，`oiapp` 和 `native` 要求 `file`。清单中的文件与目录从仓库根定位，使用正斜杠，不允许绝对路径、`..` 或符号链接。Compose 内部 build 按 Compose 文件所在目录找上下文，再从上下文找 Dockerfile。
- `requires: [lab]` 指向同一应用内的前置单元，不能成环。`bindings: {storage: db}` 将运行槽映射至本清单的 `dependencies.db`。槽的实际注入由运行位置及受信适配器负责。`ready` 是就绪检查名称列表。`maintenance.on_failure` 支持 `pause`、`rollback`。是否能执行回滚取决于已保留的 Release 和运行位置。
- 可选 `inputs` 是需要环境满足的输入名称数组，例如 `[runtime_image, model_route]`。填入名称不会生成相应配置。清单不放账号、密钥、连接串或主机命令。`provides` 的每项引用本应用的 `unit` 并列出 `capabilities`，仍须由环境批准实际资源和输出。
- `endpoints` 可省略。若显式声明，每个端点要求 `unit`、`protocol`、整型 `port`（1–65535）。`http`、`https`、`websocket` 还要有实际可访问的 `health` 路径。`tcp` 和 `udp` 不允许填写 `health`。最多一个 `default: true`。多入口时主动标明默认端点。
- 固定提交确定本次代码与输入。Dockerfile 决定镜像构建，Compose 描述服务组合，应用清单确定归属，环境决定资源、容量、凭据引用和实际部署位置。更新和回滚按应用核对目标 Release。

## 同仓多应用 · Compose 拆分示例

同仓多应用（monorepo）按发布边界拆分。单应用沿用 `deploy/deployment.yaml`，多应用使用 `deploy/<应用标识>/deployment.yaml`。一个目录里的多份声明可以引用同一份 Compose 的不同服务。沿用 `project` 表示稳定的应用标识。目录名、镜像名和 GitHub 仓库名不决定应用身份。根目录单份 `deployment.yaml` 也可发现。这三个位置都接受 `deployment.yml`。遇到同一标识重复声明、不同应用同时认领同一服务或显式清单损坏时，预览应指出冲突文件，要求消除歧义。禁止用推断掩盖显式错误。

下面用 RA 完整安装的服务名演示拆分。以下三份文件分别保存，`---` 仅供阅读时分隔。还需同仓的 OIS 与 OIC 清单，路径以固定快照的仓库根目录为基准。接入时还须验证实际启动程序能消费相应的配置。

~~~yaml
# deploy/ra/deployment.yaml
version: 2
project: ra
units:
  web:
    compose: {file: compose.yaml, service: ra}
    bindings: {storage: db, events: bus, tools: oi, host: client}
dependencies:
  db: {kind: resource, capabilities: [postgres], share: loom.events/store, allocate: true}
  bus: {kind: resource, capabilities: [redis], share: loom.events/bus}
  oi: {kind: deployment, capabilities: [ois], share: loom.oi/server}
  client: {kind: deployment, project: oic, capabilities: [oic]}
endpoints:
  web: {unit: web, protocol: http, port: 7331, health: /health, default: true}
inputs: [runtime_image, init_state, model_route]
maintenance: {on_failure: rollback}
---
# deploy/postgres/deployment.yaml
version: 2
project: postgres
units:
  database:
    compose: {file: compose.yaml, service: db}
provides:
  database: {unit: database, capabilities: [postgres]}
maintenance: {on_failure: rollback}
---
# deploy/redis/deployment.yaml
version: 2
project: redis
units:
  cache:
    compose: {file: compose.yaml, service: redis}
provides:
  events: {unit: cache, capabilities: [redis]}
maintenance: {on_failure: rollback}
~~~

若已有 Compose，直接引用具体服务，保留 build 与 Dockerfile 的关联。启动命令、挂载或初始化超出运行位置支持范围时，按 `missing` 补齐交付条件。不得删除关键配置来绕过检查。

## 跨仓库共享依赖与绑定 · 契约示例

**应用声明需要共享什么，环境记住实际选了谁。** 在依赖上加一个可选的 `share`，写成 `约定名/角色名`。`capabilities` 用来筛选合格的提供方，`share` 要求所有引用者用同一个绑定，`allocate: true` 允许在该提供方上为每个逻辑部署单独分配资源。省略 `share` 时独立匹配，通用的 Redis 缓存不因此加入事件通道。

另一个仓库的 Chat 使用不同的局部别名，依靠相同的共享角色连接 RA 所用的事件设施与 OIS。下面是主服务清单。还须由受信适配器提供完整 `chat-server.zip`，其中包含 `chat_runner.py`。仅安装源码中的适配器不能启动 Chat 主服务。

~~~yaml
# deploy/chat/deployment.yaml
version: 2
project: chat
units:
  server:
    oiapp: {file: oiapp/app.yaml}
    bindings: {directory: directory, host: client, storage: journal, events: notifications}
dependencies:
  journal: {kind: resource, capabilities: [postgres], share: loom.events/store, allocate: true}
  notifications: {kind: resource, capabilities: [redis], share: loom.events/bus}
  directory: {kind: deployment, capabilities: [ois], share: loom.oi/server}
  client: {kind: deployment, project: oic, capabilities: [oic]}
provides:
  chat: {unit: server, capabilities: [chat]}
inputs: [chat_server_package, issuer_binding]
maintenance: {on_failure: rollback}
~~~

资源依赖用 `kind: resource`，按需声明 `allocate`。部署依赖用 `kind: deployment`，可指定 `project`、`version`，不能填写 `allocate`。两者均写 `capabilities` 数组，`ready` 可选。共享约定 `contracts` 属于环境配置，不能粘贴进应用清单。下方前两项来自 `catalog/loom.yaml`。第三项 `media.assets` 只展示其他产品如何定义同桶约束，须另行配置后才能引用。

~~~yaml
# 组合描述节选，实际资源由各环境选择
contracts:
  loom.events:
    required: [store, bus]
    roles:
      store: {capability: postgres, same: [cluster_id], allocate: true}
      bus: {capability: redis, same: [service_id, logical_db, notification_stream]}
  loom.oi:
    required: [server]
    roles:
      server: {capability: ois, same: [deployment_id]}
  media.assets:
    required: [originals]
    roles:
      originals: {capability: object_storage, same: [service_id, bucket_id]}
~~~

`required` 表示整组就绪的条件。应用只接收自己声明且获准使用的角色。`same` 列出必须一致的输出字段，由受信适配器提供稳定标识，不能用空值、地址相似或凭据相同代替。DevOps 只校验这些约束，无需识别产品名。

| 共享角色 | 必须一致 | 各自保留 |
| --- | --- | --- |
| `loom.events/store` | 事件组合共用一个 PostgreSQL 集群 | 按逻辑部署分库、分角色，隔离事件记录和业务状态。同一部署的副本复用原库和命名空间 |
| `loom.events/bus` | 事件组合共用一个 Redis 服务。RA 和 Chat 的通知使用同一逻辑库和同一条事件 ID 流 | 各自的访问权限和消费进度。各自回查自己的事件记录。RA 与 OIS 的跨部署通信另按配对使用有方向的流 |
| `loom.oi/server` | 接入 OI 的应用和设备使用同一个逻辑 OIS，副本增减不改变绑定 | 各自的调用身份、授权和设备连接。由 OIC 托管的应用核对宿主所连的 OIS，不额外创建 OIS 或复制宿主凭据 |

例如图片上传和转码服务都引用 `media.assets/originals`，分别取得写入和读取授权。两者的 `service_id` 相同，但 `bucket_id` 分别为 `photos` 和 `archive` 时，预览应指出桶不一致，不能通过校验。各应用的账号、访问密钥和权限不参与相等判断。

### 首次装配和后续变更

按环境、共享组和角色核对已有绑定。默认组为 `default`，同环境部署多套组合时由环境指定其他组。引用相同角色时须复用同一提供方并核对约定摘要与输出标识。预览不分配资源。受理单个应用的发布操作时复查并预留相关绑定。`required` 中其余角色须已就绪或包含在该计划内。OIS 提供能力，无需依赖自身。

组合预览列出可以继续、等待依赖和缺少条件的应用。先处理已获准的前置提供方，再重新预览消费者。不能把整套组合当成一次原子安装。已有绑定不符时单独评估迁移和回滚，禁止为通过预检而静默更换数据库、事件通道或 OIS。

## placement

默认自动装配。指定复用已有提供方时，缺失、无权、容量不足或不健康均不会改为新建。指定独立新建时，原服务保持原样。应用的源码构建、服务、持久数据和设备身份可以分别决定。

1. 用 `preview(ref)` 取得 `dependency_choices` 和 `state_choices`。按需改选，不要猜引用。多选一时，使用返回的候选 `ref`。
2. 应用发布时按清单填写 `bindings[依赖名]`，按单元填写 `state_mounts[单元][名称]`。例如新建一个服务，复用已有数据库与数据卷，同时使用全新的设备身份。

```json
{
  "bindings": {"db": {"strategy": "reuse", "ref": "db-a"}},
  "state_mounts": {"worker": {
    "files": {"strategy": "reuse", "ref": "archive"},
    "device": {"strategy": "new"}
  }}
}
```

3. 若显式新建依赖需要额外部署，先确认 `supply_options` 中的提供方和成本，获准后单独发布，健康后按其 `binding` 重新预览原申请。固定共享角色和在用数据不会自动换主。
4. 商店使用 `changes.placement[条目 ID]`，按 `placement.candidates` 选复用目标，按 `placement.state_choices` 单独填该条目的 `state_mounts`。复用运行中的服务时不更换其挂载。
5. 若旧实例仍持有相同卷或身份，先完成独占交接。切换镜像不会逆转数据库迁移，变更前按业务方式验证备份可恢复。

## 发现和发布

1. GitHub 仓库接入首轮省略 `application` 与 `port`。固定提交后读取显式清单。多个候选按 `project` 选择应用再预览。发现或登记阶段不启动容器、执行仓库脚本或分配数据库。
2. 自动推断会检查已引用的 Compose 和仓库根的 `compose.yaml`、`compose.yml`、`docker-compose.yaml`、`docker-compose.yml`。没有显式清单时也检查上述部署目录。除显式关闭推断的文件外，未认领的服务分别产生候选。由 `service_completed_successfully` 引用的初始化服务不单独推断为应用。其他迁移任务、后台作业和副本要人工核对归属。只有缺少清单和 Compose 时才按常规位置的 Dockerfile 推断。
3. `ports` 和 `expose` 采用容器目标端口，优先于末级镜像的 `EXPOSE`。宿主机映射不写入 `endpoints.port`。可识别的本地 HTTP 健康检查能提供候选路径。后台任务可以没有入口，不能从容器存活推断出 HTTP 路径。
4. 同应用 `depends_on` 转为单元顺序，跨应用依赖须核对目标服务和能力。仅靠镜像、服务名或端口无法判定跨仓共享、账号或分库规则。预览显示缺项时，在原环境补齐获准配置后重新检查。发布只操作所选应用，禁止对共享 Compose 整体执行 up 或 down。

## 错误码与修正

| 错误码或 missing 项 | 下一步 |
| --- | --- |
| `invalid_application_manifest` | 按返回的相对路径及具体错误检查 v2 格式、字段、文件和归属。修复显式清单，勿改用推断掩盖错误 |
| `duplicate_project`、`duplicate_service` | 保留唯一项目标识，每个 Compose 服务只由一个应用认领。其余应用改为依赖 |
| `invalid_path`、`unknown_compose_service` | 核对仓库根相对路径、文件是否随提交交付、`service` 是否与 Compose 键完全一致 |
| `ambiguous_unit_source`、`unknown_dependency` | 每个单元保留一种来源，`bindings` 的值须能在 `dependencies` 找到 |
| `application_selection_required` | 从 `candidates` 选目标，把标识传给 `application` 再预览 |
| `github_port_required`、`default_endpoint`、`port_conflict`、`health_conflict` | 核实容器实际监听和探针，修正冲突或指定默认端点。只在要求补端口时传 `port` |
| `deployment_inputs_required` | 根据 `missing` 核实镜像、初始化、挂载、秘密引用、受信交付适配器及运行位置，勿在清单写秘密值 |
| `unknown_share`、`incompatible_share` | 核对环境中已批准的角色、能力和 `allocate` 设置 |
| `shared_role_required`、`share_outputs_required` | 补齐组合中的其他角色，或由受信提供方发布 `same` 所需的稳定输出 |
| `shared_binding_conflict` | 比对组、现有绑定、目标和约定版本。先确认迁移影响，勿直接换绑 |

## 官方目录的应用边界

表中是统一后的管理归属。实际可部署性由制品、适配器、资源和验收共同决定。官方身份来自站点核准的目录，不能由任意仓库自报。

| 官方标识 | 管理边界与仓库入口 | 不随普通应用发布而改变的对象 |
| --- | --- | --- |
| ra | loom-remote-agent 的 compose.workspace.yaml 中 ra 服务。已有 OI 时可选 compose.reuse.yaml 的 ra | OIS、OIC、数据库、Redis、工作区 |
| ois | loom-oi 的 scripts/standalone/compose.yaml 中 ois，先由发行流程准备所需二进制。也可由组合仓提供对应服务 | OIC 设备身份和共享数据 |
| oic | 同一 Compose 的 oic 或独立宿主程序。设备安装由 OIC 生命周期管理 | OIS 和其他设备 |
| registry | loom-oi 的 apps/registry/app.yaml，按 OIC 实例管理索引与分发 | 已安装设备及设备上的应用 |
| chat | loom-chat 的服务端和配套 OI 适配器可共同验收发布，单独托管的网关另定归属 | 聊天记录、共享事件服务 |
| devops | loom-devops-use 的 compose.yaml 或 compose.cluster.yaml 负责自举。Manager 与 Executor 按同一发布版本协调滚动 | 固定宿主、入口、管理库、共享事件通道 |
| postgres | 独立数据应用，使用环境批准的镜像、存储和分配器，提供 PostgreSQL 能力 | 各消费方已分配的库 |
| redis | 独立数据应用，提供缓存或事件能力，按用途明确隔离或共享 | 已有事件流、持久数据及其他消费者 |
| alist | 独立文件服务，提供挂载或 WebDAV 能力 | 文件与访问策略 |
| nginx | 管理独立运行的反向代理，内嵌代理由其所属应用负责 | 其他网关和路由 |
| caddy | 管理独立入口与其运行版本 | 证书状态及无关域名 |
| frps | 独立的公网穿透服务端 | 既有监听和管理通道 |
| frpc | 独立的穿透客户端 | 无关线路和 SSH 通道 |

独立托管的 edge-use、github-use 等扩展遵循相同规则。随管理器交付的内部进程归所属应用。普通设备上的 OIApp 和 Bundle 仍由 Registry 分发、OIC 安装。只有需要由 DevOps 独立管理运行生命周期时才提供应用部署清单。

## 从现有交付迁移

目录标识用来发现产品。一个产品可以分成多个独立发布目标。[主干 CI](update-sources.md#server-ci) 当前有以下七个交付目标，首发、更新、回滚都要能通过同一份应用描述定位它们。

| 仓库 | 应用职责 | 当前制品 | 需要保留的执行方式 |
| --- | --- | --- | --- |
| loom-devops-use | 管理器 | `manager.zip` | 固定宿主接收，按副本交接 |
| loom-devops-use | 管理台入口 | `entry-server.zip` | services/entry/image，容器端口 8080，绑定站点套接字 |
| loom-devops-use | 公网探针 | `probe-server.zip` | services/probe/site，容器端口 80，健康路径 /health |
| loom-remote-agent | RA | `loom-harness` | 交付固定二进制，保留站点运行配置 |
| loom-oi | OIS | `ois` | 交付固定二进制，保留现有身份 |
| loom-oi | Registry | `registry-server.zip` | OIC 托管服务整包 |
| loom-chat | Chat | `chat-server.zip` | OIC 托管服务整包 |

网关入口和探针的 Dockerfile 没有 EXPOSE。核对 `deploy/entry-server/deployment.yaml` 和 `deploy/probe-server/deployment.yaml` 各自的容器端口及健康检查。已有站点接管须先核对 Release、服务归属与数据位置。

## 设计目标与待验收范围

以下是验收标准，不能据此宣布已经完成或承诺所有运行位置都可执行。推断结果导出、跨应用共享构建缓存、生成特定执行器的 rollout.json 和整组变更的完整影响分析须分别验证。现有管理器按应用处理发布。核对历史清单与制品时不得通过重新推断覆盖人工确认的归属。共享卷和已有分配应在消费者回滚或卸载后保留。

多目标交付应让同一仓库的三个 DevOps 目标独立登记，分别预览入口和探针，只更新其中一个，验证另两个的 Release、镜像引用和启动时间保持不变。每次只允许一个管理者控制同一运行单元。

### 用 RA 验收约定

- 空环境导入完整组合时，识别 ra、ois、oic、postgres 和 redis 五个可管理应用，init 是一次性初始化。共享镜像构建一次，分别记录各应用的版本。初始化任务只执行获批的步骤，失败后能核对哪些资源已创建。
- 环境已部署 OIS、OIC、PostgreSQL 和 Redis 时，只选择 RA。预览应显示复用对象、单独分配的库以及还需提供的配置。RA 当前初始化脚本会生成本地数据库连接和 Redis ACL，默认构建还依赖 loom-core 与 loom-oi 源码。未能正确替换这些输入时必须指出缺项，不能宣称复用成功。
- 同一提交发布 RA 后只回滚 RA。检查 OIS、OIC、数据库和 Redis 的版本、启动时间、分配与数据均未改变。单独更新 Redis 时，预览列出受影响的消费者。
- 共享 Compose 增加服务、改名或修改宿主机端口时，展示受影响应用。不可凭文件摘要变化重启所有应用。只有部署描述、制品、依赖与实际运行配置发生相关变化的应用才产生待确认变更。
- 选择 DevOps 自更新时，沿用现有副本交接、就绪验证和失败回滚机制。不得将整个自举组合重建为一次应用更新。
- 从不同仓库依次安装 RA 和 Chat，再交换顺序或同时安装。每组最终只有一套事件基础设施和一个逻辑 OIS。核对专库隔离、通知流一致和各自授权，实际发送并补读消息。将其中一方的流名改错，预览应指出不一致。
- 同环境再装一套隔离组合，并加入只需要 Redis 缓存的应用。检查两组无串用，缓存应用无法取得事件流权限。把已有部署接入另一组时先显示迁移影响，取消后原连接保持不变。
- 用独立仓库的上传和转码服务复验相同规则。相同集群下的不同桶必须能识别为冲突，替换为同一桶后分别验证读写授权，全程无需新增产品专用逻辑。
