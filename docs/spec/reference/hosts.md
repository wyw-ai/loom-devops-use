# 主机、环境和接入任务

OIS 提供设备身份、连接和已发布能力。DevOps 持有纳管关系、用途、维护状态、环境成员和任务。设备关联按 OIS 实例和 Host ID 核对，名称、IP、执行器进程或副本不能代替身份。发现不会隐式纳管。移出一个环境不能删除 OIS 设备或影响其他环境。

## 控制和执行

新机主动向控制端报到，不要求入站 SSH、共享管理目录或直连管理库与 Redis。新机脚本、OIS 导入和离线引导共用接入任务。入口短期有效，执行器用独立的持久身份恢复。命令只交给操作者，事件、历史和通用清单不可携带长期凭据。断线不能打断现有业务，新投放要求最近的执行器心跳、匹配的环境、可用能力和健康确认。维护阻止新调度；仍承载实例时禁止解除对应环境或移除主机。

复用 OIC 时核对已连接的 OIS。依用途检查运行时、构建、网关和运维工具包，仅执行站点核准的装配步骤。能力缺失说明具体缺项，禁止把报到当成就绪。控制端签发有范围的执行任务，执行器依据原任务号、不可变版本和目标副本数幂等执行。版本变化、容量不足、未声明跨主机运行方式或不能核验健康时不得猜测运行参数。

## 管理台与 Agent

用 `inspect(view="hosts")` 核对主机、候选设备和接入进度。通过 `options` 取得候选，`preview` 核对环境、目标与影响，再以 `apply` 确认。接入使用 `host_join`，管理动作包括 `host_environment`、`host_link`、`host_unlink`、`host_maintenance`、`host_resume`、`host_remove`、`host_scale`。用 `get_operation(operation_id)` 读取原任务。接入、纳管、分配环境、运行实例分别核验。

待续回执 `follow_up` 只指向可重新检查的操作。RA 按工具调用绑定原身份、Agent、会话和任务。回读终态后按操作幂等投递，不把安装入口当作唤醒内容。新 Run 复核原目标，明确指定应用和副本数才继续扩容。不得用其他环境、同名应用或跳过健康检查替代目标。

## 最小站点配置

控制端仍只监听本地管理端口。向主机提供独立 HTTPS 地址，仅转发 `GET /host-join/<operation_id>/<票据或平台>` 与 `POST /host-join/{claim,finish,sync}`，不暴露管理 API。入口要保留 Authorization，禁止记录安装票据、缓存下载或重放已发出的回调。仅本机验收允许回环 HTTP。OIC 和 OIS 应使用支持服务器接入的版本。Manager 和新设备都要能访问 `ois_url`，签发和配对要求 OIS 实际接收 TLS 或受信的回环请求，公网入口仅设置转发协议头不足以满足该条件。

为 OIS 配置独立的 `server_enrollment.issuer_env`。每个 Manager 配置同值的凭据，`issuer_env` 与 `issuer_file` 必须且只能选一项。前者指定宿主进程继承的环境变量名，后者填 Manager 可读的绝对文件路径，例如 `/run/secrets/host-issuer`，文件仅含单行凭据，权限限于服务账号。Manager 按请求读取，轮换时与 OIS 同步并重新签发未完成的邀请。站点配置只保存引用。

```json
{
  "host_management": {
    "url": "https://join.example.org",
    "ois_url": "https://oi.example.org",
    "instance_id": "从目标 OIS 公开元数据核实的实例标识",
    "issuer_env": "HOST_INVITATION_ISSUER",
    "oic": {"linux-amd64": "/opt/loom/packages/oic", "windows-amd64": "D:/packages/oic.exe"},
    "capacity": 8,
    "toolkits": {"linux-amd64": {
      "python": {},
      "docker": {"install": ["/opt/loom/install-docker"]},
      "build": {"check": ["/opt/loom/check-build"], "install": ["/opt/loom/install-build"]}
    }},
    "deployments": {}
  }
}
```

只填本站实际提供的平台，每个 Manager 上的 OIC 路径和文件内容都要一致。首次从旧版[多副本站点](../../self-host.md#cluster)升级时，`manager.zip` 不包含宿主 Supervisor、集群 Edge 或[独立 Nginx 入口](../../../services/entry/image/default.conf)。逐层更新并核验健康，使用独立入口的站点还需发布 `entry-server.zip`，新入口就绪前保留原入口。正式发出命令前，用新邀请经对外地址验证下载和回调，核对响应为二进制、含摘要且禁止缓存。

装配沿用[应用商店工具包策略](store-nodes.md)，程序路径位于目标机器上。已有的本机 `toolkit.json` 优先，默认能探测 Python 和 Docker。只有明确缺失的能力执行已批准的安装程序，安装后重新探测。未提供安装程序或检查失败则报出缺项。构建、工作区和网关的检查应验证对应服务的实际可用状态。安装单条命令要求目标主机有 curl 与 Python 3.10+。下载脚本也可以离线传递，运行时须能访问控制端和 OIS。

站点身份需要 `actions` 和 `approvals` 中的 `manage_hosts`，授权环境、项目与部署沿用本站范围。查看部署需要 `status`。新建空环境用 `options(intent="host_environment", environment="staging")`。接入用 `options(intent="host_join", environment="staging")`，然后 `preview(ref=…, changes={"capabilities":["python","build"]})`。默认用途为 Docker。导入已有 OIC 时指定 `source="ois"` 和 `oi_host`，执行前让 `LOOM_OIC_CONFIG` 指向该设备的配置文件。OIC 通过当前在线通道证明设备身份，控制端校验一次性挑战。接入命令有效期 15 分钟，只在首次确认返回。等待期间不需要继续调用模型或请用户回复。

执行器默认目录是运行用户的 `~/.loom-host`，可用 `LOOM_HOST_HOME` 指向独立的私有目录。安装后启动独立进程，进程管理器可用同一用户运行 `python3 -I -B executor.py --serve`，工作目录为执行器目录。重启前应确保 OIC 已启动。离线超过 60 秒不再接受新任务。移除纳管前要先收回副本。移除不会卸载 OIC 或删除原设备。

## 跨机副本

`host_management.deployments` 按部署标识保存跨机运行参数。仅接收单工作负载、健康、明确无状态且与当前 release_id 一致的配置。Docker 使用 `{"runtime":"docker","stateless":true,"release_id":"rel-123","image":"registry.example.org/app@sha256:…","port":8080,"health":"/ready"}`，镜像摘要必须完整。静态响应服务用 `{"runtime":"static","stateless":true,"release_id":"rel-123","content":"hello"}`，适合验证接入。新增副本使用本机回环端口，不自动改网关和外部流量。仅当有独立、可达的发布路径时才能向外提供服务。

`host_scale` 选择 `node` 和 `deployment`，在 `changes.replicas` 中填部署总数。执行器只对自己的实例操作，按任务和序号复用相同实例。缩容只收回所选主机的附加副本，维护中允许收回。不直接混入原部署的本地滚动发布和路由成员表。在跨机滚动发布完备前，发布新版、停止或删除原部署需要先收回跨机副本。目标版本、容量或执行器状态变化时重新预览。
