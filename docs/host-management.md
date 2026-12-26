# 发现、接管和首次初始化

一个 DevOps 实例对应一套受托管理范围。应用与环境仍分别管理，管理器使用自己的应用、部署和 Release。首次识别、备份、交接和操作记录由独立宿主处理。管理器退出期间可以继续查询交接状态。

## 从 OIS 接入

**只看到 Shell 时先确认谁有运行权限。** OIS 决定调用者可以使用哪个应用。Shell 命令在目标机上仍以该进程原有的操作系统身份运行。若它不能管理指定部署，不要扩大通用 Shell 权限。可请目标机管理员在已有 OIC 上接入下述受限 DevOps 宿主，只开放需要的操作，再让 RA 刷新能力目录。GitHub 授权只解决代码和制品读取。

在 RA 的连接配置中填写 OIS 地址，按该 OIS 的授权流程选择已发布的 DevOps 实例。凭据只交给连接配置。先看已有实例，再看设备管理方是否已经委托指定发布者和目标设备的安装权限。普通消费授权不能代替软件安装或宿主操作权限。如果只有其他应用，不要批准无关实例，不要借用工作区或 SSH。由设备所有者发布已有实例，或完成以下一次性准备。

1. 从经确认的发布渠道核实具体提交和三个摘要。CI 的 `bootstrap.json` 指向设备 Bundle，`devops-host-linux-amd64.zip` 交付独立的 Linux 宿主，`dist/manager.zip` 是可滚动更新的管理器。检查 `bootstrap-SHA256SUMS` 和归档内 `host-release.json`。同源校验文件只能检出损坏，受托清单的钉扎摘要应由独立可信渠道给出。
2. 在目标 OIC 配置 [设备基础源和受托安装](https://github.com/wyw-ai/loom-oi/blob/main/docs/spec/reference/cli.md#bootstrap)。无 Registry 时也可使用这份清单。设备需具备 Python 运行时。只给相应调用者授权目标应用和必要动作。RA 按已授权的 Host 和发布者发现、安装并刷新，成功的安装回执只证明工具已经发布。
3. 在目标 Linux 宿主上，先由设备管理员独立核对宿主 ZIP 的 SHA-256，再解压到单独空目录。归档本身、虚拟环境、配置和运行数据都放在解压目录外。用安装了 requirements.txt 依赖的 Python 执行以下命令。宿主和 OIApp Worker 分开运行，Worker 无需 Docker 权限。

<a id="handoff"></a>
## 已有主机操作能力时的首次准备与交接

在目标 OIS 上先查现成的 DevOps 及设备安装通道。若两者均不可用，仍可由管理员通过已有 Shell 等运维应用委托以下准备。管理员只需开放目标实例的发现和申请，使用者无需提供工具名。没有该权限时，保留原有业务和运行状态，说明需要设备所有者完成哪一步。

1. 明确目标连接、主机和既有部署。按环境范围检查运行版本、入口和旧管理器归属。若只找到候选包或历史发布记录，运行版本仍待核实。
2. 确认宿主归档来源、独立摘要及本机授权文件已就绪。由本机按下节步骤预览、审批、准备并发布 OIApp。不要将连接令牌、私有配置、命令历史或数据库内容返给模型。审批拒绝后遵守给出的操作边界。
3. 按[实例发布与授权](https://github.com/wyw-ai/loom-oi/blob/main/docs/spec/reference/cli.md#local-publication)核对注册及原配对的可见性。管理员按实际需要批准增量授权，旧版 OIS 需要重新配对。刷新目录，确认当前 Agent 可申请或使用目标实例。已有实例缺少权限时不重复安装。
4. 使用 DevOps 的 `inspect` 核对管理范围和授予的业务权限。按[审批和回执](#receipt)完成接管，再由其自身的部署执行更新和复核。没有新版本时如实返回已是最新。无法证明首次交接可维持业务连续性时，保留现状和预览结果，不切换入口或停止原管理器。

<a id="binding"></a>
## 把已发布的实例接到运行中的 Manager

OIS 决定消费者能发现和请求什么。固定消费者可按实例选择 Action，普通消费配对按实例批准。Worker 根据 OIC 已固定的 OIS 编号、实例引用、连接和调用身份查本机授权。Manager 还会核对具体操作、项目、环境和部署。两个 Agent 共用同一消费身份时，这层无法区分它们。如需独立撤销，应分别配对。

在 OIC 所在机器上，以运行 OIC 的服务账号执行以下命令。需要支持 `context.ois_instance_id` 的 OIC、已固定目标 OIS 的连接，以及支持 `interaction.inspect` 的 Manager。使用已核验的宿主发行包。设备基础 Bundle 的默认配置无需手填调用方。

```sh
python -I -B host/oi_binding.py bind --oic-config "$OIC_CONFIG" --grant-id "$GRANT_ID" --home "$LOOM_DEVOPS_HOME"
```

- 运行中的本机快速安装会自动提供当前端口和专用 OI 授权文件。其他安装将 `--home "$LOOM_DEVOPS_HOME"` 换成 `--port "$MANAGER_PORT" --grant-file "$MANAGER_GRANT_FILE"`，文件须与已获准的 Manager 主体对应。管理台登录凭据和 OIS 管理凭据不用于此处。
- 配对编号取自原消费者目录。固定消费者将 `--grant-id "$GRANT_ID"` 换为 `--consumer-env "$CONSUMER_ENV_NAME"`，传变量名称。非默认连接指定 `--connection`，改过实例名指定 `--app`。此命令只绑定该消费者。OIC 回执描述预期身份，无法证明 OIS 已允许消费。
- 默认只开放 `inspect`。增加动作需显式指定 `--actions inspect,history` 等清单，变更已有记录需附 `--replace`。命令先通过回环连接验证 Manager 的只读查询，成功后原子写入 `~/.loom-devops-oi/<OIS编号>.<实例引用>.json`。如 Worker 配置了绝对路径 `binding_file`，命令也要传 `--file` 指向同一文件。使用专属目录和受限文件权限。显式配置 `allowed_callers` 时沿用固定名单，空名单也不会读取动态绑定。迁移时先核对已有调用方并切换实例配置。
- 用原 RA 连接再执行 `inspect` 核对已知应用和版本。仅有绑定成功回执无法证明 Agent 可调用，空清单也无法证明有发布权。启动自更新前还应验证宿主和管理器的授权。旧管理器仅提供旧动作时，先走下文的只读接入。
- 撤销时执行 `python -I -B host/oi_binding.py revoke --oic-config "$OIC_CONFIG" --grant-id "$GRANT_ID"`。指定连接、实例和文件的方式与绑定相同。离线时可用 `revoke --file "$BINDING_FILE" --grant-id "$GRANT_ID"`。存在同名的多个连接时需按连接撤销。下一次调用生效，已受理的任务仍需按原操作号跟进。

| 结果 | 处理 |
| --- | --- |
| 消费目录没有实例或动作 | 核对 OIC 发布状态和原消费者的 OIS 授权 |
| `BINDING_REQUIRED`、`BINDING_MISMATCH` | 核对当前发布回执、OIS 编号、端口和 Worker 配置 |
| `ACCESS_DENIED` | 核对调用主体和所请求的 Action，避免重复安装 |
| `MANAGER_GRANT_DENIED`、`HOST_GRANT_DENIED` | 分别核对管理器的业务权限或宿主的接管授权，重复批准 RA 工具无效 |

<a id="prepare"></a>
## 本机准备入口

既有管理器可先只读接入。准备机上能读取原状态目录，服务管理器注入原 LOOM_DEVOPS_DATABASE_URL 及已批准的 actor 对应环境变量。该变量须与本机专用 Manager 授权文件一致。只读时不填 project 就不访问 Docker。管理器离线仍可按原身份查看数据库台账，健康状态为未核实。无法核对身份时停止，不能另建空库替代。

对已批准的消费配对，在相同的目标 OIC 上查预期身份。按此设备实际配置替换连接、实例和授权编号。不要用 OIS token 替代 grant-id。

```sh
umask 077
oic --config "$OIC_CONFIG" --json app publication loom-devops --package loom-devops --connection default --grant-id "$GRANT_ID" > /srv/devops-control/publication.json
```

在 access 中引用本机生成的回执。准备入口推导实例和调用者，核对部署、连接和包名。仅在新实例准备阶段可使用明确标记待安装或待创建的回执，实际授权需在发布后复核。预览到应用之间若目标或身份变化，需重新确认。宿主请求、回执、策略和凭据用绝对路径，放在服务账号持有的 0700 专用目录，文件权限 0600。以下为 `/srv/devops-control/request.json` 的只读示例。

```json
{
  "version": 1,
  "archive": "/srv/kits/devops-host-linux-amd64.zip",
  "sha256": "<经独立核验的宿主 ZIP 摘要>",
  "host_port": 18894,
  "access": {
    "publication_file": "/srv/devops-control/publication.json",
    "actions": ["inspect", "history"]
  },
  "target": {
    "mode": "adopt",
    "site": "/srv/old-devops/state",
    "actor": "<已授权的原有管理主体>",
    "port": 8850,
    "agent_grant_file": "/srv/devops-control/manager.token"
  }
}
```

从已核验的解压目录预览。核对 commit、manager_sha256、host_actions 和 handoff。确认后用输出的 fingerprint 准备文件并在本机回环启动稳定宿主。

```sh
REQUEST=/srv/devops-control/request.json
python -I -B host/prepare.py "$REQUEST"
python -I -B host/prepare.py "$REQUEST" --apply "$FINGERPRINT" --serve
```

此处的 `--apply` 只创建同级 prepared 目录。目录内含 policy.json、oiapp.json、独立宿主凭据及配置核对记录。不会启动 Compose、停止旧端或修改既有授权。移除 `--serve` 可只生成文件。后续用 `python -I -B host/prepare.py "$REQUEST" --serve` 在前台重启，沿用同一操作日志。不要在运行中覆盖 prepared。只读转接管应由管理员在独立目录重新预览，先停止旧的只读宿主适配器再切换，保留旧材料。每个管理范围仅运行一个写入进程。

在已授权的 OIC 上，首次建立新实例可用下列固定安装入口。现有实例先核对版本、权限和原配置，不重复创建或覆盖已有调用者。新宿主与基础 Bundle 内的应用清单和 Worker 字节一致。接入后再核对 OIS 发布状态及允许的动作。

```sh
oic --config "$OIC_CONFIG" install "$PWD/app/app.yaml" --run --name loom-devops --input @/srv/devops-control/prepared/oiapp.json --dry-run
# 核准预览的应用包摘要后再执行，APP_SHA256 与宿主 ZIP 摘要分别核对。
oic --config "$OIC_CONFIG" install "$PWD/app/app.yaml" --run --name loom-devops --input @/srv/devops-control/prepared/oiapp.json --sha256 "$APP_SHA256"
oic --config "$OIC_CONFIG" app publication loom-devops --connection default --grant-id "$GRANT_ID"
```

核对 published、registered、instance_ref 和 expected_identity 后，先从原配对刷新目录。若普通实例已发布但原配对看不到，管理员可在 [OIS 增量授权流程](https://github.com/wyw-ai/loom-oi/blob/main/docs/spec/reference/cli.md#local-publication)核对主体、实例和动作。仅将前一步的 scope 对象保存为 scope.json。授予新实例后仍受本机调用方策略约束。

```sh
ois --config "$OIS_CONFIG" extend-grant "$GRANT_ID" --input @scope.json --dry-run
# 仅在授权管理员批准同一主体和动作范围后，使用该次预览返回的修订。
ois --config "$OIS_CONFIG" extend-grant "$GRANT_ID" --input @scope.json --revision "$REVIEWED_REVISION"
```

让原调用方刷新目录，按新实例的实际来源调用 `inspect(view="system")` 和 `inspect(view="inventory")`。若宿主尚未连接、身份不匹配或返回不明，保留原组件并排查，不换另一个授权主体重试。

### 准备可审批的接管或初始化

在新的请求中为 access 增加 intent，已有系统填 adopt_system，空系统填 initialize。actions 至少包含 inspect、options、preview、apply、get_operation。宿主只开放选中的系统操作，管理器按原有权限校验日常操作。准备入口不提供免审批选项。

- 旧版接管在只读 target 上补充下例的 project、container、ports、home、bindings。核准额外挂载后再逐项写 mounts。actor 未获自管目标范围时返回 self_grant_required。若确实允许该主体管理管理器自身，管理员可在 target 显式设置 register_self_for 为同一 actor，接管获批后仅补入自身项目、来源、环境和部署范围。原主体仍须具备相应操作与审批权限。
- 空系统用独立 target，包含 mode、project、empty_project、port、pg_image、redis_image、agent_grant_file。该授权文件提前由本机管理员准备。PG 和 Redis 镜像必须已在本地并按实际镜像 ID 指定。禁止沿用旧状态路径。
- 上述两种变更均要求授权使用本地 Linux amd64 Docker。首次初始化还需 Compose。预览返回 build_required 时，可用 `python -I -B host/prepare.py "$REQUEST" --build "$FINGERPRINT"` 构建固定的 Dockerfile.cluster，核对输出的镜像 ID 后写入 target.runtime_image，再次预览。构建要求基础镜像与依赖源或缓存可用。已有独立核准的本地镜像时可直接指定其 sha256 ID。构建不启动容器集群。
- 管理器 ZIP、版本和来源来自核准的交付。私有仓库先用 [github-use 获取安装包并绑定独立更新来源](update-sources.md#github-use)。把示例来源写在管理员请求的 `target.upstream` 中，设置安装身份后默认由 DevOps 构建。未指定安装身份的宿主可使用公开 GitHub Release，或指定同仓库、同分支、同制品的受信 CI inbox。接管前再次核实实际制品。分支已前进且内容改变时需要重新准备对应交付。handoff 中的缺项必须在业务操作前补齐，准备和交接分别验收。

### 手动策略及授权边界

已经维护独立策略的管理员可直接从解压目录执行 `python -B -m host.lifecycle /srv/devops-control/policy.json`。自动准备的场景使用 `/srv/devops-control/prepared/policy.json`。定期备份策略目录、操作日志及恢复材料。

以下为策略结构示意，尖括号内容由本机管理员替换。未授予写入意图时只读。不要把示例中的名称当作真实归属证据。若原主体缺少自管范围，手动策略同样要求管理员显式设置 target.register_self_for。

```json
{
  "version": 1,
  "port": 18894,
  "callers": {
    "operator": {
      "token_file": "/srv/devops-control/operator.token",
      "actions": ["inspect","options","preview","apply","get_operation","history"],
      "intents": ["adopt_system"]
    }
  },
  "target": {
    "mode": "adopt",
    "project": "<已核验的 Compose 项目>",
    "service": "manager",
    "container": "<单个现役管理器名称>",
    "port": 8850,
    "ports": [8851,8852],
    "nodes": ["a","b"],
    "site": "/srv/old-devops/state",
    "home": "/srv/devops-pairs",
    "actor": "<已有的管理主体>",
    "bindings": {"production":"a,b"},
    "mounts": [],
    "runtime_image": "sha256:<本地镜像摘要>",
    "package": "/opt/loom/dist/manager.zip",
    "version": "<版本>",
    "sha256": "<manager.zip 摘要>",
    "upstream": {
      "kind":"github_release","repository":"https://github.com/wyw-ai/loom-devops-use",
      "ref":"main","manager":true,"artifact":"manager.zip"
    },
    "allow_management_pause": false
  }
}
```

- 旧系统必须是单个使用宿主网络的 Compose 管理器，有既存 PostgreSQL 身份、同路径绑定的状态目录、明确的管理端口和逐项核准的额外挂载。每个已有环境都要给出执行节点归属。注入 LOOM_DEVOPS_DATABASE_URL、LOOM_RESTORE_DATABASE_URL、LOOM_BUS_REDIS 和原有授权配置要求的环境变量。只备份本身份记录，保留旧容器和原配置。首次交接固定端口会短暂停止管理服务，默认阻断。只有已安排管理窗口且业务独立时，才能在宿主策略启用 allow_management_pause。
- 恢复演练使用 `LOOM_RESTORE_DATABASE_URL` 指向独立空库，例如 `devops_rehearsal`。它的数据库名必须与备份来源不同，即使在不同主机或端口上也一样。目标已存在 `loom_devops` schema 时同样会报 `empty_restore_database_required`。遇到此错误请另选空库，保留原库。演练事务最终回滚。
- 空环境首次安装使用 mode 为 initialize 的独立策略，指定新 project、empty_project 为 true、port、version、sha256、upstream、runtime_image、pg_image 和 redis_image。三个镜像使用已核验的本机 sha256 ID。agent_grant_file 指向本机专用的 Manager 凭据文件，与 OIApp 的 grant_file 一致。使用独立随机值，长度 32 到 256，只使用字母、数字、短横线和下划线，不得与宿主或 OIS 共用。不要指定旧状态路径或容器。调用者意图改为 initialize。项目、卷、网络或端口冲突时停止。已有系统身份损坏或查不到时不能自行转换成空环境。
- OIApp 的本机配置使用 port 和 host_port 分别指向 Manager 和独立宿主。使用发布回执时，准备入口生成的 oiapp.json 通过 binding_file 引用同目录的 binding.json。每个调用者分别引用 Manager 授权文件和独立的宿主授权文件。设备安装授权、宿主操作授权、日常发布授权分别校验。凭据、数据库地址、命令和挂载路径不得进入模型参数。

<a id="receipt"></a>
## 从预览到回执

在 [八个 Action](spec/reference/actions.md#system-lifecycle) 中先观察，再取候选。核对变更目标和影响后，管理员在宿主上对同一 plan_ref 先执行 review，再决定是否 approve。

```sh
POLICY=/srv/devops-control/prepared/policy.json
python -B -m host.lifecycle "$POLICY" review "$PLAN"
python -B -m host.lifecycle "$POLICY" approve "$PLAN"
```

审批本身不会启动变更。调用者在十分钟内重新查询计划，获准后提交同一个 plan_ref。明确授予无人值守权限时，可在调用者的 preapproved 中逐项列出已允许的意图。预检条件、凭据或现场变化时旧批准失效。提交超时沿原引用查进度，不能换计划盲重试。操作达到 unknown 后，人工核对宿主交接日志、执行权、入口与数据库事实，不能自动重放或擅自恢复旧写入者。

接管完成后，用 self_deployment 按[真实来源与版本](update-sources.md)检查新提交。通过常规发布与回滚更新管理器。稳定宿主、数据库大版本和业务应用各自独立更新。查看 [多副本运行说明](self-host.md#cluster)。
