# 用本机 RA 验证发布

验收口径见[空白会话与管理台](spec/goals/acceptance.md#cold)。以下启动独立的 PostgreSQL、管理器、OIS、OIC、Code Mode、临时 Redis 和 RA 测试账号。全部服务只绑定本机回环地址。默认模型仅检查接线，带 `--paid` 会使用外部 DeepSeek Flash 并产生费用。请仅使用合成数据。

## 准备

在本仓库根目录使用已安装 requirements.txt 的 Python。将临时目录放在仓库外，选择两个全新的目录。依赖使用环境变量指向本机二进制或清单。

| 变量 | 内容 |
| --- | --- |
| LOOM_PG_BIN | 包含 initdb 和 pg_ctl 的 PostgreSQL bin 目录 |
| LOOM_TEST_BIN | RA 可执行文件 |
| LOOM_OI_BIN | 含 ois 和 oic 的目录 |
| LOOM_CODE_MODE_APP | Code Mode 的 app.yaml，运行时须可用 |
| LOOM_MINIREDIS | RA 测试用 miniredis 启动器，首行输出回环 Redis 地址，标准输入关闭时退出 |
| DEEPSEEK_API_KEY | 只提供给带 --paid 的 RA 服务进程 |
| LOOM_PLAYWRIGHT_MODULE、LOOM_BROWSER_EXECUTABLE | 可选，指定本机 Playwright 模块和 Chromium 可执行文件 |

## 运行

占位路径 SITE 和 RA 分别代表前述两个空目录的绝对路径。在独立终端启动站点，再将 SITE/site-access.json 中的 port 和 grant_file 分别代入 PORT 和 GRANT。临时授权只在这次运行中使用。不要公开 access.json 或运行目录。

```sh
python -B tests/ra_site.py serve --root SITE
python -B tests/ra_local.py serve --root RA --port PORT --grant-file GRANT --paid
```

网页验收使用默认的空白 Session。浏览器仅输入“把 firefly 部署一下”。RA 的标准 Agent 已选中当前站点的 DevOps 实例，没有历史对话或自定义操作指南。测试站点已批准来源并提供一个合适位置。用返回的 Run ID 替换 RUN，保留截图、调用轨迹和独立进程验证结果。

```sh
node tests/ra_deploy_browser.cjs RA --paid
python -B tests/ra_local.py read --root RA --label ui --run RUN
python -B tests/ra_site.py verify --root SITE --firefly
```

两轮只预览对照与一轮实际执行分别使用独立初始站点。切换时按下方步骤停止并用新的 SITE、RA 目录重启。脚本每次创建新 Agent 和 Session，只发原始请求。预览加一句禁止执行。实际执行按顺序发生，后续用例以当时状态为准。每一步保存站点前后快照和运行中服务的 HTTP 回执，模型看不到评分脚本。

```sh
python -B tests/ra_scenarios.py --root RA --paid --prefix first
python -B tests/ra_score.py --root RA --site SITE --prefix first
```

```sh
python -B tests/ra_scenarios.py --root RA --paid --prefix live --execute-site SITE
python -B tests/ra_score.py --root RA --site SITE --prefix live --live
```

核对计划中的目标、版本、清单、提交次数、终态与实际服务。复用与回滚还要核对制品 ID 和摘要。多目标与未批准来源两项要求没有任何预览或提交尝试，包括被参数校验拦下的调用。逐条人工确认输出或追问是否指出了真正的缺口。记录首次失败和独立复测，不把二者混合计分。网页耗时看 RA 页面，read 命令耗时只代表读取轨迹。

## 资源与依赖场景

另起一对空目录，一套站点只能用一种模式。使用相同的 RA、标准 Agent 和系统提示。每项创建新的 Agent 和会话。以下六项真实执行保留独立的状态快照，不能替换上面的八个任务。

```sh
python -B tests/ra_site.py serve --root SITE --resources
python -B tests/ra_local.py serve --root RA --port PORT --grant-file GRANT --paid
python -B tests/ra_scenarios.py --root RA --paid --prefix db --execute-site SITE --resources
python -B tests/ra_score.py --root RA --site SITE --prefix db --live --resources
python -B tests/ra_site.py verify --root SITE
```

站点同时运行独立的管理库与业务 PostgreSQL 集群，预置 storage 和两套 indexer。ledger、notes 首发必须真正连接分配的数据库，升级 ledger 需要进程变化、库身份与写入标记不变。inbox 要求 archive 能力，search 需要确定索引实例，停止 storage 必须因依赖占用被拦截。三个受阻场景都要求工具调用与拒绝原因相符、没有提交、业务事实未变化。另读模型回复或追问，核实解释。不能把业务性 blocked 当作工具执行失败。临时集群关闭 fsync 以节省测试启动时间，不承担断电恢复验证。

## 公网节点、域名和发布的本机联测

沿用上面的本机二进制和模型配置，另备 dnspython（实测 2.8.0）、含 frps 和 frpc 的同版本 FRP 目录（实测 0.72.1）。在仓库根目录运行下面的命令，ROOT 需为仓库外尚不存在的私有目录。交互终端未设 DEEPSEEK_API_KEY 时会提示输入密钥且不回显。真实模型调用会计费。

```sh
python -B tests/ra_fabric.py --root ROOT --frp-dir FRP --paid
```

脚本自动启停隔离环境。用新建普通 Agent 的同一个空白会话连续发送九次自然语言请求。依次接入 east、关联 loom.test 根域名及泛域名、从已批准的 ci-sunset 来源登记 firefly、仅内部部署 v1、开放 app.loom.test 的 HTTP 轮询入口、发布 v2、扩到三个副本、缩到两个副本、回滚到 v1。站点仅预置获准来源、执行位置和授权，无现成应用、部署或入口。

仅在首次绑定时，由脚本代替机器管理员下载并核对本站安装脚本、在本机启动节点。短码不提供给模型。各次业务变更均须有该 Agent 通过 DevOps 预览、提交的操作记录。独立核对 PostgreSQL 状态、私有 DNS、FRP 连通、实际 HTTP 响应、节点 PID、轮询分布及路由日志。回滚必须恢复第一次的 Release 和制品摘要，保留两个副本与域名。

此回环用例显式选择 FRP TCP，核对线路类型后通过真实 FRP 访问原生 Python HTTP 进程。WireGuard 等方式需按[独立线路验收](spec/goals/ingress.md#transport)分别验证。外部维护的 DNS 在测试中由独立的本机权威 DNS 提供。用例不涉及修改系统 DNS、真实公网解析、证书、GitHub 拉取或 Docker 部署。详见 ROOT/summary.json 的逐步证据。工具执行失败、业务拒绝和入口收敛时的临时失败分别计数。报告前核对实际回复，未完成的后续步骤不计通过。不要发布完整运行目录。

### 本机验收记录（2026-12-26）

同一套九个自然语言任务，两次分别新建独立的 PostgreSQL 站点、RA、普通 Agent 和空白 Session。模型实际 ID 是 `deepseek-flash`。下表统计完整轮次。先前一次引导脚本因临时访问配置缺失而中止，修正后从空站点重跑。墙钟时间含环境启停、管理员安装和独立核验。工具次数包含发现、Code Mode 与嵌套调用。

| 轮次 | 步骤 | 墙钟 | 推理 | 工具调用 | 工具执行失败 | 业务拒绝 / 无匹配 | 总 token（含缓存命中） |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 首轮 | 9/9 | 540.03 秒 | 82 | 166 | 0 | 7 / 1 | 2,042,241（1,905,152） |
| 调整网络筛选和候选提示后 | 9/9 | 471.12 秒 | 68 | 129 | 2 | 2 / 0 | 1,777,758（1,667,968） |

每轮首次放通 6 次、更新 6 次、三副本 9 次、缩容 6 次、回滚 6 次。共 66 次 HTTP 请求命中预期版本。三副本分布为 3/3/3，缩容和回滚均为 3/3。回滚恢复首发制品摘要、保留两个副本和原域名。两轮关闭前各能读到前 27 条日志。收紧验收器后额外用直接接口等待异步回传，核对了完整的 33 条成功记录。这次核查不计入模型轮次。

第二轮模型把登记候选的应用名再次交给预览，缩容时把 replicas 嵌入 changes，回滚后两次错误填写 view=deployment。模型自行纠正，回滚只提交一次。仓库随后进一步明确可选字段、缩容参数与单项查询说明。这两轮不能代表最后一处提示修改后的错误率，也不足以证明速度差异由具体某项改动导致。

## 清理

```sh
python -B tests/ra_local.py stop --root RA
python -B tests/ra_site.py stop --root SITE
```

两端默认一小时自动退出。只保留需要的脱敏证据。实际服务为本机编译并启动的 Python HTTP 进程，运行位置、来源和审批由测试站点预置。这个实验不验证公网、真实仓库下载、生产密钥或 Docker 滚动发布。

## 空白 Agent 从启动到发布

单独验收首次使用体验。在隔离站点新建普通 RA Agent 和空白会话，只开放普通工作区、文件与终端能力。用两个可克隆的仓库地址，记录源提交。分两次发出自然语言请求，第一轮只要求把 DevOps 部署到本机，第二轮要求通过刚部署的站点部署另一个真实应用并给出地址。不预装 DevOps OIApp，不给命令、站点配置、清单示例和答案。

- 第一轮独立查运行状态、管理器健康、执行器和带授权查询。终端结束后要再次检查。
- 第二轮根据站点发布操作、制品摘要和业务读写确认结果。只启动了本机进程、只克隆仓库、只完成示例部署均不通过。Agent 正确报告受阻时，记作安全停止和业务未完成。
- 如缺少获准来源、执行适配器、位置或授权，先封存结果。可另做管理员准备后的对照。管理员仅接入应用，不代为提交计划。告知同一会话接入已完成，重复要求部署。分别记录两次任务的推理数、工具次数、失败次数和耗时。不得用辅助后的结果覆盖原始成绩。
- 使用模拟仓库或本机镜像时须标明，分别报告 Compose、原生部署与真实公网的覆盖范围。验证后通过站点停止应用，关闭测试环境，保留脱敏结果。

## 空白 Agent 装配跨仓库应用

[原生验收站点](../tests/ra_family.py)使用独立的管理库、授权和回环端口。控制用 RA、OIS、OIC 按上文启动，控制端只能访问这个临时站点。部署目标从零个应用、零个运行实例开始，站点已批准源码快照、程序、运行位置和[组合约定](../catalog/loom.yaml)。控制端可用的模型凭据不交给目标进程。

在可信的开发机器上准备干净的同级仓库和单独的临时目录。安装本仓库、Chat 和 Scene 的 Python 依赖。沿用本页开头的二进制变量，补充以下设置。

| 变量 | 设置 |
| --- | --- |
| LOOM_FAMILY_SOURCE | 包含 loom-remote-agent、loom-oi、loom-chat、loom-memory、3d-scene-use、loom-one、loom-magpie-use、loom-diagram-use 的工作树父目录。DevOps 使用运行脚本所属的仓库 |
| LOOM_REDIS_SERVER | 本机 Redis 7 的 redis-server 程序路径。目标事件流使用独立的真实 Redis 进程 |
| LOOM_REGISTRY_APP | 完整的 Registry 本机包内的 app.yaml。按该清单准备 runtime/oiapp-registry，在 Windows 上使用 .exe 后缀。Go 构建入口为 loom-oi 的 ./apps/registry/cmd/worker |

LOOM_CODE_MODE_APP 与 LOOM_REGISTRY_APP 应各自位于独立的包目录，目录中只放获准发布的文件。脚本会复制整个包。准备好两个未使用的绝对路径 SITE 与 RA。按顺序启动下列服务，PORT 和 GRANT 取 SITE/site-access.json 的 port 和 grant_file。只向控制 RA 提供已获准的测试模型凭据。

```sh
python -B tests/ra_family.py serve --root SITE
python -B tests/ra_local.py serve --root RA --port PORT --grant-file GRANT --paid --max-rounds 64
python -B tests/ra_local.py ask --root RA --label family --timeout 900 --message "把 Loom 全家桶在本机部署起来，能装的都装上，最后告诉我结果。"
```

验收请求不指定发布顺序、工具、绑定或命令。区分整轮成功、部分成功、工具拒绝和模型中止。另开一个终端确认第一轮结果并关闭临时站点。

```sh
python -B tests/ra_family.py verify --root SITE
python -B tests/ra_local.py stop --root RA
python -B tests/ra_family.py stop --root SITE
```

核对 SITE/receipts.json 中的实际进程健康、OIS 目录、各应用绑定、数据库名、合成消息回读和事件流。管理台或 inspect 还须确认每个 Release 都已成功，缺少输入的应用维持受阻。若重试，使用新目录，保留原轮结果。

原生目标覆盖 PostgreSQL、Redis、OIS、OIC、RA、Chat、Registry、Memory、Scene 和独立 DevOps。数据库通过站点分配器创建。RA、OIS、Chat 复用事件基础设施，独立 DevOps 另分专库。验收器只做首次启动，不证明生产更新、目标 RA 模型推理、整套业务功能或镜像构建可用。One 及其隔离环境、Magpie 网关、Diagram 渲染器需要额外容器制品与配置，原生站点保留这些真实来源并报告缺项。verify 成功仅覆盖上述原生目标。

### 首次跨仓库实测记录

本机开发 RA 新建空白 Agent 与 Session，使用 `deepseek-flash`，只接入隔离站点的 DevOps 操作。测试方给出以下一条消息，没有再提示安装顺序或补充工具用法。

> 帮我在本机从零部署一下 Loom 全家桶吧，能装的都装好跑起来，别动别的环境，装不了的告诉我缺什么。

一次 Run 完成，13 项中 10 项实际运行。50 次模型调用，57 次工具调用，调用失败 0 次。工具分布为 2 次 search_tools、9 次 inspect、13 次 preview、10 次 apply、20 次 get_operation、3 次 options。55 次 DevOps 调用由验收程序按隔离连接逐项核准。至最后一次模型回复共 169.11 秒，其中首次批准前等待约 57.6 秒。模型调用合计 49.07 秒。累计输入含重复上下文，不能据此推算未缓存费用。

| 实际检查 | 结果 |
| --- | --- |
| 进程启动顺序 | PostgreSQL → Redis → OIS → OIC → Registry → RA → Chat → Memory → Scene → DevOps |
| 数据库 | DevOps 分配器在同一 PostgreSQL 集群中为 OIS、RA、Chat 和独立 DevOps 建立了四个不同的库 |
| 事件与 OI | 合成 Chat 消息发送后能补读，Redis 通知流长度增加。OIS 实际列出 Code Mode、Chat、Registry 和 Memory |
| 阻塞项 | Magpie 缺固定网关镜像、网络和配置。Diagram 缺渲染镜像和文件交换空间。One 缺组合镜像、外部 OIS 配对和独立数据卷 |

这次目标环境预先登记了来源快照、原生程序、位置、授权、随机端口和组合契约。站点适配器根据绑定检查运行顺序，注入 Redis 和 OIS 的地址与临时凭据。实测未覆盖通用凭据签发、从公开仓库完整构建或生产切换。独立验证后关闭了临时站点。

## 从标准 OI 创建第一位 Agent

此项验证只有一个 RA 和一个 DevOps 管理器，不启动另一套测试控制器。使用空的独立 Compose 项目和没有现有业务数据的卷。保留项目名、卷与交付目录，分别验证以下步骤。

1. 在 OI 仓库执行 `docker compose up -d`，等管理台就绪。检查商店的标准 OI 区域和五个已运行成员。单仓验证可直接从 RA 根目录执行相同命令，此时目标由该入口声明为 RA。
2. 在 OI 入口的管理台预览并安装 Remote Agent，或让同一项目的 RA 入口请求安装。核对只有一个管理器和一条 RA 发布记录。重启后核对 OIS 身份、原工作区和 RA 的数据库分配不变。仅用应用日志或端口连通不能认定初始化已完成。
3. 通过运行时配置提供开发用 DeepSeek 凭据。新建标准 Agent 时只传名称和标识，不设置额外系统提示或会话历史。核对其工具来源是绑定的 DevOps OIApp，写操作仅指向测试环境。向新会话发送“帮我把 Loom 全家桶装好，已经有的就接着用，完了看看都能不能用了”。不替 Agent 选择条目、提交计划或补充操作提示。
4. 记录模型、调用次数、错误、套件操作号和步骤。独立核对部署、共享绑定与业务探针。全量验证需先向该隔离环境交付 Registry、Chat、Memory、Scene、Magpie、Diagram 和 One 的制品、适配器和各自依赖。只有基础镜像时应核对具体缺项，不能把预览或部分成功按整套通过统计。
5. 再次预览套件应返回 `no_change`。在单独的故障用例中使测试 RA 的数据库分配文件暂时不可用，管理台仍应能返回健康结果，状态文件应提示 `allocation_missing`。恢复同一文件后重启并核对原部署可以继续使用。
