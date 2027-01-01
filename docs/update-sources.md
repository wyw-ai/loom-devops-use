# 为已有部署接入更新来源

## 原地接管一个 Compose 服务

一个已有服务对应一个应用、一个部署和一个 Docker 单元。代码仓库决定如何构建镜像。执行宿主保管原 Compose 项目、服务名、环境文件、挂载和网络。接管沿用部署标识与原 Release，登记成功后再单独发布。换版和重启会短暂中断这个单实例，先确认可用维护时间，备份数据和原始配置，保留原镜像并验证恢复。

在能看到原 Docker 和文件的执行宿主上操作。先更新全部管理器和执行器。下列两个步骤各自先预览，核对后重复同一命令并追加 `--apply <该步的 fingerprint>`。目标、来源、运行证据或配置变化时重新预览。

1. 已有单独观测记录或从组合拆出的独立服务直接进入第 2 步。首次登记用 `python -m manager.adoption --site <目录> --observe-compose observed.json`。文件示例如下。镜像填实际容器的完整本地镜像 ID。仅在已有证据时补充 `commit`。登记后记下返回的 `deployment`。该步骤不授予新权限。

   ```json
   {"environment":"production","application":"report","compose":"existing-stack","service":"worker","repository":"https://github.com/example/reports","image":"sha256:<64 位镜像摘要>"}
   ```

2. 准备仓库内独立的部署清单，应用标识和 Docker 单元名分别对应 `application` 和 `service`。运行 `python -m manager.adoption --site <目录> --deployment <部署标识> --manage-compose managed.json`。下例的 `host` 是已配置的 GitHub 构建池，`actor` 使用已获准的站点身份。私仓沿用已绑定的 GitHub App。另可直接用 `{"source":"已登记的来源标识"}` 绑定同一应用的受信来源。

   ```json
   {"host":"production","actor":"operator","repository":"https://github.com/example/reports","branch":"main","wait":90}
   ```

   复用现有镜像作为离线构建基础时，可加 `base_image`，其本地标签须解析为原镜像 ID，Dockerfile 只能有一条直接引用该标签的 FROM。保留这个标签和镜像。默认检查 Docker 健康状态。没有健康检查时可提供宿主回环 HTTP 探针 `url`。私有套接字服务无需公开端口。

3. 管理台或 Agent 调用 `inspect(deployment=…,updates=true)` 核对来源，按 `options → preview → apply → get_operation` 完成发布和健康检查。预览的 `strategy=in_place` 表示单实例原地替换。回滚时选原 Release，复用原卷和通信目录。镜像回滚不会撤销应用写入的数据，数据格式变更须另行验证。保留站点状态目录里的 `compose-managed`、原项目文件和各版镜像。

执行器只替换选定服务的镜像，禁止拉取、重建依赖或启动同项目其他服务。多副本、依赖绑定未被该位置承接、实例归属不明或原配置漂移时停止接管。独立的 Compose 服务可逐个接入。

接管和换版前，执行器检查 Compose 渲染结果中的 `network_mode`、`pid`、`ipc` 和 `uts`。当目标通过 `service:` 引用其他服务的命名空间，或被其他服务以此方式引用时，单服务操作会返回 `topology_changed`。保留原项目对这组服务的统一管理。其他服务之间的引用不影响独立服务。

单实例换版失败默认尝试恢复前一镜像，结果未知时先查原操作和容器状态。

## 原地拆分已有 Compose 组合

在执行器用 `python -m manager.adoption --site <目录> --deployment <原部署> --compose-group <映射.json>` 只读核对实际容器。
映射的 `services` 包含组合全部服务名。逐项填运行镜像 ID `image`、仓库 `repository` 和有证据的完整 `commit`。用 `needs` 引用同组服务，用 `peer` 指明共享网络的所有者。已有数据服务在顶层 `resources` 登记名称与能力，服务的 `resources` 数组引用名称，不分配新库。只读挂载源码需提供 `source_files` 和对应的 `file_sha256`。没有健康检查的 OIC 需通过 `probe_slot` 和 `probe_unit` 引用原本机控制通道。

