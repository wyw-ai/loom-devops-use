# 服务入口声明、变更与验收回执

**接口与目标约束。** 当前站点适配范围见[网络接入](../../network-providers.md)。 复用[候选变更和操作记录](actions.md)。Agent 通过 `preview` 的 `domain` 或入口参数提供意图。下文的 `preflight` 是对应的管理器内部参数。站点负责提供资源，项目定义可用端点，部署决定如何开放。示例域名仅用于描述配置，实测须换为有权使用的区域。

## 入口与回源生命周期

管理台和 OIApp 对同一份部署使用[八个 Action](actions.md#从网关管理到回滚)。当域名在管理台登记的根域名范围内，发布可使用该站点的默认监听，发布预览返回 `entry_routes`。发布健康通过后，期望路由、部署修订和操作回执在同一事务提交。失败或过期的发布不能抢占入口。已有路由也必须通过候选版本的端点和副本核对。已在站点预配网关的其他域名单独按下文的 `ingress` 资源策略解析。

路由、线路、解析记录分开维护。`inspect(view="network")` 读取实际观测。域名按最长根域、精确名称、一级泛记录的顺序查找。命中泛记录仍检查业务主机名的实际解析，防止漏掉站外设置的单独记录。HTTP 按主机名、最长路径转发，支持升级为 WebSocket。HTTPS 证书通过引用选择。TCP、UDP 声明使用 `unit`、`protocol`、`port`，不接受 HTTP 探针或路径规则，分别按传输协议和端口占用监听。裸 IP 直接选择 edge。原生目标地址和端口取自站点运行位置。不同协议的探针适用范围由[站点接入](../../network-providers.md)说明。

路由归属部署。变更线路或解析导致已有域名切换节点时，要逐项校验受影响部署和节点的授权。发布新版本缺少现有端点、固定权重与副本不匹配、摘除最后一个后端或下线保有入口的部署均应阻止提交。回滚复用历史制品，不恢复当年的副本数和网络配置。`ready` 只代表当前可观测的链路条件满足，宣称公网访问通过需要外部客户端的实际响应。

<a id="transport"></a>

## 管理台与 Agent 共用的线路契约

使用已有的 `options`、`preview`、`apply` 和 `inspect`。已知公网节点时直接查 `line_bind`，新节点可在 `edge_add` 时同时关联环境。路由的 `protocol` 和 `port` 表示终端用户访问方式，`changes.transport` 和 `changes.control_port` 仅用于节点到环境的线路。作用域与运行条件见[连接方式](../architecture/ingress.md#transport)。

1. 查看候选的 `environments`、`transports`、`default_transport`、`direct_environments` 和 `default_control_port`。未要求换方式时省略 `transport`。未要求指定端口时由站点分配，以预览为准。新关联按站点默认值，已有线路保留当前选择。修改原线路可先 `inspect(view="network",environment=...)` 确认影响范围。
2. 例如关联已有节点，在 `preview` 传 `{"ref":"<候选引用>","changes":{"edge":"east","environment":"prod"}}`。若明确要求改用 FRP TCP，向同一结构的 `changes` 增加 `"transport":"frp_tcp"`。其余可选值为 `wireguard`、`frp_websocket`、`direct`，仅限候选允许的范围。直连仅限站点指定的环境，不传接入口。调用者不能提交私网地址、接口名、私钥或代理配置。
3. `preview` 返回 `line` 摘要，包括节点、环境、实际选定方式、分配端口和 `line.affected_routes` 影响路由数。顶层 `affected_routes` 列出受影响的路由引用。`line.control_port` 为主线路接入口，`line.control_ports` 汇总主线路与专线需要开通的接入口。WireGuard 共享一个 UDP 端口，FRP 可能需多个 TCP 端口，直连无需开通隧道。切换时核对 `previous_transport` 与 `transport`，确认允许中断再提交。无差异时 `no_change`，不发起 `apply`。预检后若授权、站点配置或路由发生变化，重新取候选与预览。
4. 操作成功表示登记已提交。再用 `inspect(view="network")` 按同一节点和环境核对线路状态、原因与建议。线路就绪后仍需核验端点、域名与实际请求。待安装、工具或权限缺失、线路不可达等情况都不能宣称外网已经打通。

配置路由、调整解析或随发布创建入口时，若需同时新增主线路或专线，预览和回执通过 `added_lines` 按节点与环境列出本次新增路径的 `transport` 和 `control_ports`。如需其他方式，先单独关联环境或调整线路，再重新预览。

站点已有网关的线路始终只读，`external=true`、`status=external`。站点声明 [外管首选线路](../../network-providers.md) 时，网络目录与路由中的 `lines` 用 `tunnel`、`transport` 表示主用，通过 `standby.tunnel`、`standby.transport` 表示保留的回滚线路。部署路由的 `tunnels` 仅列主用引用。外管线路状态与域名探测结果分别展示。即使上次探测成功，也不能据此推断某条隧道当前已就绪或可自动切换。

<a id="endpoint"></a>

## 应用声明什么

以下是 `deploy/deployment.yaml` 的可选顶层片段。`server` 引用已有 `units.server`。端点的地址由执行器或平台发现，不接受制品指定的外部目标地址。

```yaml
endpoints:
  web:
    unit: server
    protocol: http
    port: 8080
    health: /health
    service: music
    default: true
  admin:
    unit: server
    protocol: http
    port: 9090
    health: /ready
```

- 端点名在项目内唯一。`protocol` 指回源协议，可选 `http`、`https`、`websocket`。`port` 为单元内部端口，范围 1 至 65535。`health` 是只读 HTTP 就绪路径，WebSocket 可用握手前的就绪接口。外网业务验收另用获准探针。
- `service` 是可选逻辑服务标识，缺省用端点名；站点 `endpoint_services` 可按项目覆盖。它只用于 DNS/网关分配和验收证据，不能由入口调用者指定，也不会改变后端选择。
- 最多声明一个 `default: true`。入口省略 `endpoint` 时使用该端点，或唯一已声明的端点。默认端点未获准时阻塞，不能自动换成另一个端点。多个端点无默认时返回可选引用。
- Endpoint 只表达服务能力。项目不能自行把管理面、数据库或调试端口公开。部署计划引用本次制品核验过的声明，后续版本删改正在使用的端点时须提出迁移办法，否则预检阻塞。

## 站点准备什么

管理员一次性登记下列资源。可以导入已有资源或按获准模板准备新资源。接入已有环境先只读发现，核对真实身份、当前配置、所有者和变更范围，明确接管后才允许写入。手写配置和自动控制器不能同时维护同一对象。

| 资源 | 最少登记内容 |
| --- | --- |
| 域名区域与策略 | 权威区、账号引用、允许写入的名称和类型、可用节点、默认节点、公开或认证策略、泛域名和路径的委派范围 |
| Edge 与网关 | 稳定引用、对外地址、监听器、可用协议、可管理的虚拟主机和配置片段、测试与回退方式 |
| 线路 | 来源 Edge、目标环境、直连或隧道、两端执行者与代理引用、共享范围、备用优先级、健康检查。控制口和管理通道不得充当回源 |
| 证书 | 已有证书或自动签发与续期策略、可覆盖名称、验证方式、安装位置、到期阈值。凭据和私钥只在指定执行者可用 |
| 环境与业务 | 可公开的项目与端点、可用副本组、访问控制策略、源站与站外探针、排空超时、发布失败处理方式 |

例如，两个 DNS 账号可分别管理 `canfuu.com` 和 `fnep.plus`。下面是站点侧策略示意，引用的资源已登记。`scope` 按 DNS 标签边界限定名称范围。实际权威区和线路仍须按[节点选择规则](../architecture/ingress.md#selection)核验。

```yaml
zones:
  - name: canfuu.com
    provider: dns-a
    allowed_edges: [beijing, shanghai]
    default_edge: beijing
    policies:
      - scope: "*.dev.canfuu.com"
        allowed_edges: [shanghai]
        default_edge: shanghai
  - name: fnep.plus
    provider: dns-b
    allowed_edges: [beijing]
    default_edge: beijing
```

这些策略只用于解析计划，不会自动创建 `*` 记录、通配证书或泛域名虚拟主机。不同线路优先级必须由环境明确指定。对外地址、网关、证书或线路模板失效时禁止回退到未授权资源。凭据、脚本和原始代理配置不得进入 Agent 的参数或回执。

## 发布时只增加域名

假设站点允许该项目的默认端点公开，且已为目标域名范围设置默认访问策略。使用已有制品的最短路径如下。若要一并构建，改用 `publish` 并将 `release_id` 换成 `revision`。

```json
[
  {"action":"preflight","arguments":{"action":"deploy","input":{
    "project":"music","environment":"polaris-a","name":"music-prod",
    "release_id":"rel-42","ingress":[{"domain":"music.apps.canfuu.com"}]
  }}},
  {"action":"deploy","arguments":{"plan_ref":"plan-42","confirm":true}},
  {"action":"get_operation","arguments":{"operation_id":"op-42"}}
]
```

`ingress` 为非空列表，按下面的规则逐项新增或核对一致性。首建省略时不开通入口，升级省略时保持已有规则。空列表、重复项或与既有规则冲突均拒绝。新增或扩大公网能力时，除发布权外还要检查相同范围的 `set_ingress` 权限。每次执行都复核权限，策略可预先批准限定范围。

同一站点的规范化主机名、外部监听端口和路径共同确定一个入口位置。此契约默认对外使用 HTTPS 443。多个 Edge 是该位置的多份配置，不能各自认领同名同路径。部署只在某台 Edge 绑定了一个地址，也不能据此绕开同一主机在另一台 Edge 上的归属。

| 字段 | 含义与缺省行为 |
| --- | --- |
| `domain` | 必填。规范化为小写 ASCII 域名，国际化名称按 IDNA 转换，去掉末尾根点。允许获准的 `*.apps.example.com`。不接受 URL、端口、IP 或任意正则 |
| `endpoint` | 逻辑端点名。缺省按项目声明推导 |
| `path` | 默认 `/`。按路径段前缀匹配，默认保留原路径。拒绝查询串、歧义转义和路径穿越。不同语义无法在各网关一致实现时阻塞 |
| `access` | `public` 或 `authenticated`。缺省仅采用管理员已明确批准的端点与域名组合策略。缺少默认策略或所需身份验证设施时阻塞。内网端点不创建公网入口 |
| `edges`、`strategy` | 节点引用列表。单节点 `single`。多节点须选 `failover`（有序主备）或 `active_active`（并行接流）或由明确的站点策略提供。缺少健康切换、负载或证书能力时返回缺口 |
| `backends` | 省略时使用该端点的默认就绪副本组。可指定非空的 `{group, weight}` 列表，引用同一部署端点的已登记组。组不重复且成员不交叉，权重为正整数且总和 100。单组可指向稳定单槽位。多组要求网关支持按权重分流 |

域名、路径和访问策略沿用[匹配规则](../architecture/ingress.md#matching)。服务端生成稳定 `ingress_id`，用 `ingress_revision` 标识一份部署的入口集合。一次成功变更只递增一次。副本 IP 变化、证书续期或健康观测不改变业务意图修订，另记有效配置修订和观测时间。

每条生效路由都带站点派生的 `service`。同一主机的一条 DNS 记录可服务多个路径，因此 DNS 计划与业务探针回执记录受影响服务清单；网关配置为每条路由写入服务标记、访问日志字段和内部 `X-Loom-Service` 头。调用者不能在 `add` 或 `update` 中伪造该字段。

<a id="change"></a>

## 给已有部署加域名或单独改入口

以下均为 `preflight` 的参数。提交时只调用 `set_ingress` 并传入获准的 `{plan_ref, confirm:true}`。不重新构建镜像、重启容器或自动授予新权限。

**加一个别名。** 已有 `music.apps.canfuu.com` 对应 `dep-music/web`，为同一端点再增加 `music.fnep.plus`。两条规则各自校验域名、证书、线路与授权，均随同一个端点的副本变化。新域名直接提供服务，地址不重定向。

```json
{
  "action": "set_ingress",
  "input": {
    "deployment": "dep-music",
    "add": [{"domain": "music.fnep.plus", "endpoint": "web", "access": "public"}]
  }
}
```

**改变已有精确入口的规则。** 保留其主机名和路径，用两个公网节点做主备，环境网关再将流量按 90/10 分配到两个组。节点主备和副本组权重互不替代。

```json
{
  "action": "set_ingress",
  "input": {
    "deployment": "dep-music",
    "expected_revision": 2,
    "update": [{
      "ingress_id": "ing-music",
      "edges": ["beijing", "shanghai"],
      "strategy": "failover",
      "backends": [{"group":"stable","weight":90},{"group":"canary","weight":10}]
    }]
  }
}
```

**撤销精确例外。** 先判断是否存在更宽的路由。下例移除后仍拒绝该主机，防止它落到泛域名的门户。

```json
{
  "action":"set_ingress",
  "input":{
    "deployment":"dep-music",
    "expected_revision":3,
    "remove":[{"ingress_id":"ing-music","fallback":"deny"}]
  }
}
```

- `add / update / remove` 至少一项且提供的数组非空。只新增时可省略 `expected_revision`，管理器仍须在预检中锁定观察到的修订。更新或删除时必填，取自 `status.ingress_revision`。同一规则在一份计划内只能涉及一次。
- `update` 按 ID 修改端点、访问策略、节点、策略或后端组，省略项不变，数组完整替换。改域名或路径用同一计划先加后撤，先验证新地址。已有相同规则返回 `no_change`。不能用 `add` 强占别人的主机名或路径。
- `remove.fallback` 默认 `deny`。若移除后会命中更宽规则，管理器保留有归属的拒绝规则和审计记录，直至另行批准释放。`inherit` 必须明确预览将命中的目标及访问权限，并获相应所有者授权。通过新计划引用保留的规则 ID 申请释放。没有更宽规则时，撤下路由并复核默认拒绝。
- 主机名跨部署共享时须由主机所有者明确委派路径。不得通过某条路径变更整站 DNS、监听器或认证。跨部署移交必须由所有者在同一受控计划内核准旧归属、目标归属和切换顺序，普通 `set_ingress` 无权替另一部署解绑。

## 预检、执行与恢复

| 阶段 | 必须发生的事 |
| --- | --- |
| 预检 | 解析权威区、记录集、现有主机及泛域名覆盖、路径、节点、线路、证书和后端组。分别列出创建、复用、切换、保留、撤销、受影响消费者和恢复方案。只读检查不申请证书、不占端口、不写外部资源 |
| 受理 | 依据[原计划去重](actions.md#plan)。除部署外，还须按实际共享对象核对并保留变更权，包括区域与记录集、主机和重叠路径、泛域名范围、网关监听与配置修订、隧道两端及证书。跨项目、跨环境的同一资源使用同一写入方。预检后被占用或人工修改，停止并要求重做计划 |
| 准备 | 保留生效快照，先启动并验证候选后端，准备回源、证书与候选网关配置。对每个节点校验配置、Host、SNI、身份策略和业务响应。签发挑战所需的临时记录单独跟踪和清理。不能提前把正式用户引向未就绪目标 |
| 切换 | 先准备后端和环境网关，再更新公网网关。已有解析或泛解析时，路由启用本身即为流量切换。需要改 DNS 时最后变更记录集，兼顾新旧缓存期间的行为。逐步记录实际修订、操作号和外部回执 |
| 确认 | 从独立公网探针走正常 DNS、TLS 和用户路径，核对应用身份与预期版本，并逐节点验证含备用在内的回源。本地发布完成后，外部线路尚未连通或解析等待收敛时，操作可为 `succeeded`，入口为 `pending`。执行结果不明为 `unknown`，读回实际状态后才能继续 |
| 恢复 | 失败时按已确认的步骤恢复本次改动，保护既有地址与旧版本。逐项核对资源仍归本计划且未被后续修改。DNS 缓存未过期时保留安全的旧路径或明确拒绝。不可证明恢复成功时暂停并告警。恢复成功也要保留本次失败记录 |

每一步先记录意图再调用 Provider。远端执行期间不持有跨网络的长数据库事务。重启后依据持久化操作与真实资源修订恢复，不能用一次数据库回滚代替外部配置恢复。旧执行者失去变更权后不得继续写入。

### 与部署生命周期的联动

- `stop` 停止接新流量并保留地址归属，`start` 等待就绪后恢复。`restart / scale` 只调整后端。`undeploy` 先撤流、排空、复核通配回落，再解除绑定。共享资源仅减引用，外部资源只解绑。对外部解析、未到期的缓存和拒绝规则保留明确责任人。
- 滚动更新先验证新副本再分流，旧副本排空后释放。`rollback` 使用当前获准入口与旧制品核对，端点不兼容时阻塞。单独回退路由要按历史差异重新预检 `set_ingress`，不得重放过期凭据或覆盖其后独立新增的域名。
- 证书续期和隧道修复沿用已批准的维护策略。续期先验证新证书，再切换并逐节点复验。共享线路故障建立一条关联故障并列出受影响部署。应用本身健康时禁止以反复回滚应用来修复网络。

<a id="observe"></a>

## 查询与回执

`discover(query=域名)` 返回可见部署及匹配的精确或泛域名来源。`status` 以项目查端点、以环境查可用域名范围和线路、以部署查 URL 与入口集合。`diagnose` 分层展示 DNS、TLS、公网网关、隧道、环境网关、后端和业务证据。`healthcheck` 执行实际探针，普通查询不触发变更。受保护入口须验证未认证请求被拦截，以及授权探针确实可达应用。

`get_operation` 是执行当时的回执。网络状态后续会变化，应在 `status(target.deployment)` 中看最新的 `ingress_status`、`routes` 和 `public_checks`。原始 `ingress` 只表示期望路由。按域名查询成功的服务会返回路径和已验证的 URL。待验证入口不返回该 URL，停止时为 `disabled`，显式隔离测试为 `local_only`。发生局部停服失败时保留摘流，状态不明时需人工核实。

`get_operation` 的成功摘要示例如下。实际域名、后台成员和诊断信息按调用者授权裁剪。公网地址验证通过后才能标成可访问，泛域名须附本次验证的具体主机名。

```json
{
  "operation_id":"op-42",
  "status":"succeeded",
  "deployment":"dep-music",
  "release_id":"rel-42",
  "ingress_revision":1,
  "ingress":[{
    "ingress_id":"ing-music",
    "url":"https://music.apps.canfuu.com/",
    "endpoint":"web",
    "service":"music",
    "edges":["beijing"],
    "members":["blue","green"],
    "public_check":"passed"
  }]
}
```

失败摘要给出阻塞层、稳定原因码、已生效范围、恢复结果和合法下一步。例如 `domain_conflict`、`ambiguous_endpoint`、`no_route_to_environment`、`missing_capability`、`stale_plan`。不向无权者泄露其他项目身份、内网地址、密钥或完整配置。

<a id="gateway"></a>

## 管理独立网关

沿用八个动作。inspect(view="network") 中 gateways 是已关联实例，available_gateways 是可关联实例。按当前授权显示归属、角色、资源、历史与可选集合。既有 edges、线路与路由反映转发层的配置。环境网关可以没有公网地址。外部线路仍由原站点维护，不能从网关关联状态推断线路所有权。

- options(intent="gateway_attach") 返回可关联实例。preview 传候选 ref 和 changes.resources 数组。空数组只关联，非空逐项预览接管范围。
- gateway_adopt 追加指定范围，gateway_release 归还指定范围。资源键从 adoptable 或 releasable 原样取得，不能猜测或使用通配符。gateway_detach 传空对象，确认后归还本站接管的范围并解除关联。
- 只执行已预览、获准且版本未变的计划。apply(plan_ref,confirm=true) 后以 get_operation 及重新 inspect 核对结果。不可用时区分控制失联、外部变更及真实业务异常。禁止自动解除、重建或覆盖外部配置。
