# 官方服务目录

[应用商店](console.md#应用商店)默认订阅 [wyw-ai/loom-app-center](https://github.com/wyw-ai/loom-app-center)。官方源维护下列 13 个应用模板，以及 Docker 运行节点、Windows 构建机等工具包和 Loom 套件。管理器附带[官方目录快照](../catalog/official.json)，便于首次启动和离线浏览。更新目录从「设置 → 软件源管理」预览并确认同步。

软件源中的条目说明应用用途、适用平台和来源。站点管理员提供可用版本、运行位置、依赖与权限。下列标识用于核对已登记来源的 `official` 字段。只有官方软件源可声明对应的官方身份，其他软件源即使使用同名条目也不能获得这些快捷操作。

| 分类 | 服务与标识 |
| --- | --- |
| Loom 平台 | Remote Agent `ra`、OI Server `ois`、OI Client `oic`、Loom DevOps `devops`、OI Registry `registry` |
| 个人空间与协作 | Loom Chat `chat` |
| 数据与文件 | PostgreSQL `postgres`、Redis `redis`、AList `alist` |
| 网络入口 | Nginx `nginx`、Caddy `caddy`、FRP 服务端 `frps`、FRP 客户端 `frpc` |

「Loom 全家桶」包含上述六个 Loom 应用及 PostgreSQL 和 Redis。首次安装和预览都无需访问私有仓库。已同步过旧版官方目录的站点，请在软件源管理中检查版本，再同步到带有 2.0.0 套件的版本。固定提交的站点需显式更新提交。已有安装保留在原环境。

## 其他软件源

在「设置 → 软件源管理」添加仓库地址，预览目录并确认。私有源需要在「GitHub App 绑定」授权读取目录仓库，部署应用还需有权读取对应应用源码，并为环境准备获准的部署位置。新装的标准 OI 默认允许 Agent 查询已启用的源。单独配置的调用身份按 `store_sources` 范围查看私有源。

各源独立维护自己的套件。添加、停用或移除来源只改变目录，不改变其他套件的成员，也不触发安装或卸载。需要共用数据库等服务时，在部署预览中检查现有环境提供的依赖。

## 已有环境与空白环境

先在应用商店选择运行环境并预览。管理台和 Agent 会核对已有部署、共享资源和已关联的容器或系统服务。无需为每个应用手工准备来源和位置，标准 GitHub 应用可以使用运行池，固定版本镜像可以使用独立内网。详细要求见[安装目标](spec/reference/store-nodes.md)。

## 显式指定站点模板

1. 选择已经审核的发行包。管理器按[项目接入约定](spec/reference/projects.md)读取固定快照。首次登记默认读取 `deploy/deployment.yaml`，已登记项目使用其登记的清单。应用包交给目标 OIC，主机或容器的运行配置由站点提供。已有 Kit 组合仍需按原流程完成安装和接管，不把内部成员拆成独立部署。
2. 在 `site.json` 的对应来源中增加 `official`。保留原有 `project`、`current`、`revisions` 及其他字段。例如，核对过的 `ra-src` 可设置 `sources.ra-src.official = "ra"`。已有的 `ois-src` 和 `devops-src` 同理分别标为 `ois` 和 `devops`。无需修改运行中的容器或重新发布。自定义项目名和来源名可以任意取，GitHub 网页导入的项目不能自行声明官方身份。未知标识不进入目录。
3. 为目标环境配置属于该项目的空闲位置、运行适配、探针和默认依赖绑定。站点首次配置数据库可使用 [PostgreSQL 和 Redis 模板](data-services.md)。确认位置未标记为 `adopt_only`，环境在线且未被接管。已有部署请沿用原位置。仅有宿主机进程、镜像、GitHub 地址或通用空闲资源无法直接运行一个未知配置的服务。
4. 操作者需要对应的来源、项目、环境、部署范围，以及 `discover`、`status`、`preflight`、`get_operation`、`build`、`deploy` 和 `publish` 权限与发布审批权。首次登记还需 `save_project` 权限与审批权。启动已有服务复用 `change_runtime` 的 `start` 意图和审批流程。需要单独核准制品摘要的项目仍按常规方式构建和安装。
5. 在管理台刷新，按[添加应用 → 从模板选择](console.md#添加应用)核对结果。对外开放端口或域名需另外配置和授权。特别是公网入口服务，须先确认监听地址、证书与现有线路互不冲突。

## 一键部署 OI Registry 和 Loom Chat

站点准备一次后，在「应用商店 → 应用」选择目标环境，筛选「可拉起」，点击「一键拉起」并确认。首次发布自动登记项目、核对固定版本、安装到现有 OIC、启动实例、通过 OIS 实调查询。完成后可在「已接入」查看部署，进入应用详情管理启停与检查。没有准备发布位置、权限或发行包的站点仍显示接入条件。

以下步骤用于准备首发模板。已有部署可接入[主干 CI 的服务整包](update-sources.md#layouts)，后续在 DevOps 检查并确认更新。Chat 主服务保留 HTTP 服务、消息适配器和数据库连接配置，Registry 服务沿用站点的索引与发布授权。普通设备安装包仍走[分发流程](registry.md#setup)。

### 准备发行包和运行位置

以下命令在安装了管理器的机器上执行，示例使用同一台已连入 OIS 的 Linux OIC。站点提供已批准的 OI 平台发行包中 `apps/registry` 目录、固定提交的 `loom-chat` 源码、Python 3.10 以上和可访问的 OIS。分别用真实发布版本、OIC 的 Host 和通道标识替换示例值。使用自签站点 CA 时传 `--ca-file`，仅回环测试可用 HTTP。

### 副本与更新

先准备支持 `oic app create` 和 `oic app rollout` 的 OIC。首次发布创建一个逻辑实例，默认启动一个 Worker。Chat 和使用 PostgreSQL 的 Registry 默认允许扩到三个，用 `--max-replicas` 设置站点上限。管理台的「运行副本 → 扩缩容」和 Agent 的 `options(intent="scale")` 可调整数量和滚动预算。普通更新会核对目标包摘要和实例修订，保留原授权、对外身份与固定监听地址。多个 Worker 仍共用一个 OIC 进程和宿主。

Registry 多副本须准备单独的 PostgreSQL 库。将连接串放入仅 OIC 账号可读的绝对路径文件，放在数据、源码、制品和回执目录之外。Registry 账号需要创建和使用 `loom_registry` schema 的权限。文件索引模式只允许单副本。

已有站点首次迁移应安排维护窗口，先保存站点配置、安装回执、发行包和业务库备份。

- 旧 Registry 停写后备份 `releases.json`，按原配置停止并下线旧实例。用新包执行 `runtime/oiapp-registry migrate --source "$SOURCE" --index "$INDEX" --postgres-dsn-file "$DSN_FILE"`，分别传原来源、冻结索引绝对路径和专用连接文件。核对迁移结果后使用新目录和新配置登记，验证历史查询、下载、授权后再恢复写入。新写入产生后不能用旧索引回滚。
- 原先独占端口的 Chat 要先停旧实例，再让 OIC 接管监听端口。以后更新不再需要这一步。旧 SQLite 站点还需按下文迁移数据库。
- 由原持有者按原回执管理实例，不能手工清理回执绕过校验。在临时站点运行 [端到端验收](../tests/oic_rollout_e2e.py) 前，先按脚本说明准备独立数据库和事件总线。

### 多副本验收记录

在 Windows 临时站点用真实 OIS、OIC、PostgreSQL 和 Redis 运行上述脚本。DevOps 依次从一份扩到三份、更换包、回滚、重启、重复提交同一操作、缩至两份，最后停启和下线。更换包时更新测试构建标记，检查包摘要变化。在线阶段通过 OIS 持续请求，Registry 成功 259 次，Chat 成功 201 次，没有请求失败。Chat 保留原群历史和固定端口。

分别在各仓库验证 Worker 故障。Chat 运行新代码、回退及拒绝坏包期间读取成功 186 次。杀掉接收者后，未确认事件重新投递，旧代确认被拒，接手进程可以确认。Registry 正常滚动期间 390 次请求成功。额外强杀正在处理请求的 Registry 进程时，144 次成功，1 次返回 `CALL_RESULT_UNKNOWN`。OIC 补足进程，调用方仍须先核实该次结果。不能从日常滚动通过推断强杀任意进程也能保留在途请求。

### Chat 前置条件

- 在 OIC 服务实际调用的 Python 环境中执行 `python3 -m pip install -r /opt/src/loom-chat/requirements.txt`，安装 psycopg 3 和 redis-py。Windows 使用 `python`。核对 OIC 的 PATH，OIC 安装应用包时不会自动安装依赖。
- 为 Chat 创建独立 PostgreSQL 数据库，授予 Chat 角色在该库建表和读写权限。使用直连或会话池，视图锁和发布锁需要固定连接。聊天记录、补读位置和待发布事件都保存在这里。与 DevOps 管理库和 RA 数据库分开备份。
- 由站点准备两个私密文件，每个文件各一行。一个保存 Chat 的 `postgresql://` URL，另一个保存同一部署 RA、OI 事件总线的 `redis://` 或 `rediss://` URL。核对 Redis 库号和流名，`--redis-stream` 与该总线的 `LOOM_REDIS_STREAM` 一致。Redis 流只传 `event_id`，正文和权限以 Chat 数据库为准。
- 在 OIS 启用 Core，配置 OIS 自己的 PostgreSQL 库和同一 Redis。发布 `message_received` 需要 Core 受理事件。仅能调用查询接口的 OIS 无法确认事件，适配器会保留原补读位置并重试。
- 令牌及连接文件使用不同的绝对路径，放在源码、发行目录、数据目录和安装回执之外。文件仅供 OIC 账号读取，Linux 可用 0600，管理器需能检查文件属性。OIC 配置中的 `token_file`、`database_url_file` 和 `redis_url_file` 仅保存路径。不要把连接串写进配置、清单或命令行。

```bash
common=(--environment lab --host lab --channel lab --ois https://ois.example.org
        --oic /opt/ops/oic --config /opt/ops/oic.yaml --user ops
        --receipt-dir /srv/devops/state/receipts)
python3 -B -m providers.official_apps registry "${common[@]}" \
  --out /opt/catalog/registry-v1 --revision v1 --payload /opt/oi/apps/registry \
  --postgres-dsn-file /opt/ops/private/registry.postgres.url --max-replicas 3 \
  --data-dir /opt/ops/state/registry --publisher team --artifact-origin http://127.0.0.1:8851
python3 -B -m providers.official_apps chat "${common[@]}" \
  --out /opt/catalog/chat-v1 --revision v1 --payload /opt/src/loom-chat \
  --data-dir /opt/ops/state/chat --chat-token-file /opt/ops/private/chat.token \
  --database-url-file /opt/ops/private/chat.postgres.url \
  --redis-url-file /opt/ops/private/events.redis.url --redis-stream loom:lab:events \
  --issuer lab --subject one --port 7841
```

- 管理器保管来源快照、安装回执和站点配置。每次生成使用新目录，保持发行文件不可写。若管理器和 OIC 使用不同账号，给 OIC 用户只读遍历输出目录、读取 `source/package` 和执行 Registry 二进制的权限。管理器以指定的非 root 用户运行本机 CLI。Windows 和同账户启动时省略 `--user`。
- 业务数据目录归 OIC 用户且仅其可写。Chat 的独立令牌文件夹需事先创建，文件不存在时生成随机令牌。适配器、回环 HTTP 服务和 Redis 发布与接收线程随同一实例启停，发布 11 个操作和 `message_received` 事件。一个实例固定绑定一个 Actor。Chat 的 `--data-dir` 仅用于检查遗留文件，管理器需能列出目录。目录备份与恢复会返回 `external_backup_required`。请用 PostgreSQL 工具备份和恢复 Chat 库。
- Registry 始终提供 6 个查询操作。仅在同时指定发布者和可访问的制品源时额外为同一实例生成独立写授权，用于发布包和组合。可调用的动作仍受清单的 `exports.actions` 限制。上例使用同机 [DevOps 制品服务](iteration.md) 的回环端口，跨机交付需选择目标设备可访问的受信 HTTPS 地址。上例索引持久化在专用 PostgreSQL 库。文件模式的索引保存在 `releases.json`。目录启动不自动发布项目，也不授予设备安装权。

### 迁移旧 Chat 实例

1. 保持原站点配置，停写并下线旧实例。确认没有其他进程再写入，备份原 `--data-dir` 及站点配置。下线会移除与旧配置绑定的 OIC 安装回执并保留原数据目录。
2. 在 Chat 源码目录，用受保护的环境变量 `LOOM_DATABASE_URL` 指向空的 Chat 库，在停机状态导入两个旧库。

   ```sh
   python3 -B migrate.py --chat /opt/ops/state/chat/chat.sqlite \
     --coverage /opt/ops/state/chat/coverage.sqlite
   ```

3. 核对导入结果、消息数和补读位置，再把原库及其 WAL、SHM 和日志文件一起归档到数据目录之外。生成、发布和启动会在发现遗留文件时返回 `chat_migration_required`。请沿用原数据目录、项目、实例标识、身份与授权，按上文生成新版本。旧配置仅可用于停机和下线。
4. 上线后核对历史消息及新消息投递。新写入只保存在 PostgreSQL，恢复旧版本前须先核对切换后新增的数据。

### 接入站点

1. 核对各 `ois.patch.json` 的 `instance_grants`，按通道、实例和调用身份逐项合并到 OIS 配置，避免重复。OIS 的每个进程都需单独配置相同的凭据引用和对应的非空值。管理器仅需查询身份 `LOOM_REGISTRY_SERVICE` 和绑定身份 `LOOM_CHAT_SERVICE`。发布身份 `LOOM_REGISTRY_PUBLISH` 独立保管。凭据值不写入清单和管理台。Chat 的本地令牌与 OIS 身份分开。
2. 备份站点后合并各自 `site.patch.json` 中的 `sources` 与相应环境的 `slots` 条目，不替换其他条目。仅给预期操作者增加项目和来源的可见范围，按上节授权发布。模板固定目标 Host、通道、包、单一实例和数据目录，不能自动接管外部同名实例。官方包不依赖 Registry 引导自身。
3. 确认发布后查看 OIS 的 `registry.search_packages` 和 `chat.list_scopes`。DevOps 先核对 OIC 的来源摘要、实例归属、就绪和登记，Chat 还需通过本机 `/health` 确认 Redis 发布和接收线程就绪，再通过授权身份实调并校验响应。服务下线保留数据、回执按实例生命周期管理。数据迁移须单独审核，操作前先停写并备份。

设置 `LOOM_OI_BIN` 指向含 OIS、OIC 和 `apps/registry` 的发行目录，`LOOM_CHAT_SRC` 指向 Chat 仓库，`LOOM_DEVOPS_DATABASE_URL` 使用隔离的管理库，`LOOM_TEST_DATABASE_URL` 指向允许建库的测试 PostgreSQL，`LOOM_REDIS_URL` 指向测试 Redis。运行 `python -B tests/official_apps_e2e.py`。测试使用独立临时数据库和随机流，验证首次发布、重复确认、Registry 发布权限隔离、Chat 收发、Redis 事件引用、重启、卸载和数据保留。

## 关联由站点独立维护的服务

数据库、网关、OIC 等基础服务可能早已运行，甚至是管理器本身的依赖。管理员可以在环境下显式登记只读关联，供指定操作者在「已接入」查看。以下为站点配置增量示例，实际修改时保留原有配置。

```json
{
  "environments": {
    "lab": {
      "catalog_links": {
        "primary-db": {"official": "postgres", "name": "业务数据库", "container": "lab-postgres"},
        "ops": {"official": "oic", "name": "运维主机", "unit": "lab-ops.service"}
      }
    }
  },
  "grants": {"operator": {"catalog_links": ["lab"]}}
}
```

每个关联仅指定一个本机 Docker 容器名或 systemd 服务名。操作者需要对应环境的访问权，以及 `discover`、`status` 和该环境的 `catalog_links` 权限。目录只返回标识、产品、环境和展示名。打开目录时按环境调用 `official_status`，只查已登记目标。显示「运行中」表明进程在运行，业务可用性还需专用探针确认。查询失败显示「待核实」。关联不会建立发布来源、占用部署位置或取得启停权限。主机上未登记的其他服务不进入目录。

## 请求与回执

通过条目详情选择「预览安装」时，管理台和 Agent 使用 `inspect(view="store")`、`options(intent="install", item="loom/chat", environment=…)` 及通用预览、提交和查询流程。站点按完整条目标识和目标环境选用已授权的来源与位置。安装任务由管理器推进，原操作可从「安装记录」恢复查看。只同步软件源不会触发这个流程。

以下是官方应用卡片上「仅登记」「一键拉起」等单项快捷操作的判断与回执。

`discover(include_choices=true)` 返回已授权来源的 `official` 与 `can_launch`。浏览器结合可见项目、现有实例、当前环境空位和可用版本决定按钮。来源路径、构建命令、密钥和持久目录都不进入目录。

- 管理台向 `/v1/call` 提交 `preview_official`，只接收 `service, project, source, revision, environment, name`。校验站点指定的当前版本、来源和位置。首次登记先生成候选项目，预览不写项目、不启动容器。计划有效期五分钟。
- `publish_official` 只接收 `plan_ref` 和 `confirm: true`。在同一事务中重新核对来源、身份和计划指纹，必要时创建项目，受理普通发布操作。若受理失败则一起回滚。多次确认同一计划只返回原操作。受理后执行失败沿用发布恢复逻辑，已登记的项目可用于诊断和重试。
- 同一环境中该项目已有实例时，目录不再创建第二份。需在其他环境运行时，从「应用 → 环境 → 关联环境」选择可用位置。确认结果不明时先按原计划号调用 `get_operation`。管理台两个操作不改变 OIApp 的 Action 列表。

## 验证

`tests/test_store_ui.py` 覆盖商店订阅、节点选择、安装进度、部分安装和升级修复预览，`tests/test_official_ui.py` 覆盖单项官方模板的桌面和手机交互，`tests/test_catalog_launch.py` 覆盖授权、并发、原子登记和实际执行器。Linux Docker 可在隔离的测试主机上执行以下联验，两个参数使用已缓存的 PostgreSQL 17 与 Redis 7 官方镜像的完整仓库摘要。

```sh
python3 -B tests/catalog_linux.py --postgres "$POSTGRES_REF" --redis "$REDIS_REF"
```

测试通过回环 HTTP 调用临时站点，使用独立的管理库、数据目录和 Docker 内网，不需要现有站点令牌。分别验证登记、上线、写入、停启、读回和下线保留数据。测试结束销毁自身容器、网络和临时数据。

<a id="chat-gateway"></a>
## 多身份 Chat 网关

RA 群聊使用单独的 `loom-chat-gateway` 包。Registry 从同一版 loom-chat 的 `oiapp/gateway` 提取清单和 worker，并带上共享依赖清单。CI 构建网关和单身份适配器两个独立制品。交付范围只含代码和依赖声明，安装包不会自动签发身份、创建第二套 Chat 或向普通 Agent 开放管理授权。

按[网关接入说明](https://github.com/wyw-ai/loom-chat/blob/main/README.md#gateway)先在 Chat HTTP 服务所在主机安装依赖，再配置同库 PG 连接、发行方、令牌文件和网关操作主体。OIS 将该实例的 `bind_actor`、`unbind_actor`、`chat_as` 和 `message_received` 只授予宿主插件专用凭据。禁止将其交给普通工具目录或前端。独立升级时保持发行方、部署和视图标识及操作主体不变。网关自己的绑定和位置随 Chat 数据库备份。验收时用两个独立身份查验互相提及、回复和断线补读，删除接入许可后确认读取遭拒。

## 更新离线目录

维护者在 DevOps 仓库中执行 `python -B catalog/sync_official.py ../loom-app-center <完整提交号>`，核对已经审阅的官方提交与打包快照。要刷新快照，在同一命令后加 `--write`，检查 `catalog/official.json` 的差异并运行回归。工具仅读取本地 Git 中该提交的目录文件，不执行软件源里的代码。此步骤只影响后续打包的默认目录，已主动同步的站点保留各自的快照。
