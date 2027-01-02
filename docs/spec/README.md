# Loom DevOps 目标规范

[应用文档发现](reference/documentation.md) · [Goals](goals/acceptance.md#documentation)

本规范定义开发目标与验收依据。业务 Action、开发文档查询和[应用部署约定](../application-deployment.md)共同约束应用接入、发布和维护。管理器和 OIApp 的已实现范围、限制与验收入口见[运行说明](../running.md)。示例中的资源标识和容量只用于说明。

| 要解决的问题 | 阅读位置 |
| --- | --- |
| 如何同时保留独立登录和 Loom Login，区分用户与 Agent 的权限 | [身份与授权](architecture/console.md#loom-login) · [登录验收](goals/acceptance.md#loom-login) |
| 如何识别已有主机和部署、接管 OIS 设备并在原会话中继续扩容 | [主机目标](goals/acceptance.md#hosts) · [设备、执行器和接入任务](reference/hosts.md) |
| 标准 OI 如何添加 RA、复用已有环境，怎样安装应用、工具包和套件 | [验收目标](goals/acceptance.md#app-center) · [操作流程与混合安装](reference/app-center.md) · [节点与来源](reference/store-nodes.md) · [官方目录](https://github.com/wyw-ai/loom-app-center) |
| 如何发现构建节点、构建桌面软件并分发文件 | [交付目标](goals/acceptance.md#build-use) · [节点、执行与制品](architecture/builds.md) · [Agent 与管理台](reference/actions.md#build-use) · [四个交付场景验收记录](../lifecycle-verification.md) |
| 如何通过已有运维能力只读接入旧版，再接管 DevOps 或首次初始化 | [首次准备与交接](../host-management.md#handoff) · [验收条件](goals/acceptance.md#system-lifecycle) · [管理归属和执行权](architecture/deployment.md#system-lifecycle) · [宿主操作](reference/actions.md#system-lifecycle) |
| 怎样装配 Registry，从源码构建 OIApp 并发布受影响的 Bundle，保持设备不变 | [分发验收](goals/acceptance.md#distribution) · [制品与推荐版本](architecture/distribution.md) · [批次与依赖归属](architecture/deployment.md#distribution) · [Agent 操作](reference/actions.md#distribution) · [站点与 CI](../registry.md#setup) |
| 同一仓库如何交付多个服务，如何从主干构建更新指定部署 | [站点接入与制品清单](../update-sources.md#server-ci) · [交付与发布分工](architecture/deployment.md#sources) · [检查结果与更新步骤](reference/actions.md#updates) · [来源与更新验收](goals/acceptance.md#updates) |
| 已有 Caddy、Nginx 如何登记、接管和归还 | [网关归属验收](goals/ingress.md#ownership) · [网关分工](architecture/ingress.md) · [交互契约](reference/ingress.md#gateway) |
| 页面与对象如何对应，如何验收从接入到回滚 | [管理台入口与应用详情](architecture/console.md) · [跨入口验收](goals/acceptance.md#console) |
| 如何按 N 个副本滚动，交接发布权，检查执行器 | [运行边界](architecture/distributed.md#replica-set) · [故障验收](goals/acceptance.md#replica-set) · [操作](reference/actions.md#replica-set) |
| 怎样部署 DevOps 自己、更新期间如何继续接收请求 | [Compose 启动与自更新](../self-host.md) · [活动版本与执行权](architecture/distributed.md#local) |
| 多台管理器怎样交接，跨主机如何防止重复执行 | [多副本与执行权](architecture/distributed.md#cluster) · [跨主机目标](architecture/distributed.md#topology) · [故障验收](architecture/distributed.md#tests) |
| 第一次拿到仓库，如何让 Agent 独立启动并证明能发布 | [本机启动](../running.md#local-start) · [引导边界](architecture/deployment.md#bootstrap) · [首次启动验收](goals/acceptance.md#bootstrap) |
| Agent 要查、发布或恢复时，该调用什么、需要什么权限 | [面向任务的 Action 与内部授权](reference/actions.md) |
| 空白会话能否完成部署、遇到歧义能否停下 | [八个原场景、资源装配与网页验收](goals/acceptance.md#cold) · [本机运行](../ra-evaluation.md) |
| 给 Polaris-A 的服务指定一个域名，什么情况下算成功 | [公网交付与映射验收](goals/ingress.md) |
| 多个根域名、公网节点、环境和副本怎样组合，由谁分配流量 | [入口拓扑与路由规则](architecture/ingress.md) |
| 如何选 WireGuard、FRP 或直连，怎样验证切换与长连接 | [线路选择](architecture/ingress.md#transport) · [操作参数](reference/ingress.md#transport) · [151 与 Polaris-B 验收](goals/ingress.md#transport) |
| 怎样声明端点、加域名、覆盖泛域名或切换线路 | [服务入口契约](reference/ingress.md) |
| 如何发现同仓应用、推断清单并跨仓共享依赖 | [当前目标](../goal-shaping/current/loom-devops-use/design.md) · [v2 应用清单和运行契约](reference/runtime.md) · [组合约定](../../catalog/loom.yaml) |
| 如何指定复用或新建，保留数据与设备身份 | [逐项选择](reference/runtime.md#placement) · [商店预览](reference/app-center.md) · [验收](goals/acceptance.md) |
| 如何验证部署后能玩、换会话还能继续、维护失败能恢复 | [Minecraft 全流程验收](goals/minecraft.md) |
| 谁掌握部署状态，谁能动容器或应用实例 | [部署对象、拓扑与执行权](architecture/deployment.md) |
| 应用如何自带维护办法，怎样升级独立的上游依赖 | [应用接入与维护](reference/projects.md) |
| 首次安装、跨主机故障和回退怎么验 | [完成标准](goals/acceptance.md) |
| 如何分发 Chat 多身份网关、隔离受信宿主权限 | [网关发布和接入](../official-services.md#chat-gateway) |
| 要修改哪个模块 | [仓库布局](../../README.md#代码归属) |

## 设计目标

[GitHub 接入和构建](goals/acceptance.md#github-use)要求管理台与 Agent 复用同一份来源和发布记录。匿名用户可以接入公开源码，私仓按地址匹配个人或组织安装，也可使用本人授权。普通应用优先由 DevOps 构建，有现成 GitHub Actions 的项目可以选择取件。官方服务的持续更新使用独立的只读授权或已核验的交付通道。

[应用和环境的两种视图](architecture/deployment.md#views)共享一份状态。[资源装配](reference/runtime.md#assembly)应让 Agent 只给出应用和目标环境就能获得确定方案。授权、容量、依赖健康、持久数据和影响范围有疑问时必须在动手前停下。

**用户说出想改变什么，系统补齐可确定的事实。** 管理台从应用、环境、构建中心、制品仓库、下载中心、根域名管理和网关管理进入，列表和详情都在右侧。部署承接应用与环境之间的长期运行关系，资源通过提供、分配和绑定进入应用。制品仓库统一追溯文件、镜像、OIApp 与 Bundle 的 Release 和使用方。新会话应能在没有站点手册、示例 ID 或预置任务提示的情况下找到可执行方案，遇到多解只问影响结果的问题。见[八项冷启动验收](goals/acceptance.md#cold)和[发布边界](architecture/deployment.md)。

1. 同一管理台能展示不同应用、多个环境以及独占、共享、外部依赖。操作者可以沿记录查到执行主体、制品、变更原因和恢复点。
2. 发起者离线不影响主机完成已受理的安全步骤。已结束的发布有明确结果，发布后的故障单独记录。
3. 应用可以独立发布和维护。源码、镜像、OIApp 包和运行环境各有版本，一个变化只影响确实依赖它的部署。
4. 权限按部署与动作授予。接入 DevOps 不会自动取得宿主机、工作区、外部账号或其他应用的管理权。
5. **Agent 用少量调用完成任务。** 已知目标时一次查询可得状态和下一步。已有版本的部署只要求提供一次业务参数，按预览确认，断线后查原操作。Agent 不需要分别管理容器、安装包、设备与数据卷。
6. **新增应用只交付自身差异。** 运行位置、资源需要、依赖关系、检查与恢复条件都能由应用声明。相同应用可按授权使用独立桌面、共享环境或已有设备。不得给管理器增加应用名分支。
7. **维护不丢失使用者的成果。** 运行实例重建后保持原有数据归属。升级应用包不应连带重建健康的依赖。下线消费者不删除其他应用的共享资源，程序回退不擅自恢复旧数据。
8. **指定域名即可交付服务。** 站点预先配置网络资源和授权。发布时根据目标环境、域名和项目端点解析访问路径，外网验收通过才报告公网可用。未申请入口的部署默认保持私有。
9. **入口与版本可以独立变化。** 换域名、加别名、调整线路无需重建应用。副本滚动、重建、扩缩容无需改域名。操作者能从一个地址追到实际副本，也能从一条共享线路查到受影响的入口。
10. **每对公网节点与环境独立选择回源方式。** 新建默认 WireGuard，支持 FRP TCP、FRP WebSocket 和受信直连。已有选择保持不变。更换线路时先说明对路由和长连接的影响，未经授权不得自动换协议或改动运维通道。
11. **主干自动构建，站点按需发布。** 官方服务从 `main` 交付。同一提交的多份制品分别签收、检查、发布与回滚。管理台和只获 DevOps 授权的 Agent 可独立更新指定部署，包括管理器自身。检查不改变运行版本，每份 Release 保留当次可核验的出处。缺证据、未绑定和检查失败都应如实说明。
12. **分发与设备升级独立授权。** 人和 Agent 能看清受管 OIApp 的来源、候选平台、受影响的 Bundle 和每项回执。站点按实际依赖重建，确认后上架。设备保留原版本、实例和权限，另行决定何时安装或升级。

管理台和 OIApp 共用同一套候选、预检、受理和追踪逻辑。管理器内部保留细粒度的执行授权。站点通过[网络接入配置](../network-providers.md)限定管理范围。服务可独立部署，线路离线期间显示待验证。已接入的资源与待验收的拓扑见[公网交付验收](goals/ingress.md)。
