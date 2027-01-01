# 应用商店与软件源

## 给操作者和 Agent

用 `inspect(view="store", query="Windows")` 查看已启用源的条目、授权环境和可用节点。查全部时省略 query，按 cursor 翻页。条目的 key 由软件源标识和条目标识组成。同名必须按完整 key 区分。商店负责发现与一次安装的进度，日常运行、发布、回滚仍在应用和环境中进行。

按用户指定的环境预览。没有指定时先看 `recommended_environment` 和 `environment_hints`，有运行记录或关联服务的业务环境优先。推荐仅用于排序，切换环境后要重新预览。`can_manage` 表示有软件源管理能力，各条目的安装条件以预览为准。

整套安装优先选套件，节点准备优先选工具包。商店列表和安装候选先列套件，再列工具包和单项应用。同一环境可以并行预览，但提交安装时要先等上一项结束。若收到 `store_target_busy`，先查进行中的操作，完成后再使用仍有效的计划。

1. 用 `options(intent="install",item="loom/windows-builder",environment="lab",node="win")` 获取候选。运行节点用 `loom/docker-host`，套件用 `loom/loom-full`。环境与节点使用当前可见的标识。环境只有一个满足平台条件的节点时可省略 node。
2. 用 `preview(ref=候选引用)` 查安装、复用、等待和阻塞项。已有健康部署默认复用。明确升级或修复时传 `changes.mode` 为 `update` 或 `repair`。修复不切换应用版本。工具包只补足缺项。不自动重绑共享数据库、事件通道和 OIS。
3. `no_change` 表示已满足。默认任何必要条件缺失都会阻塞整套。只有用户明确同意部分安装才可在套件预览中传 `changes.allow_partial=true`，重新检查 skipped 列表与依赖，再决定是否执行。缺镜像、挂载、可用位置、宿主授权或目标不明确时，按返回的缺项处理。
4. 仅对已确认且 `ready`、`approval=approved` 的原计划调用 `apply(plan_ref=原计划,confirm=true)`。用同一个 `get_operation(operation_id=原操作号)` 等到终态。不要重发安装。最终核对每项状态，`partial=true` 必须说明剩余项目，即使本次批准范围已执行成功也不能报告全套就绪。
5. `history(view="store",environment="lab")` 查询本身份的商店操作。安装记录保留来源、版本和目标。用原应用的 inspect、diagnose、healthcheck 查部署实时状态。已安装记录只证明上次验收，重新预览才能识别配置偏离。

## 从标准 OI 开始

空白机器以 OI 为安装起点。使用标准 OI 的 Docker Compose 入口时默认带上 DevOps，已有服务先核对身份并复用。进入管理台的「应用商店 → 推荐」，选中初始化的环境。按需要选择任意应用或套件，RA 和全家桶提供快捷入口。仅查看此处不安装任何应用。

Agent 用 `inspect(view="store")` 查看 `standard_oi`。该对象仅在有权查看初始化环境、已启用官方源时提供。环境取 `environment`，单独接入 RA 用 `agent_item`，安装全家桶用 `suite_item`。目录缺少相应条目时不提供该入口。用户明确指定其他环境时以指定目标为准。独立安装的管理器继续按可见环境与商店条目选取。

`components` 根据当前环境可见的来源绑定、部署和外部关联动态汇总，按条目完整 key 区分软件源。运行记录标为 `running`，有异常或需核对的部署标为 `review`，外部关联标为 `linked`，缺少可见证据标为 `unknown`。这些字段只描述登记状态。需要实时结果时对相应部署执行健康检查。

预览安装时，若同一环境的官方服务链接指向已接管的单容器部署，且当前身份可见链接、来源和部署，执行器的新鲜核对记录还须与链接实时返回的容器身份、健康状态吻合。此时计划只复用一次，返回 `deployment` 和 `management=observe`，保留现有数据、版本与授权。链接名称、应用名或镜像一致都不足以认定同一实例。已确认归属的实例发生替换、核对失效后，不能再用同一链接绕过核对。独立服务可继续单独选择。此判断不改写共享资源绑定，也不赋予安装、修复或升级权限。

