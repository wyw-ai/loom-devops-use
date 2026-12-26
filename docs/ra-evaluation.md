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
