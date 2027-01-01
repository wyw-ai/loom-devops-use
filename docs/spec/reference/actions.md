# Agent 与管理台如何管理应用

## 应用商店

应用部署按 `preview(ref, bindings={"cache":{"strategy":"new"},"database":{"strategy":"reuse","ref":"候选引用"}})` 预览。服务额外占用运行位置时，核对 `supply_options` 并单独发布提供方，健康后用返回的 `binding` 重新预览消费者。预览服务依赖、持久卷与设备身份的规则见[逐项选择](runtime.md#placement)。只有获准的运行位置才能保留旧状态。商店以 `changes.placement` 指定每个服务的选择。

从 `inspect(view="store")` 查看软件源、可见环境、节点和条目。用完整 key 选取 `options(intent="install")` 的候选，再预览。用 `history(view="store")` 找回本人操作。软件源的订阅和同步另行确认。详细流程见[商店操作](app-center.md)与[节点配置](store-nodes.md)。

<a id="build-use"></a>
## 构建、版本与分发

从 `inspect(view="releases", application=应用名)` 选择版本，用 view=artifacts 查摘要、存储和使用方，view=dependencies 反查锁定的成员，view=deliveries 查下载分发记录。服务构建后指定 `options(intent="reuse", release_id=已构建版本, application=应用名, environment=目标环境)`，复用成品，避免重建。各查询可按 release_id、artifact_id、query 筛选，返回 items、total 和可选 cursor。Registry 历史走 history(view="distribution")。只改分发时不重新部署。

用 `inspect(view="builds", application=应用名)` 看固定版本、可选目标、匹配节点、历史和制品。安装包用 `options(intent="build", target="download", application=应用名)`，按目标挑一个 ref，`preview(ref)` 自动选空闲节点。需要固定时只传 `changes.node` 中的候选 ID。无匹配时检查配方、工具链、授权和忙闲。确认来源与影响后 `apply(plan_ref, confirm=true)`，按原 operation_id 轮询，完成后再次查 builds。仅构建不公开。

需要公开下载才选择 `distribute, target=download`，核对 release_id、文件和摘要后预览、提交。通过 `inspect(view="downloads")` 取 public_url。撤销用 `withdraw, target=download`。站点相对地址从此管理台访问。私有地址只接受有权用户的本站认证。服务使用 `build`、`reuse` 或 `launch`，OIApp 与 Bundle 使用 `distribute, target=registry`。不要把下载、分发、上线或设备安装当作同一步。

## 公开 Action

同一 OIApp 只公开以下任务接口。RA 的 target 只选调用实例。站点内部的授权、检查、事务、发布和恢复由管理器负责。管理台与 Agent 使用相同的候选、预检和提交结果。网页还提供管理员配置、官方目录和精细变更表单。

| Action | 输入 | 语义 |
| --- | --- | --- |
| docs | query?, doc?, section?, before?, after?, limit?, cursor?, offset?, length? | 只读检索当前 Manager 随包发布的开发规范和样例。无参数返回清单速查和目录 |
| options | query?, application?, environment?, deployment?, area?, intent?, target?, release_id?, registry?, package_kind?, limit?, cursor? | 按授权查找当前可选变更。可搜应用、来源、部署名、域名。分发用 distribute，撤销用 withdraw，以 target 选择 registry 或 download。无结果要读 hint，结果有歧义时只问缺少的选择 |
| preview | ref，另按候选提供业务选项 | 原引用确定来源与位置、版本与必要修订。状态为 ready、blocked 或 no_change。预检不修改运行状态 |
| apply | plan_ref, confirm=true | 批准且意图明确时提交原计划，返回同一操作。批准缺失、只要求预览时不得提交 |
| get_operation | operation_id 或 plan_ref | 查询完成状态，断线时优先查原计划。拿到操作号不能报告上线成功。单独登记成功只改变来源。deployed=false 且返回待批准制品时才等待批准并按 release_id 复用 |
| inspect | 无参数列目录，application、environment、deployment 三选一查详情，或用 query 查找对象。view=network 查看网络，view=replicas 加 deployment 查看副本，view=distribution 查软件包 | 查看状态及部署健康、入口与版本。部署上的 `running_replicas` 汇总已确认的运行成员数，停止或移除为 0，缺少清单时省略。`replicas` 表示可选的扩缩设置。明确需查更新时对部署请求 updates |
| history | application、environment、deployment 三选一，kind?, ref?, limit?, cursor?。分发记录另用 view=distribution | 有权查看的版本、操作、备份、故障或分发批次 |
| diagnose | deployment 或 operation_id，view?, since?, limit?, cursor?。traffic 传 route，replica_logs 传 deployment 和 replica | 排查失败原因。日志另授权 |
| healthcheck | deployment, incident? | 执行已登记的健康检查。每个部署提交一次，按返回的 `next_input` 调用 `get_operation` 跟踪原操作。只读已有状态用 `inspect`。 |

完整健康探测成功并带有实际 Release 回执后，站点会按应用、环境和部署核对历史告警。仅当原告警与失败探测互相引用，且本次探测在故障和原操作结束之后才开始，才记录恢复操作号。首次升级同样核对历史回执。原失败记录保留。仅发布成功、局部检查或缓存健康均不能结案。

同一环境中不同应用的不同部署可以同时提交检查。同一身份在检查排队或执行期间重复提交，若部署快照、故障引用和站点配置均相同，会得到原操作号。各请求号重放都指向同一结果，包含失败和故障证据。操作结束后用新请求号才会重新探测。不同身份或故障、同一应用的其他操作以及环境变更仍互斥。遇到 `busy` 先查当前状态，遇到 `outcome_unknown` 先核实上次结果，避免反复提交。

拆分接管的容器只读取运行证据。若返回 `observation_drift` 或 `observation_unverified`，请查 `inspect` 的 `consistency`，缺少核验不代表业务宕机。身份变化需由执行宿主复核，不能通过重启或反复探测消除。

当 `consistency.state=probe_only`，适配器只能检查健康。保留探测结果，说明缺少可执行的部署配方，并停止重启、发布或回滚尝试。`observed_container` 表示只能观测原容器。两种情况下均应保留现有实例，核对来源、运行配置和回退方案后再变更管理方式。

### 写代码前查开发约定

`docs` 单独开放，站点侧检查 `discover`。仅检索随当前版本交付的[开发指南](../../agent-guide.md)、[部署约定](../../application-deployment.md)、共享契约和样例。调用者只能传入索引中的逻辑文档 ID。原文只供开发参考，不证明当前部署状态或发布授权。查询不生成计划，不触发构建，不读取用户仓库或站点配置。

- 日常开发直接用 `docs(doc="guide")`，一次读完常用写法、依赖、发布与验证规则，结合仓库和运行位置说明即可编写。浏览目录用 `docs()`，附指南首节及可编译的 v2 示例。已知术语或错误码可直接搜索。
- `docs(doc="deployment",section="同仓多应用 · Compose 拆分示例")` 读取原文至下一标题前，在节尾停止。章节原名来自长文目录的 `sections` 或检索命中的 `section`，与 `query`、`offset`、`length` 互斥。标题须在文档内唯一。围栏代码块中的标题行不分节。
- `docs(query="共享依赖",before=80,after=240,limit=3)` 按字面文本搜索，忽略大小写，以空格分开的词必须在同一节，围绕首词展示。用 `doc` 限定文档。多词未命中时 `items` 仍为空，可另附至多两节 `related`，遵守文档范围、上下文和条数限制。按命中不同词数、首词匹配及位置排序，`matched` 只列本节实际出现的词，不能当作全匹配。
- `before`、`after` 分别默认 100 和 220，范围 0 至 1000。每页默认 4 条，最多 10 条，片段总长不超过 5000 字。返回文档、文件、章节、行号和原文。行号从 1 开始，字符偏移从 0 开始，按 Unicode 码点计算。
- `docs(doc="deployment",offset=0,length=1200)` 连续读取，默认 2000 字，最多 4000 字。检索、连续读取和按节读取还按 UTF-8 编码后的 JSON 大小分页，为工具回执留出空间。实际页长可能更短。连续读取按 `next_offset` 继续，或各模式保持原参数传回 `cursor`，末页不返回游标。文档版本或参数变化时返回 `stale_cursor`，从第一页重新查询。

### 选择规则

| area | 可继续查询的 intent |
| --- | --- |
| application | github_register、app_edit、register、switch_source、connect、remove |
| version | build、launch、update、reuse、rollback |
| distribution | distribute、withdraw |
| runtime | replica、start、stop、restart、scale、undeploy |
| resource | launch、update、reuse、undeploy 中的依赖变更 |
| network | gateway_attach、gateway_adopt、gateway_release、gateway_detach、edge_add、line_bind、zone_add、record_set、route_set、route_remove、line_unbind、edge_reset、edge_remove、record_remove、zone_remove、ingress |
| maintenance | policy、backup、restore、prune |

类别说明可用词汇。带意图的候选按实际授权和对象筛选，标注只读、所需字段和当前版本。空闲位置与当前部署不得互换。复用版本时先看 `used_by`，需要查证时用 `history(kind="release",application=...,ref=...)`。在同一位点切版本需继续持有原分配。授权不完整或配置漂移时停止。

变更入口按意图逐级发现。可先用 options(area=…) 查看该类意图，再按 intent 取当前目标的候选、必要字段和默认值。已知任务可以直接查 intent。应用来源、版本、运行、资源、网络、维护由管理器按权限解释。相同的确认与追踪协议覆盖所有变更。inspect(environment=…) 返回可见供给和反向使用关系。preview 的 assembly 解释分配、复用及解除。调用者只选择候选 ref，不能提交凭据、分配 ID 或管理端路径。若返回 binding_required，补充形如 `bindings: {"db":{"mode":"shared","ref":"res-…"}}` 的选择。若有 supply_options，需要单独确认额外部署。`next=stop` 时向用户说明缺项。

- 登记获准来源用 register，修改默认来源用 switch_source。同一来源标记 same_source，仅用于明确更改清单。source 是站点引用。[GitHub 应用](#github)可以只登记，也可以登记并首次部署。接管已在运行的服务先由站点管理员核对归属和制品记录。
- build 只构建。launch 选择空位，未登记应用按给定来源和站点权限合并登记。update 仅更新现有部署。reuse 选已有成品，rollback 在目标自己的历史中选择。预览里可提供 revision、manifest、bindings、domain 或 ingress，按操作校验，省略清单的换源保留原清单。
- start、stop、restart、scale 对部署生效。ingress、policy、backup、restore、prune、undeploy、remove 依次用于入口、维护、备份、恢复、清理、下线、移除应用登记。高级操作按 intent 展开，按 required 返回需要用户决定的字段。
- 引用由站点依据调用主体、对象和事实生成，不能替代授权。查询不占资源。返回 cursor 时须继续核对后续候选。只有完整结果才可断言唯一。仅登记且没有获准来源时返回 no_match 与 stop。预检重新解析，变更前再次核权、核对计划指纹及执行归属。候选失效时重新查询，禁止把过期目标替换成另一个候选。
- 同一应用可能同时有空位置和运行中的部署。收到“新开一套”只看空位，收到“更新”只看已有部署。不得用第一条、相似名称或一个看起来合理的新位置消除歧义。

<a id="github"></a>

## 组合部署

空白 Agent 先调用 `inspect(view="assembly", environment=…)`。可用 `query` 指定组合标识或标题。结果只包含可见环境与应用，`running` 复用，`waiting` 查看 `requires`，`blocked` 与 `review` 先说明原因。对 `ready` 项使用其 `ref` 调用 `preview`，核对提供方、专用分配和变更范围，再按原流程 `apply` 和 `get_operation`。成功后重新查询。无可发布项时停止，分别报告真实运行项和缺项。读取组合不会登记应用、预留资源或生成可执行操作。

## GitHub 应用登记与构建设置

管理台与 Agent 共用以下意图和[确认流程](#plan)，沿用原有业务 Action。目标是让同一份应用设置适用于登记、后续拉取和更新检查，每次发布的依据都能独立核对。

首轮省略 `application` 与 `port`。一个候选直接预览，多个候选返回 `application_selection_required` 和 `candidates`，选择目标标识再预览。已经登记同仓的另一个应用不构成重复登记。仅当 `github_port_required` 时确认缺失的容器监听端口。`deployment_inputs_required` 列出站点仍需提供的输入，不能靠补一个端口跳过。

登记前用 `inspect(query="https://github.com/owner/repo")` 查重，省略 `view`。仓库网址忽略大小写、尾斜杠和 `.git` 后缀，按完整地址匹配。也可用应用名搜索。逐页读取，再用 `inspect(application=…)` 核对 `update_source.repository`。只匹配有权查看的应用及来源，未命中不能证明全站没有登记。`view=inventory` 查询独立宿主清单，遇到 `host_not_connected` 仍可用普通目录查询。

| 目的 | 查询候选 | 预览参数与影响 |
| --- | --- | --- |
| 只登记 | `options(intent="github_register")` | `preview(ref, changes={repository, application?, port?, …})`。登记固定快照，保留 `deployed=false`，不分配位置 |
| 登记并首发 | `options(intent="connect", environment=…)` | `preview(ref, repository, application?, port?, domain?, …)`。构建设置与 `ref` 同级。省略域名时不新增公网入口 |
| 编辑已有应用 | `options(intent="app_edit", application=…)` | `preview(ref, changes={…})`。只有候选列出构建设置时才可修改。提交构建设置将读取并固定新快照，保留原仓库、端口和已运行的 Release。只改 `display_name`、`description` 无需访问 GitHub |
| 发布已登记版本 | `options(intent="launch", application=…, environment=…)` | 以 `preview(ref, domain?)` 核对固定的 `revision`。已有成品用 `reuse`，更新已有部署先[检查来源](#updates) |

`repository` 只接受 `https://github.com/owner/repo` 形式的仓库地址。公开仓库源码支持匿名读取。读私有仓库或下载工作流产物时，站点按完整地址自动匹配当前身份可用的个人或组织 GitHub App 授权，也支持当前操作者的个人连接。不要传账号、安装编号、令牌、设备码或本机路径。编辑构建设置和检查更新时沿用已登记的地址，每次取件重新核对授权。

遇到阻塞时按返回的 `code` 和 `hint` 处理。涉及绑定的操作由管理员在[站点设置](../../console.md#在设置中绑定-github-app)完成。

| 返回码 | 下一步 |
| --- | --- |
| `github_app_required` | 先核对仓库地址，仓库也可能不存在。地址正确时请管理员补充所属个人账号或组织的授权，并核对当前身份的读取权限 |
| `github_app_scope` | 核对仓库名、GitHub 安装范围和组织审批状态。旧授权要扩大范围时请在原记录重新授权 |
| `github_app_disconnected` | 重新连接该账号或组织 |
| `github_access_denied` | 停止并核对当前授权的仓库和工件读取权限，勿切换身份重试 |
| `github_unavailable`、`github_timeout` | 等待上游恢复后用原参数重试 |
| `github_no_matching_run` | 等待对应提交的工作流运行成功 |

新应用的 `branch` 默认为 `HEAD`（仓库默认分支），`build_provider` 默认为 `devops`（DevOps 从源码构建）。选择 `github_actions` 时须指定 `workflow` 工作流文件名与 `artifact` 确切产物名。当前只读取指定提交已有的成功工作流产物，不触发工作流。编辑时未提交的字段沿用原设置。切回 `devops` 时省略 `workflow` 和 `artifact`，旧选择随提交清除。应用接入条件见[GitHub 来源与运行环境](projects.md#github)。

例如，仅登记一个使用 GitHub Actions 现成产物的应用，可将下列参数交给 `preview`。引用须来自当前操作者的 `github_register` 候选。

```json
{
  "ref": "<本次候选引用>",
  "changes": {
    "repository": "https://github.com/example/site",
    "branch": "main",
    "build_provider": "github_actions",
    "workflow": "build.yml",
    "artifact": "web-dist"
  }
}
```

预览中核对 `commit`、`revision` 和 `candidate_origin`。同一提交可能有多份产物，`revision` 是站点的快照标识，请原样使用。确认时只传 `plan_ref` 和 `confirm=true`。提交后通过 `get_operation` 追踪，单独登记或编辑可用 `inspect(application=…)` 核对 `update_source`，发布后核对部署上的 `origin` 与健康。

<a id="distribution"></a>

## 向 Registry 分发

遇到同名服务和 OIApp，先用 `inspect(view="store", query=关键词)` 查看软件源，再用 `options(intent="build", target="registry", query=关键词)` 查构建配方。按实际包名和类型选定配方。私有仓库自动匹配站点 GitHub App，返回 `github_app_scope` 时检查该仓库的绑定。不要把设备上的 Worker、运行它的沙盒和名字相似的服务当作同一个部署。

用户问“这台机器能升级吗”时，分发记录只能确认可分发的版本。`inspect(view="distribution")` 中已推荐行提供 `device_selector`（例如 `bundle:workspace`），候选不能替代已推荐版本。通过 RA 的 `device_apps(action="check_updates")`查询目标设备实际安装的单元。若成员来自 Bundle，预览并更新整套。没有更新委托时，请用户在 RA「我的设备」中选择对应设备、Agent 和已安装的包。切勿通过再次上架或撤回推荐来更新或回退设备。

沿用业务 Action。管理台经 `interaction.*` 调用，Agent 选定 DevOps 实例后使用下表短名。软件包查询可按 `registry`、`application`（包名）、`package_kind`（`app` 或 `bundle`）、`query` 筛选。目录、候选和历史支持 `limit` 1–50，默认 20，收到 `cursor` 应携原条件翻页。同名时须区分种类。不传环境、部署、设备、路径或凭据。

DevOps OIApp 在未指定页大小时分别取 4 条目录、6 条候选、5 条历史。历史只返回批次摘要和操作号，完整明细按操作号查询。跨平台相同的发布者、仓库、CI 运行号和构建器统一放到结果顶层，各平台保留完整提交、摘要和成员锁定信息。预览与操作结果保留确认和查询所需的引用，移除站点内部指纹。双平台应用与配套 Bundle 的确认和回执应能直接读取，无需增加读取会话笔记的权限。

| 调用 | 如何决策 |
| --- | --- |
| `inspect(view="distribution", application="filesystem")` | 核对 `registries`、`can_publish` 和分平台 `items`。当前版本、提交、仓库与摘要在顶层，候选在 `candidate`。首次分发可没有已发布版本。App 的 `dependents` 为关联 Bundle，Bundle 的 `packages` 固定各成员的版本和摘要 |
| `options(intent="build", target="registry")` | 查看可构建的配方和平台。按注册仓库、软件源、获准包范围和发布端配方过滤。可用 `query` 搜索。只列配方时不生成预览引用 |
| `options(intent="build", target="registry", application="filesystem", package_kind="app", registry=…)` | 选择本地已装配的配方，核对仓库、平台及涉及的包。预览时才读取并锁定主线提交和目标版本。按 `preview → apply → get_operation` 构建到候选区，核对成功状态和各平台摘要。如果操作范围仅限构建，到此结束 |
| `options(intent="distribute", target="registry", registry=…, application="filesystem", package_kind="app")` | 只选获准的目标提交、版本和平台集合。已签收的单平台包可能仍缺其他平台。无匹配时报告所缺的候选或授权，不能擅自用部署更新或设备升级代替 |
| `preview(ref=…)` | 使用本次候选的原始引用。核对 `items` 的平台、`previous`、新版本与 SHA-256，展开关联 Bundle 成员。只读时止步。仅 `state=ready` 且 `approval=approved` 并符合用户意图才可确认 |
| `apply(plan_ref=…, confirm=true)` | 提交整批。按返回的有效期操作，当前为 300 秒。不可自行增删平台或 Bundle。计划过期或目标变化时重新检查和预览 |
| `get_operation(operation_id=…)` | 无操作号时只传原 `plan_ref`。排队或执行中继续查原操作。单项 `acknowledged` 表示签收。整批 `succeeded` 后再回查目录中的版本、平台、成员和摘要。失败或未确认要说明原操作和缺少的回执 |
| `history(view="distribution", registry=…, application="workspace", package_kind="bundle")` | 查询源码构建、上架和回退批次，包括由其他成员触发的重建。遇到 `refresh_error` 保留操作号稍后复查。可用 `diagnose(operation_id=…)` 查询原操作 |

用户要求从源码更新并上架时，分别确认构建和分发。构建成功后依次把 `distribution_options` 的每项作为 `options` 入参，沿用其中的 `release_id` 精确选择候选。分发预览要匹配本次构建的包名、版本、来源提交、平台和摘要。若已有符合要求的 CI 候选，可直接从分发预览开始。更新成员时，分发预览自动列出受影响的已发布 Bundle 和新的固定成员，不再单独构建这些 Bundle。首次构建 Bundle 时选 `package_kind="bundle"`，先分发其尚未上架的成员，再预览和发布 Bundle。两种操作均不改设备。

查询构建配方没有返回结果时查看 `errors` 和 `hint`。源码不可达检查仓库和授权，发布端未装配构建服务时仍可分发已签收的 CI 候选。源码或授权变化导致 `stale_option` 或 `stale_plan` 时重新查询和预览。提交遇到超时先按原计划号核实，避免创建重复构建。

查询、预览及追踪要求站点 `actions` 包含 `distribution_read`，且 `registries`、`packages` 范围覆盖目标仓库及整批受影响的包。确认还要求 `actions` 和 `approvals` 都含 `distribute`。可用 `distribution_only` 限制允许发起的提交和版本。见[配置示例](../../registry.md#setup)。无候选与无权查看可能表现相同。遇到 `unpublished_dependency` 先核实缺少的成员，`unmanaged_dependency` 交管理员核对关联包范围，`immutable_conflict` 须换新版本，`not_accepted` 先核对原批次和站点进程，禁止盲目重发。

<a id="updates"></a>

## 检查来源和确认更新

按对象查询。目录用紧凑条目定位目标，只展示标识、名称、状态、版本、副本和最多两个域名，全部域名仍可搜索。详情和完整来源按目标读取。只授权 DevOps 的 Agent 无需读取外部笔记。普通查询不刷新上游，只有明确请求检查时才读取[站点配置的来源](../../update-sources.md)。

| 调用 | 证据与范围 |
| --- | --- |
| `inspect(application=…)` | `update_source` 描述应用当前的更新来源。`kind=github` 返回仓库、分支、构建方式及适用的工作流与产物名。`kind=github_release` 按通道返回 `delivery`，`ci_receipt` 只查站点已签收构建，`github_release` 查 Release，`github_use` 显示站点授权的构建方式，隐藏服务绑定引用。内部来源键用于选择，不能证明构建出处 |
| `inspect(deployment=…)`、`history(application=…,kind="release",ref=…)` | `origin` 对应运行或指定的 Release。可含仓库、分支、提交、依赖提交、平台、运行号、制品与 SHA-256，按实际证据返回。来源权限不足时省略 |
| `inspect(deployment=…,updates=true)` | 先核验 `check_updates` 及运行、候选两方来源权限。返回 `current_release_id`、运行出处 `origin`、当前配置 `update_source`、候选出处 `candidate_origin`、`update_state`、`change` 和 `hint` |

对已绑定主干 CI 的部署，核对 `update_source` 与 `candidate_origin` 的仓库、`main` 分支和制品名，再核对候选提交、运行号和摘要。同一个提交或运行号可能对应多个制品。只报告站点已签收的版本，不能据此断言远端主干没有更新。多应用请求按部署逐项检查、确认与报告。更新 Chat 或 Registry 服务用 `update`，向设备可见目录上架包另用 [`distribute`](#distribution)。不借用设备管理、工作区或远程终端权限。

优先读 Release 保存的证据。旧记录仅在原来源的修订与快照摘要吻合时读取对应证据，已登记的 GitHub 快照可据此还原仓库与提交。无依据时返回历史快照、`verified=false`，候选也可能缺少出处。不得用今天的配置、文件名或相似版本补写历史。`verified` 的范围随来源而定，例如工作区只核对快照内容。

检查比较运行与候选两组字段，分别为 `current_source / source`、`current / candidate`、`current_digest / candidate_digest`、`current_manifest / candidate_manifest`。按 `update_state` 决定下一步，不能仅凭 `change` 判断版本新旧。

| 状态 | 处理 |
| --- | --- |
| `current` | 与本次核实的推荐快照一致。范围限于指定收件箱、分支、工作区或批准的镜像 |
| `available` | 构建输入存在差异。展示来源和摘要后可预览，不能据此断言版本号更高 |
| `diverged` | 有仓库或分支分歧，先核对是否有意换源，再明确选版 |
| `manual`、`unbound` | 仅手工登记或没有有效绑定。可按授权选已登记版本，无法判断上游最新版本 |
| `unavailable` | 刷新失败、存在在途操作或检查结果与当前候选不符。`change=false`，已登记快照仅供参考。按提示排查后重试 |

`update_source.authorization` 说明[哪种授权适用](projects.md#github-access)，不证明已取得权限。按来源和返回码处理。

- `personal_or_public` 允许公开读取，`personal` 用于已知私有仓库或工作流产物。遇到 `github_login_required` 请当前操作者本人在已绑定的 RA 或管理台连接 GitHub，无需创建 GitHub App。
- `github_app` 表示当前快照通过安装授权读取，或独立宿主配置了安装身份。请管理员在「设置 → GitHub App 绑定」核实安装范围和权限。独立宿主还需核对服务映射。Agent 不选择服务、不索取凭据、不代替用户完成授权。
- `ci_receipt` 仅核对站点已签收的 CI 构建。安装授权尚未就绪时，支持 CI 交付的服务可由管理员另行配置该路径。
- `github_build_pending` 表示后台已接收构建，当前运行版本未变更。稍后再次检查更新，等待明确的 `available` 结果再预览。

更新已有部署时，用 `options(intent="update",deployment=…)` 核对原位置、来源和修订，取本次 `ref`，把检查返回的 `candidate` 作为 `revision` 传给 `preview`。目标、来源或快照变化时重新检查。按[确认与追踪规则](#plan)提交，凭原操作号查结果，再查部署实际版本、出处和健康。需要回退时，用 `options(intent="rollback",deployment=…)` 选择本部署历史中的可恢复版本，重新预览和确认。

## 从网关管理到回滚

网关可独立存在。先查 inspect(view=network)，查看已关联和可关联的实例。使用 [四种网关意图](ingress.md#gateway) 按资源关联、接管、归还或解绑。管理权、配置版本、真实连接三者分开判断。安装新网关与认领已有配置分别确认。

业务意图通过 `options` 枚举。`query` 匹配对象名，动作名填 `intent`。返回 `parameter=changes` 时才将表中的业务参数放入 `changes`。部署和版本候选已包含全部位置标识，不能把整个候选复制给 `preview`。表中写入步骤都包含预览、审批、确认和读取操作结果。

| 目的 | 对应调用 | 完成依据 |
| --- | --- | --- |
| 查网络 | `inspect(view="network")`，可按环境、应用、部署或关键词筛选 | 有权查看的节点、线路、解析、路由及状态。空环境可能暂无关联，查看全站时去掉筛选 |
| 添加节点 | `options(intent="edge_add")` → `preview(ref, changes={edge,address,environment?,transport?,control_port?})` | 不关联环境时只登记节点。初次为待安装。操作员在受控机器执行短时命令。回调确认身份，双方观测通过后线路才就绪 |
| 关联环境或切换线路 | `options(intent="line_bind")` → `preview(ref,changes={edge,environment,transport?,control_port?})` | 省略方式时保留现有选择，新建采用站点默认值。按[线路契约](ingress.md#transport)检查端口和影响路由。没有关联路由的线路可用 `line_unbind` 解除 |
| 登记根域 | `zone_add` 的 changes 含 zone、可选 provider、edges、wildcard。单条解析用 `record_set`，传 zone、name 和 edges | 核对记录和实际 A 解析。外部维护仅记录期望和观察，不改服务商 |
| 登记应用 | 已授权来源用 `register`，无需传入 application。新 GitHub 来源用 `github_register`，更新显示名、描述或[构建设置](#github)用 `app_edit` | 可以仅登记，无部署和 Release |
| 首发、更新与复用 | `options(intent="launch",application=...,environment=...)` → `preview(ref)`。更新选 update，已有制品选 reuse | 发布操作成功，部署实际 Release、健康一致。可选传入 domain 在同一计划开放入口 |
| 控制一条入口 | `options(intent="route_set",deployment=...)` → `preview(ref,changes={protocol,port,domain,endpoint?,path?,policy?,cert?,weights?})`。裸 IP 将 domain 换成 edge。更新需指定原 route。移除用 `route_remove` | `inspect(view="network",deployment=...)` 及外部客户端请求。状态就绪与实际从公网访问分开记录 |
| 诊断 | `diagnose(view="traffic",route=...)` 可选 since 毫秒字符串、limit。`inspect(view="replicas",deployment=...)` | 日志与连接来自异步上报。单副本只列可执行操作。`replica` 的 changes 包括 replica、intent，取值可为 drain、resume 或 restart |
| 扩缩和回滚 | `options(intent="scale",deployment=...)` → `preview(ref,replicas=3)`。`rollback` 选择已有可恢复版本，只传 `preview(ref)` | 已执行的实际副本、入口后端分布、回滚前后的制品摘要与数据绑定。固定权重不匹配时必须先重审流量策略 |
| 解除绑定 | `edge_reset` 需要额外的签发权限，撤销本机身份、停止中心回源，保留期望配置。`edge_remove` 要求无绑定及引用。`record_remove` 只解除没有路由引用的外部解析，`zone_remove` 只移除空区 | 旧身份不能同步，新命令使用独立状态目录。已建立的连接按实际网络和节点状态收尾，不声称远端已卸载 |

`edge_installer` 和 `replica_terminal` 是控制台在用户授权下的专用操作，不进入 OI 工具集。前者重新发放短时单用邀请，后者打开站点预设的 HTTPS 网关并记审计。模型、流量日志和操作记录不应持有接入凭据、数据库口令或通道密钥。


## 管理器内部授权和执行参数

以下五组是管理器、站点 CLI 和高级表单的细粒度契约，供实现者核对内层调用。OIApp 不提供同名旧式提交入口。公开操作只能选择相应范围内的能力。一个 apply 权限不等于任意发布权限。

以下各表是成员白名单。按[发布与授权边界](../architecture/deployment.md#services)对同一实例授权。动作名在五组中唯一。读权限也按项目、环境、部署及数据类别限制。

参数表中 `?` 表示可省略。`target` 取 `{project}`、`{environment}` 或 `{deployment}` 之一，值使用发现结果中的稳定引用。下文直接出现的同名参数也使用这种引用。`deployment` 详情自带项目与环境，无需模型重复填写。列表可附 `limit` 和 `cursor`，默认 10 项，最多 50 项。游标绑定身份、查询与范围，翻页重新核权。

### devops-observe · 发现、查询和预检

| Action | 输入 | 返回与约束 |
| --- | --- | --- |
| `discover` | `kind?, query?, project?, environment?, include_choices?` | 列出获准的 `project / environment / deployment`，默认跨三类搜索。每项给引用、用途、状态和可用下一步。环境摘要包含能力和剩余资源的观测时间 |
| `status` | `target` | 查看项目来源与修订、环境供给或部署的期望与实际版本、健康、副本、依赖、使用方、维护策略及其修订和进行中的操作。报告离线、过期和最近观测时间 |
| `history` | `target, kind?, ref?` | 查询 `release / operation / backup / incident`，默认最近操作。带 `kind` 和该类 `ref` 时返回单项详情。发行记录含未部署候选、制品摘要、验收与恢复资格，故障记录关联后续处置 |
| `get_operation` | `operation_id` 或 `plan_ref` | 取回原操作的步骤、已变更对象、检查点、实际结果与下一步。未受理、仍在核对和已完成须可区分 |
| `diagnose` | `deployment?, operation_id?, view?, since?, cursor?` | 至少给出部署或操作之一。可单查构建日志，同时提供两者时校验归属。默认 `summary` 汇总异常和近期变化。`logs / metrics` 按需分页，单页最多 100 行或 16 KiB，先脱敏再截断。不触发探针或修复 |
| `preflight` | `action, input` | 仅预览下表中 13 个变更动作。按动作校验对应结构，返回影响、阻塞项、审批要求和可执行时的 `plan_ref`。不构建、不申请资源、不改目标 |

网络查询沿用三类 `target`。`discover` 可按域名查部署，`status` 展示可用端点、域名范围、线路、入口修订及实际健康。`diagnose` 定位故障层，`history(kind=operation)` 追溯入口差异，`get_operation` 给出验收过的地址和未完成原因。见[网络回执](ingress.md#observe)。

部署的 `services` 列出 Compose 子服务与非 Compose 的 OIC 单元；`unit_versions` 按单元名给出 `kind`、不可变 `digest`、包 `version`、`repository`、`commit` 与 `provenance_status`（`verified` / `partial` / `unverified`）。部署级 `version` 是发布快照，不代表任何子服务的版本。来源登记见[登记服务来源](../../running.md#登记服务来源)。

#### 首次部署时如何选择版本和位置

在 `discover` 传入 `include_choices=true` 且同时拥有 `status` 和 `preflight` 权限时，无筛选首页（可传 `limit`）会附上 `choices`。默认只返回列表和翻页信息。搜索、筛选和翻页时省略。各项只含授权范围内的名称，不含主机路径或凭据。

- `sources` 按 `project` 和 `source` 给出未退役的源码版本 `revisions`。站点指定的 `current` 仍可选时才返回。`registered` 为真表示该项目当前登记了这个来源。查看其他来源还需要 `save_project` 权限。发布时将所选源码版本传给 `revision`，项目登记的修订号另用于修改登记。
- `slots` 给出可供首次部署选择的 `project, environment, name` 组合。名称由站点预先分配。已停止的部署仍占用原位置，更新已有部署时直接传 `deployment`。
- `actions` 与 `intents` 分别列出获准的操作和启停、重启、扩容选项。选中位置不会预留资源，实际可执行范围仍以预检和提交时的核验为准。

### devops-release · 构建与发布

以下变更表的第二列用于 `preflight.input`。执行时统一使用[已核准的计划](#plan)。

| Action | 预检输入 | 一次操作的范围 |
| --- | --- | --- |
| `build` | `project, revision` | 对固定提交或不可变工作区快照构建和验证，给出候选 `release_id` 与摘要。构建失败不部署 |
| `publish` | 部署目标、`revision`、`ingress?` | 固定源码，构建、验证、应用并验收。构建、上线、公开入口分别核权 |
| `deploy` | 部署目标、`release_id`、`ingress?` | 应用符合项目、平台和来源要求的既有制品。首次安装与升级走同一路径 |
| `rollback` | `deployment, release_id` | 选择本部署曾成功且仍可恢复的版本及配置，重新核对依赖、数据和现行入口兼容性。禁止覆盖数据或复活已撤销的地址 |

“部署目标”只能选一种。已有部署传 `deployment`。首次创建传 `project, environment, name`，其中 `name` 是环境内的新部署名。两种均可附获准的 `bindings`，取值规则见[依赖绑定](runtime.md#bindings)。同名已有部署返回冲突，不因名称相同接管。首建前按环境和新名称防重，成功受理后返回稳定部署引用。`release_id` 指向不可变候选，实际绑定与验收结果逐次追加，不能把其他环境的授权一同复制。

`ingress` 只声明要增加或保持的[服务入口](ingress.md)，不得隐式删除、改绑或放宽已有入口。省略时首建保持私有，升级保留现有规则并复验。有显式公网要求时，容器就绪只能算中间进度。

### devops-runtime · 运行、入口与下线

| Action | 预检输入 | 一次操作的范围 |
| --- | --- | --- |
| `change_runtime` | `deployment, intent, replicas?` | `start / stop / restart / scale` 四选一，按意图分别授权。仅 `scale` 要求正整数副本数。目标不支持扩容时说明原因。已达到的启停状态返回无需变更 |
| `set_ingress` | `deployment, expected_revision?, add?, update?, remove?` | 只变更本部署的入口。预检比较路由、证书、解析和实际流量差异。更新或移除须匹配入口集合修订。详见[增改与撤销](ingress.md#change) |
| `undeploy` | `deployment` | 先撤流并核对入口归属，再释放获准的独占运行资源、解除共享及外部绑定。预览须列出保留的数据。保留项目定义、存档、备份和审计记录 |

### devops-maintenance · 更新检查与维护

| Action | 输入方式 | 一次操作的范围 |
| --- | --- | --- |
| `check_updates` | 直接调用 `deployment, component?` | 当前仅支持默认组件 `project`。按授权刷新并比较候选，不安装。对外由 [inspect 的 updates 参数](#updates) 请求 |
| `healthcheck` | 直接调用 `deployment, incident?` | 运行已登记、限时、无业务写入的探针，返回操作号和证据。只在关联故障的恢复条件得到验证后记录解决，不能手工把失败标成成功 |
| `backup` | 预检 `deployment, data` | 为声明过的持久数据创建恢复点，返回 `backup_id`、一致性与可恢复性检查结果。未经验证的备份不能作为升级依据 |
| `prune` | 预检 `deployment` | 列出并只清理计划中的过期未引用制品。保留当前、上一组可恢复版本与所有其他引用。不能触及持久卷、用户文件或备份 |

### devops-admin · 项目、维护策略与数据恢复

| Action | 预检输入 | 一次操作的范围 |
| --- | --- | --- |
| `save_project` | `mode, project, source, manifest?, expected_revision?` | `create` 传清单中的新项目键，禁止附原修订，同名拒绝。成功后返回项目引用与修订。`update` 传已登记引用并匹配原修订。`source` 指向已授权仓库或 Workspace 的固定快照。首次登记清单默认 `deploy/deployment.yaml`，更新省略则保持原清单。登记不启动部署 |
| `remove_project` | `project, expected_revision` | 有部署、在途操作或依赖引用时拒绝。只移除登记，保留源码、历史与恢复依据 |
| `set_policy` | `deployment, expected_revision, changes` | 修改维护窗口、允许自动更新的组件、检查与回退条件。受所有者批准范围约束，不能借策略扩大权限或给自己授权 |
| `restore` | `deployment, data, backup_id, destination` | 恢复同一归属下已验证的备份。`new` 恢复到隔离副本，`replace` 须停写、备份现状并单独批准覆盖。核对版本和内容后再开放写入 |

`set_policy.changes` 仅接受 `window`（站点已批准的维护窗口引用）、`auto_update`（允许自动更新的组件键列表）、`checks`（已登记的附加检查）及 `on_failure`（`rollback / pause`）。省略项不变，列表整体替换。首次默认只报告候选。不能跳过应用必需的检查或建立新的信任来源。维护任务也须走相同计划和受理流程，失败的候选暂停自动重试。

<a id="plan"></a>

## 预检和执行

1. **给出业务意图。** `preflight.action` 只允许以上 13 个变更名。`input` 采用对应动作的独立字段集。拒绝未知字段、互斥组合和跨范围引用。只读者可在获准范围看预览，执行权限不足时不给可执行引用。预览可记录计划，不能产生运行环境变更。
2. **固定计划。** 返回 `ready / blocked / no_change`、目标、影响对象、资源变化、需暂停的操作、数据保留与恢复办法、审批条件、有效期和下一步。只有 `ready` 产生不透明的 `plan_ref`。绑定调用主体、动作、规范化输入、目标及来源修订、依赖、制品、恢复点和预期影响。`ready` 表示技术条件满足，审批状态单列。
3. **提交一次。** 变更动作只收 `{plan_ref, confirm:true}`。批准可来自有权用户或事先限定的维护策略。执行端核验批准凭据和实时权限，布尔值只表示确认意图。目标、制品、授权或影响发生变化时停止并要求重新预检。不得添加参数临时改投另一台主机。
4. **处理构建结果。** `build` 和 `publish` 预检时固定源码、构建输入与验证规则。输出摘要产出后写入发布记录。只有事先批准的构建来源、产物校验与部署条件都满足，`publish` 才能继续。需要对实际摘要审批时止于候选，返回 `release_id` 和预检 `deploy` 的提示，明确尚未上线。
5. **受理和恢复。** 以可信主体、动作和计划标识作为稳定请求键，一份计划最多产生一个操作。返回 `operation_id`。每次先核权并查原受理记录，再判断未受理计划是否过期。已受理的重复提交返回原操作，不能再次重启或新建环境。结果未知时查询原记录和执行者实际状态，不能用新计划绕过未决操作。非变更型探针按可信调用号去重。
6. **分清进度与结果。** 操作状态为 `queued / running / waiting / unknown / succeeded / failed`。等待登录、接管释放或外部批准时指明负责人，原执行者在条件满足后核对检查点再继续，过期后按恢复计划收尾。失败后单列 `recovery` 和实际版本，成功恢复旧版仍记本次发布失败。发布后再次异常另开关联故障，`history` 可追溯检测、处理和恢复证据。

默认回执包含简短结论、目标、状态和一个调用者能执行的下一步。失败附稳定原因码、已发生的变更和是否可重试。例如 `missing_capability` 指明缺少 GPU，`stale_plan` 提示重新预览，`outcome_unknown` 指向原操作。无权查看的其他使用方仅显示存在共享影响。需要人工批准时指明等待项，禁止建议模型自行提升权限。

## 首次部署示例

只知道应用和目标环境时，先查询可选位置。假设只有一个符合意图的候选，取得获准预览后提交并跟进。示例引用不可复用。

```json
[
  {"action":"options","arguments":{"application":"music","environment":"lab","intent":"launch"}},
  {"action":"preview","arguments":{"ref":"launch-abc"}},
  {"action":"apply","arguments":{"plan_ref":"plan-42","confirm":true}},
  {"action":"get_operation","arguments":{"operation_id":"op-42"}}
]
```

请求公网时还要核对部署入口的实际验证结果。若需要额外的环境或共享资源选择，按预检缺口重新选择，见 [Minecraft 验收](../goals/minecraft.md)。

<a id="replica-set"></a>
## 副本和发布进度

用 `inspect(view="replicas", deployment=...)` 读取容量、成员和当前策略。控制集群按节点核对 Manager 和 Executor，业务进程按所属部署计数。通过 `options(intent="scale", deployment=...)` 选择允许的目标，`preview(ref=..., replicas=...)` 填目标总数。策略参数只使用候选允许的字段。发布或扩缩只确认一次，接管时沿用原操作号查询 `get_operation`，不得以重复提交代替查证。

控制集群在目录、部署详情和副本视图中分别用 `replicas` 和 `running_replicas` 表示已登记节点数和已核实运行的节点对数。同一节点的 Manager 与 Executor 须在最近四秒内均有心跳且摘要一致才计入。未初始化心跳表或成员缺失时不推定就绪。部署详情和副本视图另给出 `switching_replicas`（两端在线但摘要不同的节点数）与 `mixed_versions`（在线节点对中仍存在不同摘要）。同一节点两个角色均已切到新版本即可计入运行数，不必等其他节点也切换。

普通应用的副本目标与控制节点数分开。自更新预览返回 `strategy=owner_last`、`units`、节点数和观察期。自更新的每步需收到执行回执，再核对新一代 Manager、Executor 的摘要和心跳。查询操作的 `steps` 可以看到 `takeover`、任期、目标与 `pair_ready`。调度交接不另建 Release。

```json
{"ref":"<scale 候选的 ref>","replicas":3,"rolling":{"max_unavailable":0,"max_surge":1,"min_ready_seconds":2,"drain_timeout":30}}
```

- 仅在候选声明支持 `rolling` 时传入，字段和 `replicas` 同级。省略则继承。策略在扩缩成功后与部署一起保存，升级、重启、回退沿用。预览确认至少可用数和站点授权容量。时间单位均为秒。
- OIC 逐个替换，允许先启动新成员，也可用不可用预算腾出槽位。两项预算不能同时为零。固定端口的 Docker 位置要求站点已配置优雅停止，拒绝临时新增与无法保留可用副本的变更。站点 GitHub 位置可设置 `max_replicas`，未配置时沿用两份容量。
- Chat 与 PostgreSQL Registry 的新模板默认允许三份，初始一份。Registry 文件模式须先离线迁移。旧 Chat 独占端口要安排首次交接。管理台或 Agent 都不得为了完成一次普通发布自行中断旧实例。数据库备份与恢复按对应的数据服务流程进行。

<a id="system-lifecycle"></a>
## 宿主操作

本机管理员使用[宿主准备命令](../../host-management.md#prepare)校验交付、绑定 OIC 实例并生成私有策略。准备命令不作为 Agent Action 暴露。只读策略开放 inspect 和明确选择的 history。升级需要宿主另外授予目标意图并审批计划，调用者不能在 Action 输入中变更身份、执行程序、工作目录或镜像。

系统操作与应用日常操作使用同一 OIApp 实例。通过 inspect(view="system") 确认本机管理能力，inspect(view="inventory") 获取允许的运行清单。options(area="system") 返回已授权的动作、阻塞原因和建议下一步。只传候选 ref 预览，核对变更窗口及批准状态，再按原 plan_ref 提交。通过 get_operation 查询原操作。只有真实回执能改变完成状态。

系统首次接管和首次初始化不等于普通应用发布。日常自更新查询系统自身的 deployment，复用 [更新来源检查与发布](#updates)。架构升级、宿主修复、已有应用运行接管和来源补全需各自的授权及可执行候选，不能转成任意命令或新建应用。

系统候选由宿主按受托范围返回。空环境为 `initialize`，已有单管理器为 `adopt_system`。调用 options 时传 `area="system"` 即可，不需要指定意图或提供内部身份。返回 `host-choice-` 开头的引用只用于 preview。计划有效期十分钟。若 next 为 await_approval，等管理员按[宿主操作指南](../../host-management.md)核对，get_operation(plan_ref) 读到 approval 为 approved 后再提交。回执内的 operation_id 属于管理器正式发布，外层的 host-op 引用仍用于查询本次交接。unknown 必须先核实现场，不能重放。history(view="system") 仅显示当前调用者已提交的最近三十个操作。系统接口不可用时不能把设备判为空机。