`included` 单独说明标准发行的内置能力。工作区在专用目录提供文件、Shell 和技能。Code Mode 能组合调用已授权操作。DevOps 执行器负责执行构建与部署任务，DevOps OIApp 提供给 Agent 查询、预览、提交和跟踪任务的入口。内置能力不计入应用部署数，当前可用范围以 OIS 的授权和实际调用结果为准。

用所选条目的完整 key 和目标环境获取安装候选。预览先核对可复用的服务，缺少某项依赖且只有一个已授权的可交付提供方时，会将它一并列入计划。存在多个候选或缺少交付条件时，按预览提示选择或补齐。核对整个计划后再提交，单独安装应用无需先装 RA 或全套。重复预览为 `no_change` 时完成，保留原有部署、数据与已接入设备。

## 识别已有服务和新建部署

安装时可在 `changes.placement` 按服务条目 ID 分别传 `{"strategy":"auto"}`、`{"strategy":"reuse","ref":"候选引用"}` 或 `{"strategy":"new"}`。省略时自动装配。查看每步 `placement.options` 和 `placement.candidates`。已明确复用时不补装，明确新建时只使用独立位置，不能原地更新或复用旧部署。无合格选择时先修正阻塞项。来源、清单或位置有多解时仍用 `selections`。升级、修复、工具包与 OIApp 交付沿用各自的操作。