确认所有管理器、执行器和固定宿主都支持此格式，备份并复查依赖后追加 `--apply <fingerprint>`。重新采样必须与预览一致。项目、部署、来源和依赖在同一事务登记，旧组合保留历史。原容器、挂载和网络保持原样。当前镜像及 Git 提交用于追溯，单独的容器身份记录不能证明有无中断发布和回滚能力。未建立替换副本和恢复路径前，系统会阻止重建、直接发布及停机。

拆分后，`healthcheck` 只采集原服务的实时证据，同时刷新健康状态与接管核对记录。它不会重建容器、改路由或自动回滚。容器不在或明确未就绪时报告不健康，实例身份有变或不能取证时报告未知。通过检查也不会解除原有发布限制。

对仅提供健康检查的原生适配器，在站点运行位置的对应 `native` 单元显式设置 `probe_only: true`。已有 `adopt_only` 位置若原生单元只登记了 `kind=binary`、`source=offline`、`version=snapshot` 的观测快照，也按仅探测处理。管理台和 Agent 仍可查看实际健康，发布、重启、回滚需先配好完整运行配方并核准恢复方案。不要靠修改版本占位值打开操作。

下述同版本容器复核也适用于单独登记在站点中的观测部署。批准结果与原位置配置绑定，变更原始配置会让旧批准失效。站点文件和原始交接记录保持不变。升级后由执行器正常续验或主动健康检查补全容器身份，商店安装预览核对归属时无需手动配置第二个来源。

如果由原编排系统重建了同版本容器，先核实更换经过。在有权限的执行宿主上运行以下预览，核对该部署、Compose 项目与服务、容器 ID、镜像摘要、配置摘要、端口、数据挂载、网络和共享网络的所有者。原身份摘要无法单独证明新实例的配置安全。必须将当前配置同可信部署文件和宿主实际路径逐项比对。

```sh
python -m manager.adoption --site "$STATE" --deployment "$DEPLOYMENT" --review-container
```

仅在逐项确认后重复该命令，追加 `--apply "$FINGERPRINT"`。提交会再次采样，只接受同一部署同一 Release、镜像和登记的只读文件未变且已就绪的唯一实例。指纹或依赖变化需重新核对。此步骤保留原交接记录和审核历史，不修改健康结果。再用 `healthcheck(deployment=…, incident=…)` 核实并关闭对应告警。实际换版或源文件改变必须另行核准新版本，不能靠重新确认容器消除差异。

