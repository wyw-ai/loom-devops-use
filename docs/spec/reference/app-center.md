# 应用商店与软件源

## 给操作者和 Agent

用 `inspect(view="store", query="Windows")` 查看已启用源的条目、授权环境和可用节点。查全部时省略 query，按 cursor 翻页。条目的 key 由软件源标识和条目标识组成。同名必须按完整 key 区分。商店负责发现与一次安装的进度，日常运行、发布、回滚仍在应用和环境中进行。

整套安装优先选套件，节点准备优先选工具包。商店列表和安装候选先列套件，再列工具包和单项应用。同一环境可以并行预览，但提交安装时要先等上一项结束。若收到 `store_target_busy`，先查进行中的操作，完成后再使用仍有效的计划。

1. 用 `options(intent="install",item="loom/windows-builder",environment="lab",node="win")` 获取候选。运行节点用 `loom/docker-host`，套件用 `loom/loom-full`。环境与节点使用当前可见的标识。环境只有一个满足平台条件的节点时可省略 node。
2. 用 `preview(ref=候选引用)` 查安装、复用、等待和阻塞项。已有健康部署默认复用。明确升级或修复时传 `changes.mode` 为 `update` 或 `repair`。修复不切换应用版本。工具包只补足缺项。不自动重绑共享数据库、事件通道和 OIS。
3. `no_change` 表示已满足。默认任何必要条件缺失都会阻塞整套。只有用户明确同意部分安装才可在套件预览中传 `changes.allow_partial=true`，重新检查 skipped 列表与依赖，再决定是否执行。缺镜像、挂载、可用位置、宿主授权或目标不明确时，按返回的缺项处理。
4. 仅对已确认且 `ready`、`approval=approved` 的原计划调用 `apply(plan_ref=原计划,confirm=true)`。用同一个 `get_operation(operation_id=原操作号)` 等到终态。不要重发安装。最终核对每项状态，`partial=true` 必须说明剩余项目，即使本次批准范围已执行成功也不能报告全套就绪。
5. `history(view="store",environment="lab")` 查询本身份的商店操作。安装记录保留来源、版本和目标。用原应用的 inspect、diagnose、healthcheck 查部署实时状态。已安装记录只证明上次验收，重新预览才能识别配置偏离。

## 订阅与版本

DevOps 默认附带 [wyw-ai/loom-app-center](https://github.com/wyw-ai/loom-app-center) 的离线快照。软件源根目录为 UTF-8 的 `catalog.json`。清单声明应用、工具包和套件，引用同源成员，不能下发任意命令。基础仓库可离线浏览。官方服务标识只接受确定的官方来源，第三方软件源使用独立命名空间。

管理员在「设置 → 软件源管理」中添加多个 GitHub 地址，公有库和私有库复用现有 GitHub 接入。Agent 用 `options(intent="store_add")`，再 `preview(ref=候选引用,changes={"url":"https://github.com/owner/repo"})`。可指定 revision 分支或 40 位提交。后续用 store_sync、store_enable、store_disable 或 store_remove 和 source_id。同步时允许改 revision，传空字符串恢复默认分支。变更仍须按同一预览与提交规则执行。

同步会校验来源、提交和目录内容。失败保留已生效快照。同步与移除均不触发安装、升级、卸载或删除数据。更新软件源只改变目录，应用更新来源仍由站点批准。手动变更来源时通过应用详情核对。订阅权限由 manage_store 操作及审批或内置管理台操作员授权决定。其他调用者读取私有源需授予 store_sources 中的源标识。浏览不授予安装权限。

## 运行契约

- 见[节点与应用适配](store-nodes.md)。运行能力只来自站点已绑定、获准的适配器，软件源从不提交可执行内容。已经满足的组件再验证后复用，缺安装程序应显示阻塞。
- 软件源的安装计划固定目录内容摘要、提交和条目版本。应用子操作还固定已获准来源、修订、目标和摘要，复用普通发布检查和共享依赖装配。不能用相同名字的其他源替代。
- 持久化操作保存在站点 PostgreSQL，独立于浏览器和模型 Run。多副本以操作号竞争数据库锁，先恢复已签收的子操作再推进下一项。宿主检查和安装通过同一个幂等标识确认。响应丢失且无法确认结果时保留 unknown，禁止自动重放。不同环境可独立处理，同环境运行中的安装不能重复提交。
- 方案和分发分离。应用由 DevOps 管理，设备侧 OIApp 与 Bundle 依旧由 OIC 校验、安装和发布实例。Registry 维护制品。商店更新不代表 Registry 变更或任何设备升级。
- 当前支持按需预览、安装、显式更新及修复。自动跨源替换、不可逆数据回收、自动安装全局工具链均不由订阅触发。没有配置适配器的裸机仍需先完成受信接入。