新服务的持久数据和身份由该步的 `placement.state_choices` 单独列出。按 `changes.placement[条目 ID].state_mounts[单元][名称]` 传入[状态选择](runtime.md#placement)。复用运行中的服务会保留其原挂载。

- 看 `steps` 中的实际对象、来源、版本、运行位置和 `hint`。复用健康部署时保持当前版本。环境关联的外部服务只核对运行状态，不改变所有者，也不代表已有连接凭据。实际的依赖绑定仍按应用部署清单和环境共享规则校验。
- 若同一应用有多个可用部署或仓库包含多个清单，按 `candidates` 的名称确认选择。用原候选重新调用 `preview(ref, changes={"selections":{"条目id":"候选ref"}})`，不要用名称代替引用。目标或版本变化时重新取选项。如果只核对环境中某种服务是否已在运行，可以显示所有满足条件的外部实例，不能据此替用户决定具体连接哪一个。
- GitHub 条目按仓库和清单定位，镜像条目按镜像引用定位。没有现成部署时，预览固定来源，列出待创建的位置；确认后才登记、分配和发布。缺少运行节点、服务配置、授权或镜像版本时按步骤分别处理。不能为绕过缺项而更换环境或擅自跳过组件。

## 订阅与版本

DevOps 默认附带 [wyw-ai/loom-app-center](https://github.com/wyw-ai/loom-app-center) 的离线快照。软件源根目录为 UTF-8 的 `catalog.json`。清单声明应用、工具包和套件，引用同源成员，不能下发任意命令。基础仓库可离线浏览。官方服务标识只接受确定的官方来源，第三方软件源使用独立命名空间。

管理员在「设置 → 软件源管理」中添加多个 GitHub 地址，公有库和私有库复用现有 GitHub 接入。Agent 用 `options(intent="store_add")`，再 `preview(ref=候选引用,changes={"url":"https://github.com/owner/repo"})`。可指定 revision 分支或 40 位提交。后续用 store_sync、store_enable、store_disable 或 store_remove 和 source_id。同步时允许改 revision，传空字符串恢复默认分支。变更仍须按同一预览与提交规则执行。

同步会校验来源、提交和目录内容。失败保留已生效快照。同步与移除均不触发安装、升级、卸载或删除数据。更新软件源只改变目录，应用更新来源仍由站点批准。手动变更来源时通过应用详情核对。订阅权限由 manage_store 操作及审批或内置管理台操作员授权决定。其他调用者读取私有源需授予 store_sources 中的源标识。浏览不授予安装权限。

## 标准环境的按需装配

软件源可在 catalog.json 顶层声明 `"recipes":"recipes.json"`。该文件和目录来自同一次检出。标准环境的管理台会列出需要信任的应用、仓库、提交、驱动和运行工具。确认订阅不会启动程序。未声明配方的来源沿用已有环境的镜像或仓库安装方式。

每条配方包含 id、repository、manifest、commit、tree 和 driver。仓库、清单与本源应用一一对应。commit 与 tree 固定 Git 提交和目录树。可选的 inputs 列出清单需要的输入名，sources 仅引用本源或种子提供的构建输入，不会扩展套件。运行工具可声明 runtime，包含 repository、tag 和按 linux-amd64 等平台索引的 assets。每个文件用 name 和 sha256 固定。应用执行入口只能来自受信任驱动。process 驱动还要求每个单元的脚本与清单 native.file 相符，端口与健康检查来自清单。

Agent 使用正常的 options、preview 和 apply。首次预览会下载并校验选中项的源码，预览不注册位置、不启动服务。只有已确认的安装步骤才登记本机来源与运行位置，和安装操作一起提交。不同源同名、清单不符、未知驱动或不可用平台不得覆盖已登记的绑定。管理器重启由已接受的记录和本机缓存恢复，无需再次订阅。同步软件源不自动换掉在用版本。

## 运行契约

- 见[节点与应用适配](store-nodes.md)。运行能力只来自站点已绑定、获准的适配器，软件源从不提交可执行内容。已经满足的组件再验证后复用，缺安装程序应显示阻塞。
- 软件源的安装计划固定目录内容摘要、提交和条目版本。应用子操作还固定已获准来源、修订、目标和摘要，复用普通发布检查和共享依赖装配。不能用相同名字的其他源替代。
- 持久化操作保存在站点 PostgreSQL，独立于浏览器和模型 Run。多副本以操作号竞争数据库锁，先恢复已签收的子操作再推进下一项。宿主检查和安装通过同一个幂等标识确认。响应丢失且无法确认结果时保留 unknown，禁止自动重放。不同环境可独立处理，同环境运行中的安装不能重复提交。
- 方案和分发分离。应用由 DevOps 管理，设备侧 OIApp 与 Bundle 依旧由 OIC 校验、安装和发布实例。Registry 维护制品。商店更新不代表 Registry 变更或任何设备升级。
- 当前支持按需预览、安装、显式更新及修复。自动跨源替换、不可逆数据回收、自动安装全局工具链均不由订阅触发。没有配置适配器的裸机仍需先完成受信接入。

标准安装还可带上运营者提供的本机交付包。用 `inspect(view="store")` 查看 `delivery/` 开头的条目。选择完整标识，例如 `delivery/editor`。本机交付包随安装固定，无法通过同步 GitHub 更新。首次安装按同一软件源内已核准的运行位置查找缺少的提供方。预览中 `requires` 表示需要先安装的条目。已有服务可直接参与绑定。遇到多个提供方时请核对环境绑定，不要凭同名猜测。

完整安装操作的成功回执含 `completion`，说明在 `checked_at` 时间点复用及安装的成员。部分安装、进行中或失败的操作不返回完整核验结果。需要当前状态时以目标部署执行 `healthcheck`，查询该操作的回执。部署就绪与公网访问分开核对，网关列表为空不能推断本机入口关闭。标准 OI 的调用身份可以查看授权范围内的发布步骤，不从构建环境继承管理数据库、事件总线或模型凭据。

## 本机 Executor 与源码配方

标准 OI 安装会将实际处理发布任务的本机执行器登记到当前站点。管理台和 `inspect(view="hosts")`、`inspect(view="builds")` 读取同一条心跳、平台、构建与运行能力。原生部署节点的目标是 deployment。可供下载的构建任务仍须匹配 build-use 声明的目标。不能根据 Docker 客户端、工作区或 OIC 在线推断可以操作宿主。

发布管理员维护 [源码配方](../../../catalog/seed.json)。每条记录绑定仓库地址、提交、源码树、部署清单、项目和受托驱动。同仓的应用可以共享一次取件。在本机交付目录明确提供了同名包时优先使用该包。DevOps 经已授权的 github-use 读取锁定源码，首次登记后复查内容摘要。只将声明的输入全部匹配、单元完整的来源登记为可发布目标。遇到缺少登录、仓库拒绝、内容不匹配和运行输入不完整时分别报告。完成授权后重新启动本机 DevOps，再预览原条目。只允许补入原来不可用的已确认来源，禁止静默改写已有来源和部署。

可信应用可使用 `process` 驱动。在管理员维护的配方文件里，`process` 的键是单元名称。每项提供与清单内 native.file 一致的 Python 脚本路径、可选参数数组和绑定别名到环境变量的映射。参数可引用 `{port}` 与 `{data}`。HTTP 端口和探活路径从单元对应的唯一端点读取。分配凭据通过明确的 `*_FILE` 传递。进程与其他原生应用共享部署账号，只能对可信源码开放。商店条目和 Agent 输入均不能指定可执行程序。

单应用和套件均按部署清单解析依赖、确定顺序及复用条件。资源共享按 share 与能力匹配，指定 allocate 时保留独立分配。依次按 options、preview、apply、get_operation、inspect 核对。预览中有阻塞项时不请求部分安装，除非用户明确选择。构建编译可能需要数分钟，按原操作号跟踪，无需重复提交。

## 容器与 OIApp 混合安装

应用条目通过 `source.package_kind: app` 标记 Registry 交付，包名默认是条目 ID。仓库及包须与同源 registry.json 对应。条目 `requires` 只引用同源应用，按依赖排序并去重。普通服务沿用部署和复用流程。工具包仍描述主机能力。禁止跨源、循环引用和从目录执行命令。

`inspect(view="store")` 查看条目，`options(intent="install",item=完整键,environment=环境)` 后预览。按步骤 `inputs` 中的 key 填入非敏感短标识，例如 `changes.inputs={"notifier":{"agent_id":"assistant-1"}}`。多目标时用 `changes.selections` 选择返回的 ref。安装前可检查目标和来源，无发布、部署或授权副作用。

`registry` 步骤复用推荐版本或构建并上架。独立的 `oiapp` 步骤按平台和摘要安装并核对配置、运行及登记。缺主机绑定、输入、权限或依赖时不启动相应成员。已安装但来源或配置不一致时保留现场。重新预览可复用已成功的步骤，不顺带卸载公共依赖。消费端的授权及业务登录单独验证。

### 安装目标

标准 OI 启动后将已核验的本机 OIC 与本机 Registry 交给安装器，无额外配置的独立包可直接使用。带依赖的成员由受托环境声明运行条件。已有环境可在 `environments.<环境>.store_oic.<主机>` 登记已配对的本机 OIC，沿用 `store_nodes` 和部署权限。候选须同时匹配平台、仓库、包、依赖和允许填写的键。切换目标、授权或来源后需重新预览。多个候选按引用选择，不凭显示名决定。

若本机 Registry 的 `directory` 仅管理器可访问，主机可另设固定 `cache_dir`。按 OIC 运行账号分配独立目录，由管理器持有，专用组仅允许进入。安装时核验 SHA-256 后原子写入同名只读 ZIP，预览和安装共用该路径。OIC 无需读取 Registry 的授权文件。源目录和缓存目录必须分开。

下例中 `demo/reporter` 是目录完整键，`collector` 是本源另一 OIApp。运行时 `peer` 由其经核验的实例引用填入。主机的 `resources` 提供本机配置，目录不能指定路径或可执行命令。

```json
{
  "local": {"host":"box","channel":"worker","binary":"/opt/oi/oic","config":"/etc/oi/oic.yaml"},
  "platform":"linux","arch":"amd64","reader":"company",
  "packages":{"demo/reporter":{
    "package":"reporter","registry":"stable","repository":"https://github.com/example/reporter",
    "requires":["collector"],"bindings":{"peer":"collector"},"inputs":["recipient"],
    "resources":{"本地状态":"ledger"}
  }},
  "resources":{"ledger":{"state_dir":"/var/lib/reporter"}}
}
```

`reader` 对应 OIC 配置的 Registry 读通道；共享本机 Registry 时也可提供受托的绝对 `directory`，以 SHA-256 命名 ZIP。可用 `services.<依赖条目>.deployment` 固定服务部署，并从同级 `config` 注入连接信息。用 `sockets` 将需检查的套接字配置键映射到可公开的提示。选择器只返回节点名、短标识、回执和缺项。配置仅经本机标准输入交付。客户端支持时同时校对安装计划 ID。目标安装后复核摘要、实例修订与 OIS 登记，失败不覆盖其他实例。