管理员先核对应用、运行 Release、已授权来源和回滚所需的旧快照。仅需查看或更新时，直接用[八个 Action 中的来源检查流程](spec/reference/actions.md#updates)。检查只刷新候选，CI 不直接上线。

<a id="github-use"></a>

## 给现有部署配置独立更新权限

### 从左下角设置绑定

新装与升级的 Manager 默认提供[设置 → GitHub App 绑定](console.md#在设置中绑定-github-app)。个人和各组织分别授权，安装范围在 GitHub 管理。添加应用时粘贴地址即可检查，私仓读取可验证默认分支提交，检查不登记应用或触发部署。

- Manager 首次使用时按需启动随包提供的 github-use 子进程。只监听临时回环端口，不向子进程传递站点令牌或数据库连接串。系统需要 OpenSSL 命令。升级不改变现有个人登录、安装授权、构建方式、部署池或更新来源。
- 使用对外管理台的准确 HTTPS 地址。本机也可用回环地址。入口须保留 Host、Origin 和会话头，并允许 `GET /github/callback`，不记录回调查询参数。旧版固定入口也需要更新白名单。随包的入口可将此请求内部改写为 `/` 并去掉查询参数，保留浏览器地址，禁止外部跳转。登录交接期间使用同一浏览器。
- 共享站点目录下的 `github-app-<站点 UUID>` 跨版本保留。所有 Manager 必须以相同权限访问同一私有目录，并支持原子更名、文件锁与 SQLite 事务。将该目录纳入加密备份，禁止挂载给构建或业务容器。更换域名时需处理原 GitHub App 回调地址，系统不会自动把已有授权迁给新域名。
- 新增授权分别保存在该目录的 `apps/<id>/registration/` 和 `apps/<id>/installation.sqlite3`。原有 `registration/`、`installation.sqlite3` 和 `manager/` 密钥原位保留。若注册中断后留下 `registering-<hash>/` 或旧版 `registering/`，先核对 GitHub 应用与本地密钥。升级前未完成的授权应在升级后重新发起，已有注册请从原记录继续。
- 内置管理台操作员和具备管理及审批权限的站点管理员可以绑定。Agent 使用内置授权读取私仓时，站点需明确授予相应身份[读取权限](spec/reference/projects.md#github-access)，并单独核准应用和环境范围。已有 `LOOM_GITHUB_BINDINGS_FILE` 的 `web_app` 优先，仍使用指定服务与管理员、读者名单。独立主机或无法共享本地文件系统的部署可使用[独立 github-use 服务](https://github.com/wyw-ai/loom-oi-apps/blob/main/apps/github-use/REGISTER.md#外接独立-broker)。
- 原有安装继续生效，保留原仓库范围。主动重新授权后跟随 GitHub 安装范围。新增授权独立保存，断开一项不影响其他授权。默认只读仓库内容和元数据。读取工作流工件还需 Actions 读取权限。独立宿主的 `github_service` 保留显式映射。

### 个人登录和独立向导

公开源码可以匿名取件。若希望操作者使用自己的 GitHub 登录读取私仓，可在 RA 或管理台连接个人账号。为该操作者在 `LOOM_GITHUB_BINDINGS_FILE` 的 `actors` 映射中绑定同一 github-use 主体。由 RA 管理身份时 DevOps 只拿该主体的 `fetch_key_file`。只有需要管理台发起设备登录时，才给独立个人账号配置可交互密钥和 `interactive: true`。共享管理员身份不得共用私人登录。退出会停止用该身份获取新的私有快照。已经固定的版本由部署权限控制。

**只需一次性准备安装包**时，在受信的工作站上设置上述文件路径，再执行 `python -B -m host.github_kit --actor 操作者标识 --out 新目录`。可用 `--commit` 指定期望的 main 提交。命令仅取回并核对清单、宿主包和设备 Bundle，返回两份摘要。独立安装身份可改用 `--service site-release`。只交付已确认的包和摘要，保留 [宿主预检和接管](host-management.md) 的明确授权、恢复演练与健康门槛。安装包不会带走工作站授权。

**需要在个人退出后维护私有部署**时，由仓库管理员在受信主机使用 [github-use 授权向导](https://github.com/wyw-ai/loom-oi-apps/blob/main/apps/github-use/REGISTER.md)。仅更新 DevOps 时选择 `loom-devops-use` 一个仓库即可。若由宿主编译 RA、OIS 或 OIC，再为相应仓库和 `loom-core` 授予内容读取权限。需要读取原生 Actions 工作流产物时才开启 Actions 读取。已有受信 CI 签收通道可继续使用。

在独立宿主运行受信的 github-use 服务，将导入进程的 `LOOM_GITHUB_BINDINGS_FILE` 指向向导保存的 `bindings.json`。安装使用组织认可的私有目录，管理器、模型、工作区和构建容器均不持有 App 私钥。下例是管理员配置的 `upstream`，不能由 Agent 提交。

```json
{
  "kind": "github_release", "manager": true,
  "repository": "https://github.com/wyw-ai/loom-devops-use",
  "artifact": "manager.zip", "ref": "main",
  "github_service": "site-release", "build_provider": "devops"
}
```

独立宿主先解析提交，再从同一提交取件。设置 `github_service` 时默认由 DevOps 构建。管理器按受限文件清单生成确定性包，宿主不执行仓库里的脚本。RA、OIS 和 OIC 使用固定的 Core 提交、已有发布模板与离线工具链，管理员应提供预装依赖缓存且锁定镜像摘要的 `LOOM_RA_BUILDER_IMAGE` 或 `LOOM_OIS_BUILDER_IMAGE`。受信隔离环境下 OIS 和 OIC 还可以使用绝对路径 `LOOM_TRUSTED_OIS_GO` 和 `LOOM_GO_MODULE_CACHE`。其他官方目标继续走各自已配置的制品来源。

选择 `github_actions` 时，官方宿主取同提交的 Release 和来源证明。普通应用用[指定工作流与工件](spec/reference/projects.md#github)。后台任务返回 `github_build_pending` 时稍后再检查，使用同一来源键，重复检查复用在途工作。构建完成仅登记候选。缺失授权、配方、依赖、证明或上游版本变化时不能切换到个人账号或旧版本。执行升级仍需预览、确认与健康复核。

<a id="server-ci"></a>

### 复用站点 GitHub App 下载正式包

已有站点可以在可信宿主的 `github_release` 来源中同时设置 `github_service="site-installation"`、`site_actor`（有权读取本站 GitHub App 的已登记身份）和 `build_provider="github_actions"`。这三个值由运维方写入来源配置，Agent 只需检查更新并等待取件结果。无需复制个人凭据。保持原有公开来源配置时，仍可匿名取件。

宿主按仓库地址匹配安装授权，解析 main，再按该提交读取允许的 Release 制品与来源证明。授权撤销、仓库未匹配、摘要不一致时停止更新并保留当前版本。此路径只读取正式包，不向构建任务提供安装身份。外部 github-use 仍按原有服务名匹配。

## 接入主干 CI

官方服务只从 `main` 交付。推送后由各仓的 `.github/workflows/server-build.yml` 构建，也可选定 `main` 手动触发。一个仓库可以交付多个可独立更新的应用。每份 Linux amd64 制品附单独的 `source.json` 和 `SHA256SUMS`，记录仓库、提交、制品名、平台、依赖提交、长度和摘要。

| 仓库 | 应用与制品 | 导入方式 |
| --- | --- | --- |
| `wyw-ai/loom-devops-use` | 管理器 `manager.zip` | 宿主暂存 |
| `wyw-ai/loom-devops-use` | 管理台入口 `entry-server.zip`、公网探针 `probe-server.zip` | 分别导入镜像构建目录 |
| `wyw-ai/loom-remote-agent` | RA `loom-harness` | 替换模板内二进制 |
| `wyw-ai/loom-oi` | OIS `ois` | 替换模板内二进制 |
| `wyw-ai/loom-oi` | OIC `oic` | 仓库直编或从同一 GitHub Release 单独取客户端，替换模板内二进制 |
| `wyw-ai/loom-oi` | Registry 服务 `registry-server.zip` | OIApp 服务整包 |
| `wyw-ai/loom-chat` | Chat 主服务 `chat-server.zip` | OIApp 服务整包 |

本仓的[构建工作流](../.github/workflows/server-build.yml)在同一次运行中依次交付三个制品，另将管理器发布为 GitHub Release。可见性取决于仓库权限。构建成功、站点签收、Release 可读和部署上线分别核实。服务端制品与[供设备安装的 OIApp 和 Bundle](registry.md#setup)分开管理。

同一提交提供多个二进制时，按已登记的仓库和制品名选择来源记录。`wyw-ai/loom-oi` 的 `ois` 对应 `source.json` 和 `SHA256SUMS`，`oic` 对应 `oic-source.json` 和 `oic-SHA256SUMS`。公开取件和安装授权取件均验证对应记录中的提交、制品名、大小及摘要，缺件时停止。OIC 按设备保留通道、配置、工作区和包状态。更新单写设备前先排空任务并确认回退条件。

### 配置站点签收

1. 在[现有 HTTPS 上传接收端](registry.md#setup)部署配套的 [ingest.py](../catalog/ingest.py) 和 [server_receipts.py](../catalog/server_receipts.py)。接收策略的 `audience` 为 `https://<主机名>/registry/v1/upload`。在 `servers["组织/仓库"]` 填真实仓库 `id`、`visibility`、获准的 `artifacts` 和 `refs`。下例仅展示单个仓库的规则，需替换示例 ID 和可见性。即使只收一种制品，也要填写不重复的字符串列表。

   ```json
   {
     "id": 123456,
     "visibility": "public",
     "artifacts": ["manager.zip", "entry-server.zip", "probe-server.zip"],
     "refs": {"refs/heads/main": "follow"}
   }
   ```

2. 只有明确长期信任该仓主干时才用 `follow`，单次验收可换成核准的 40 位提交。迁移已有接收策略时将单个 `artifact` 改为 `artifacts` 列表，去掉开发分支授权，保留旧回执与回滚制品。同步更新并重载接收端及导入器。
3. 在 GitHub 仓库变量中设 `LOOM_SERVER_HOST` 为纯主机名，`LOOM_SERVER_DELIVERY=true`。交付任务使用短时 OIDC 身份，无需站点登录、SSH 或发布凭据。
4. 接收端核验仓库、事件、GitHub 托管运行器、工作流、分支、提交和获准制品，再校验长度与 SHA-256。单份文件上限 128 MiB。每个制品独立写入 `<spool>/servers/<run_id>/receipt-<run_attempt>-<artifact>.json`，同目录按摘要存放文件。重送同一份回执必须内容一致。一次运行若只送达部分制品，只能核实已有回执的部分。

## 让管理器检查候选

网页登记的[公开 GitHub 源码](spec/reference/projects.md#github-网页接入)由管理器按默认分支刷新，保留原项目类型、端口和清单约束。下列其他自动检查方式需要另行配置站点导入器。仅更新管理器程序包不会安装此服务。

在 Linux 站点用 systemd 向 [host.feeds](../host/feeds.py) 传入一个监听中的 Unix 套接字，限制连接权限，在 `site.json` 顶层设置同一路径的 `source_socket`。从配套源码根目录执行的服务命令为 `python3 -B -m host.feeds --site /srv/ops/site --home /srv/ops`。替换成该站点的绝对路径，配置同一管理库的 `LOOM_DEVOPS_DATABASE_URL`。导入器需要写站点配置和候选目录，管理器和执行器应能访问相同路径。凭据、内部路径和收件配置留在站点，公开的 `label`、`location` 只填可展示的信息。

以下仅示例已有管理器来源的 `sources.<来源键>.upstream`，保留原有 `project`、`revisions`、`current` 等字段。

```json
{
  "kind": "github_release",
  "repository": "https://github.com/wyw-ai/loom-devops-use",
  "ref": "main",
  "artifact": "manager.zip",
  "inbox": "/srv/ops/spool/servers",
  "manager": true
}
```

| 方式 | 核对范围 |
| --- | --- |
| OIDC 收件箱 | 上例的 `inbox` 指向接收端的 `<spool>/servers`。按仓库、分支、制品和可选 `pin` 筛选，取运行序号和重试序号最大的回执。同分支拒绝旧序号覆盖。未收到新构建时只能说明已签收的最新候选 |
| 公开 GitHub Release | 去掉上例的 `inbox` 或显式设 `transport="github_release"` 才走网络。无自动降级。仅支持公开仓库，核对分支头提交、可选 `pin`、正式标签 `loom-ci-<完整提交>`、`source.json` 与指定资产的长度和摘要。本仓仅主分支自动发布这种 Release |
| 工作区 | `kind="workspace"`，`workspace` 为批准的绝对目录，按需用 `relative` 限定子目录。导入前后复核内容，把独立快照放在 `<home>/updates`。目录中不要混入凭据、状态或导入器的输出 |
| 固定镜像 | `kind="image"`，`location` 填镜像名，`ref` 填已批准的来源修订。该快照清单只能有一个 `registry` 或 `offline` 镜像制品。站点 `pins["镜像名:标签"]` 固定本地镜像 ID，构建时再次核对。检查不会遍历远端标签或自动拉取新镜像 |
| 手工快照 | 仅人工导入时设 `kind="manual"`。缺少 `upstream` 表示未绑定。保留原有快照和 Release，不能推断上游版本 |

<a id="layouts"></a>

### 从制品装配候选

接收策略可以认可多个制品，每个应用的 `upstream.artifact` 只选一个。站点决定目标环境、部署清单、端口、挂载、数据目录和授权。新快照保留这些约束，发布时分别核对交付包、部署快照和运行单元的摘要。

| 方式 | 适用范围 |
| --- | --- |
| `manager=true` | 限 `devops` 或 `devops-manager` 项目的 `manager.zip`。由宿主专用暂存，另受 32 MiB 和依赖兼容检查约束 |
| 单文件 | RA、OIS 和 OIC 省略 `manager`，用 `template` 指定核准的模板修订，`replace` 指定模板内已有文件的相对路径，文件名必须与 `artifact` 一致 |
| `layout="tree"` | 将 ZIP 内的文件装配到站点模板。入口包提供 [`image/`](../services/entry/image/)，探针包提供 [`site/`](../services/probe/site/)。入口镜像使用容器内固定的 `/run/loom/manager.sock`、`/run/loom/registry.sock`，由站点挂载并配置域名和路由 |
| `layout="oiapp"` | 导入站点运行的 OIApp 服务整包。Chat 主服务包括 HTTP 服务和适配器，Registry 服务需保留已批准的发布操作。运行配置、索引和数据库归站点，沿用[首发时的实例与授权](official-services.md#一键部署-oi-registry-和-loom-chat) |

两种 ZIP 都要设置 `ref="main"`、`template`（已核准的快照修订）和 `artifact`。清单固定为模板中的 `deploy/deployment.yaml`。ZIP 只接受普通文件，最多 4096 项，解包后总计不超过 256 MiB。

- `tree` 的 `context` 必须匹配项目镜像的构建目录，例如 `image` 或 `site`。压缩包的路径保留该目录前缀，导入时整体替换这个目录。
- `oiapp` 需指定对应的 `unit`、`package` 和独立绝对目录 `store`。例如 Registry 的前两项均为 `registry`，Chat 的两项分别为 `chat`、`loom-chat`。该目录由导入器写，运行账号只读，使用 systemd 时按需加入 `ReadWritePaths`。包根必须有匹配的 `app.yaml`。可用 `exports` 锁定允许导出的完整动作列表。导入器重算包目录摘要，在同一次站点写入中登记快照和匹配位置的可用版本，保留旧版本地址。检查阶段不启动实例。

### 为 OIApp 服务补充运行依赖

官方服务包需要额外的运行库时，管理员可在站点的 `upstream` 增加以下可选字段，仅适用于 `layout="oiapp"`。

```json
{
  "runtime_layer": {
    "path": "/srv/ops/runtime/python-linux-202612",
    "digest": "<经审核的 64 位小写目录摘要>"
  }
}
```

将已审核的依赖放在独立于 `store` 的只读绝对目录，用 `sdk.manifest.snapshot(Path(path))` 计算摘要。导入器校验官方包的 `app.yaml` 后，再从指定目录复制文件并校验副本。依赖层与官方包的顶层名称不能重叠，忽略大小写。两者合计最多 4096 个文件、256 MiB。目录变化、摘要不符、链接或特殊文件均拒绝导入。CI 和 Agent 不能指定层路径。

来源 SHA-256 沿用官方 ZIP 的摘要。运行版本取合并后包目录的指纹，候选修订带有组合快照后缀。替换依赖时提供新目录和新摘要，沿用原有发布、回滚流程。使用 OIDC 收件箱时，更新层后需要新的交付序号。

## 验证与恢复

授权操作者查询目标部署、执行 `check_updates` 并访问运行和候选两方来源。需要限定单次构建时，可在非本机调用者的授权中用 `updates_only[部署标识]` 绑定 `repository`、`commit`、`sha256`。它只允许向指定运行部署发布当前已核验的不同修订，参数仅限部署与修订，不额外授予发布权。

1. **检查。** 在[管理台](console.md#版本从哪里来)选定应用、环境和部署，或按 [Agent 契约](spec/reference/actions.md#updates)调用 `inspect(deployment=…,updates=true)`。核对当前 Release、来源、制品名、候选提交和摘要。遇到 `diverged` 先核对是否有意换源，遇到 `unavailable` 核查回执、套接字、授权与在途操作。检查不发布，已一致则跳过。
2. **预览并发布。** 从 `options(intent="update",deployment=…)` 取得方案，使用检查所得的 `candidate` 作为 `revision` 预览。复核影响范围、备份和可回滚版本。授权确认后提交，断线凭原操作号查 `get_operation`。管理器使用[原部署自更新](self-host.md)。
3. **验证。** 操作结束后回读部署，核对实际版本、出处、各副本健康与业务探针。按应用分别报告结果，不将其他制品的成功当作本次更新成功。服务更新不授予设备升级权限。
4. **回滚。** 选择同一部署曾成功且仍获准的 Release，按 `rollback` 重新预览、确认并验证。保留当前数据，数据库恢复需单独批准。备份时保留站点配置、管理库、旧快照、运行包和自更新程序包。

<a id="data-contract"></a>
## 持久数据的兼容审核

Chat 和 Registry 的服务构建从完整提交历史计算数据格式相关文件最后一次修改的提交号，放在签收清单的 `dependencies.data-contract`。它用于检测受监控文件的变化，不能证明任意两份软件都兼容。新增存储逻辑时同步维护 CI 监控范围。

管理员核对备份、读写格式与回滚路径后，在有 `data` 的部署位置设置 `data_contract`。填写固定的来源键 `source`、GitHub 仓库网址 `repository`、制品名 `artifact` 和已审核的 40 位提交号 `revision`。首次迁移可用 `reviewed` 单独登记经核对的原修订号与 64 位快照摘要的映射，保留回滚能力。

新旧两端各自须匹配已审核快照，或匹配该来源、仓库、制品和数据契约的已签收 main 构建。配置后优先于 `compatible`。若返回 `migration_review_required`，先核对变化与恢复方案，按需要单独安排迁移。普通更新无权更改审核记录。

<a id="existing"></a>
## 核对已有部署

管理台、`inspect` 和更新预览共用同一份运行核对结果。未核对的旧登记不证明实机状态。已核对的部署会提供 `consistency`、单元差异、来源和阻塞原因。缺少回执、状态不一致、核对超过 15 分钟或版本与配置已变化时先重新核实。不要把单元总数当成应用副本数。

在有对应 Docker 或 OIC 访问权限的执行宿主上，使用执行器同一版本、站点目录与数据库配置。先备份管理库与配置，确认原包和业务数据有恢复路径。下列命令默认只输出核对结果。

```sh
python -m manager.adoption --site "$STATE" --deployment "$DEPLOYMENT"
```

审核后在同一条命令末尾追加 `--apply "$FINGERPRINT"`。提交时会重新采样并在写锁内比较登记状态。普通核对只记回执，保留差异。可用 `--refresh` 直接刷新已登记且身份未变的回执。需要纠正指向时加 `--release-id` 指定历史 Release，要求来源、清单、拓扑、数据绑定和运行制品均有证据。执行器在实际变更前再次核对。

独立本地 OIC 离线包可以使用 `--separate unit1 unit2` 预览接管。只选择有就绪回执、能核验回退制品、无声明依赖及共享绑定的独立单元。检查应用标识和剩余单元后，重复完整命令并追加 `--apply "$FINGERPRINT"`。该操作只登记管理关系，沿用原 OIC 实例和配置，原组合冻结并保留历史。所有 Manager 和 Executor 都要先升级到支持该记录的版本。旧版本无法识别分拆记录，回退管理程序前需先在隔离环境验证管理库及配置的配套恢复。

来源建议按项目、清单和不可变制品证据匹配。即使历史记录带有 GitHub 地址，也需有经验证的更新来源。缺少证据或存在多个候选时，先核实具体来源再预览变更。接管、绑定、发布各自独立，任何一步都不能替代下一步的核验。

集群中的执行器空闲时会按环境绑定复核已接管的运行实例。每个执行器一次最多复核一份，跳过已冻结的组合和归属变动的实例。复核失败不会延长有效期。接管后暂不支持单独停机，因为停机后无法继续核验运行身份。

若已接管的本地包登记了 GitHub 仓库与提交，且调用身份有站点 GitHub App 读取权限，检查更新还会核对该提交与默认分支的 HEAD。结果见 `repository_check`。仅查询登记的仓库，不接受调用者指定其他地址。提交不同只说明源码记录有差异，不能自动替换 OIC 制品或推断需要重启。

## 长连接服务的滚动更新与重启

当至少两个 Docker 副本均接流量、应用可自行收尾且客户端支持重连时，站点管理员可在 `site.json` 的 `environments.<环境>.slots.<位置>.units.<单元>` 中与 `members` 同级设置 `"graceful_stop_seconds": 35`（整数 1–120 秒）。OIS 自身收尾约需 22 秒。未配置时仍按原规则等待旧 worker 退出或确认目标 TCP 连接排空。

执行器在摘流前后分别核验所有其他目标副本的身份和健康，确认 Docker 网关的新 Nginx worker 已接管、旧 worker 已退出或正在关闭，等待 12 秒重试窗口并复核目标身份，再用 `docker stop --time -1` 让应用结束已有连接。该配置只限制客户端等待时间。超时按 `outcome_unknown` 处理，核对原操作和容器状态后再继续，禁止强杀。
