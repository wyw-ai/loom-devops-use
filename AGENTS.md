# 在本机运行 Loom DevOps

为应用编写或修改 `deployment.yaml`、Compose、Dockerfile 或共享依赖时，先看仓库和运行位置说明。目标实例的只读 `docs(doc="guide")` 一次返回常用开发与发布约定。浏览目录用 `docs()`，离线可用 `python start.py call docs`。已有足够依据就继续，有具体缺项再按目录传 `doc` 与 `section` 读整节或按 `query` 搜索。查实际环境用 `inspect`，仅编写文件时不提交部署。

用户要求双副本、管理器故障接管或跨进程发布时，先读[双副本启动与接管](docs/self-host.md#cluster)。新站点使用 `docker compose -f compose.cluster.yaml -p loom-cluster up -d --build --wait`。已有站点先核对配置与项目名。例行更新通过站点发布自身，断开后查原操作。不要把故障演练用于正式站点。

用户要求单机常驻部署且目标已提供 Docker Compose 时，先阅读 [Compose 首次安装与自更新](docs/self-host.md)。首次执行 `docker compose up -d --build --wait`。更新管理器用已批准的发布包走 DevOps 自身的更新流程。不要在普通更新时重建正在接流量的入口。

本机快速体验时，在仓库根目录用普通用户执行 `python start.py`。需要 Python 3.10+（含 venv 和 pip）。Linux 或 macOS 也可用 `python3`。首次启动会下载缺少的依赖。想把下载和状态放到其他盘，先设置 `LOOM_DEVOPS_HOME` 为仓库外的专用空目录。以后沿用同一路径。

- 只检查现状可运行 `python start.py doctor` 和 `python start.py status`。读 stdout 的 JSON。只有 `status=ready` 才报告已就绪，使用返回的 `url` 打开管理台。失败时按 `code` 和 `hint` 排查，保留原站点。
- 用户要求验证首次发布时执行 `python start.py demo`，会自动启动站点并发布仓库自带的 hello。以 `example.status=verified` 和 `example.url` 为准。重复执行复用正在运行的版本。
- 用 `python start.py schema` 查看 Action，`python start.py schema options` 看参数，`python start.py call inspect` 看现场。JSON 可通过 `python start.py call options -` 从标准输入传入。变更前根据候选预览和确认，提交后按操作号跟进。
- `login_file` 供本机用户登录，`oi.grant_file` 供受信 OIC 配置。CLI 自动使用授权，不在聊天或日志中输出文件内容。用户仅要求本机启动时，无需配置 RA、OIS、公网或生产库。
- `python start.py down` 停止这个站点并保留数据。离线、空站点及接入真实应用见 [运行说明](docs/running.md#local-start)。

## 接着用这个站点发布其他应用

留在 DevOps 仓库，沿用启动时的用户与 `LOOM_DEVOPS_HOME`。CLI 自动完成本机认证。先用 `python start.py call options` 查找获准来源与位置，按需按应用名查询并翻页。已部署时用 `inspect` 查版本与健康。已有来源首次发布选择 `launch`。新 GitHub 仓库只登记选 `github_register`，同时上线选 `connect`。按[契约](docs/spec/reference/actions.md#github)预检。默认由 DevOps 构建。私有仓库请操作者通过已绑定的 RA 或管理台连接 GitHub，勿索取或传递令牌。

若没有匹配项，向站点管理员说明仓库、预期运行环境和所需的来源、运行位置或授权，请对方核准。未授权与未配置在调用侧可能表现相同。不要读取站点内部配置、凭据或改写授权来补齐候选。不要改用示例应用、绕过站点直接启动业务进程或将克隆成功当作发布。

获得唯一获准目标后，按 `preview → apply → get_operation → inspect` 核对操作结果。PowerShell 可用 `'{"intent":"launch"}' | python start.py call options -` 传入 JSON。访问地址只从已核验的入口或已公开的应用信息取，缺少时说明需要确认的入口。

## 检查并更新已有部署

先用 `inspect(deployment=…,updates=true)` 核对运行出处、更新来源和候选。只要求检查时到此为止。旧包没有证据时说明未核验。未绑定、仅手工登记、检查失败或仓库分歧时按[状态说明](docs/spec/reference/actions.md#updates)处理，不把已登记版本当成上游最新版。

已有部署返回 `consistency` 时先检查 `blockers`。有差异时报告具体单元，核对过期时请执行宿主刷新。历史仓库地址仅用于追溯，不能直接作为自动更新依据。部分接管的组合禁止整组覆盖，按已经独立的应用分别检查。参见[已有部署核对](docs/update-sources.md#existing)。

用户要求更新且有可用候选时，用 `options(intent="update",deployment=…)` 核对来源、原 Release 和目标。用本次 `ref` 和检查所得的 `revision`（取 `candidate`）预览，确认获准后再提交。若候选变化，重新检查。跟进原操作并核验版本、出处和健康。回滚选择 `rollback` 候选中的原 Release。管理器自更新同样处理，CI 收件不代表上线。

## 关联公网节点与环境

先查 `inspect(view="network")`。调整线路用 `options(intent="line_bind")`，按返回的节点、环境和可选方式预览。新关联默认用 WireGuard，沿用已有线路时省略 `transport`。只开放 TCP 的站点可显式选择 FRP TCP 或 FRP WebSocket。私网直连仅限已登记的环境。首次用 Compose 启动 WireGuard 时，按[回源方式与端口](docs/edge-setup.md#transport)选对应的覆盖文件。

切换前核对受影响路由、长连接和所需端口。切换后查两端线路和入口状态，再用实际请求核验。安装命令由操作员在公网节点执行。不要把安装命令、节点身份或私钥放进模型上下文。
