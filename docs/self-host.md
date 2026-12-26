# 用 DevOps 发布 DevOps 自己

## 首次安装

在有 Docker Engine 和 Compose 的 Linux 主机上，进入仓库根目录，用专用的 Compose 项目名首次启动。

```sh
docker compose -p loom-ops up -d --build --wait
docker compose -p loom-ops exec -T devops python -I -B host/main.py status
```

管理台默认位于 `http://127.0.0.1:8850/`。首次启动前可以设置 `DEVOPS_PORT`。远程体验通过已有的受信隧道或 HTTPS 入口。后面的命令沿用同一个项目名。只有独立的 Compose V2/V5 命令时，用 `docker-compose` 替代 `docker compose`。

- `seed` 仅初始化私有卷，生成数据库凭据以及相互独立的网页、Agent 授权。PostgreSQL 只在内部网络提供管理库。管理器使用专用的非超级用户。数据库初始化卷含敏感资料，需与站点和数据库卷一并备份并限制访问。
- `devops` 容器内的稳定入口管理新旧两代程序。每代包含管理台、API 和执行器。首次启动将当前管理器也作为应用 `devops` 发布到 `local / manager`，有操作号、不可变版本和健康状态。管理器不挂载宿主 Docker 套接字。
- 本机管理员通过私有文件读取登录凭据，勿贴进聊天。可以在可信 Linux 终端用下列方式写入只有自己可读的文件。CLI 自动使用独立的 Agent 授权。要接 OIC，另取 `/state/oi.token`，配置受限的 [OIApp 实例授权](spec/architecture/deployment.md#services) 和相同的回环端口。远程 OIC 需另设受信通道。
- 单机自托管只预授权了 DevOps 自部署。普通应用仍需[获准的来源、执行位置、适配器与授权](spec/reference/projects.md)。控制面容器无权自行接管宿主上的任意进程、容器、域名或秘密。

```sh
umask 077
docker compose -p loom-ops exec -T devops cat /state/console.token > "$HOME/.loom-ops-console"
```

可设置 `DEVOPS_PYTHON_IMAGE`、`DEVOPS_PG_IMAGE` 指向已验证的镜像摘要，`DEVOPS_HOST_IMAGE` 指定唯一的本地宿主镜像名。在离线环境预装基础镜像并将对应 Python 和目标平台的依赖 wheel 放入 `host/wheels/`。若提供了 wheel，构建不访问 Python 包索引。

## 发布新版本

已[接入更新来源](update-sources.md)的站点可以先在管理台检查管理器部署，核对 `manager.zip` 的提交和摘要，再按[常规流程](spec/reference/actions.md#updates)预览和确认。CI 交付和候选暂存都不会切流。需要手工交付时使用下面的步骤。

构建机运行 `python -B release.py dist/v2`，获得 `manager.zip` 和 `SHA256SUMS`。通过可信交付渠道核对来源和摘要。包拥有站点管理权限，摘要相符本身不能证明发布者可信。以已获准的包为例，在站点的 Compose 目录执行以下命令，使用与当前版本不同的版本名。

```sh
ops() { docker compose -p loom-ops exec -T devops python -I -B host/main.py "$@"; }
digest=$(awk '$2=="manager.zip"{print $1}' dist/v2/SHA256SUMS)
ops update v2 "$digest" < dist/v2/manager.zip
```

`update` 先验证并登记制品，随后以普通授权调用当前 DevOps 的 `options → preview → apply → get_operation → inspect`。只有唯一、自身、获准的目标才能提交。终端先收到计划与操作号，最终返回实际版本、制品摘要和发布号。重复提交当前已生效的同一版本只核对现状。若中途断开，用原操作号查进度。

```sh
printf '%s' '{"operation_id":"op-替换为受理号"}' | ops call get_operation
ops call inspect < /dev/null
```

如需先让人或 RA Agent 自己决定是否更新，改用 `ops stage v2 "$digest" < dist/v2/manager.zip`。它只登记版本。然后在管理台内选择应用 devops 的 manager 部署更新，或交给 OIApp 使用普通的八个 Action。无需在管理器中安装 Docker 客户端。

回滚时从发布历史中取准确的旧版名称，例如 `ops rollback initial-实际摘要前12位`。首次版本名可在更新前用 `ops call inspect < /dev/null` 获取。历史版本有多个同名或目标不唯一时停止，使用管理台核对具体发布记录。

## 切换边界

在另一个回环端口启动经核准的候选程序，核对健康、管理库、执行线程与制品摘要。新请求在切换后进入新版，旧请求仍由原版完成。旧版持有的执行锁保留至检查点完成，新版按同一 PostgreSQL 操作号继续查询。受理前后都可能发生网络断开，入口不会重放 POST。新版本无法启动时旧版继续服务。重启读取持久活动指针。若故障后监测回退与发布记录不一致，先比对 `ops status` 的实际摘要、发布历史和在途操作，暂停继续升级。

不停机范围是**协议、Python 依赖和管理库兼容的管理器程序更新**。稳定宿主、Python 基础环境、PG 主版本、容器和物理主机都各有生命周期。`compose down`、重新构建入口、单机断电、破坏性数据库变更不在此保证内。管理器自更新不同时升级 OIC 上独立安装的薄 OIApp。多机设计与故障验收见[事件与分布式部署](spec/architecture/distributed.md)。

## 隔离验收

以下命令只在单独新建的、没有其他应用的临时项目中运行。测试会登记一个变更页面的候选版本和一个故意启动失败的版本，保留一次未完成的请求，持续查健康和授权目录，核对浏览器登录、原操作号、恢复和显式回滚。不得对已有站点执行。

```sh
DEVOPS_PORT=49281 DEVOPS_HOST_IMAGE=loom-ops-trial:isolated docker compose -p loom-ops-trial up -d --build --wait
docker compose -p loom-ops-trial exec -T -e LOOM_DISPOSABLE_TEST=1 devops python -I -B - < tests/compose_rollout.py
```

验收完成可用 `docker compose -p loom-ops-trial down` 停止测试项目并保留数据。

<a id="cluster"></a>
## 两个管理器滚动更新

在独立项目中使用以下命令。单实例站点和集群使用不同的项目名、端口和卷。双副本模板按空站点初始化，禁止把正在运行的单机站点目录拿来初始化集群。

```sh
docker compose -f compose.cluster.yaml -p loom-cluster up -d --build --wait
docker compose -f compose.cluster.yaml -p loom-cluster ps
```

管理台与 OI 管理 API 仍在 `http://127.0.0.1:8850/`。单入口内置读请求故障切换，外部正式访问须另配置受信入口。在有管理权限的主机上，沿用上面的 `ops` 命令，只需把目标服务改为任意一个在线管理器。

```sh
ops() { docker compose -f compose.cluster.yaml -p loom-cluster exec -T devops-a python -I -B host/main.py "$@"; }
ops status
ops call inspect < /dev/null
ops stage v2 "$digest" < dist/v2/manager.zip
```

版本只需登记一次，通过管理台或同一组 OI 动作提交更新。使用 `ops update` 可以直接登记并提交。CLI 的 `exec` 连接只持续到目标容器停止。若其断开，切换到另一在线容器，使用已获得的 `operation_id` 或 `plan_ref` 查询进度。受理后无需重提。初始应用仍为 devops，目标仍为 local / manager。管理库、共享策略、包和登录会话均保留。

- `devops-a` 与 `devops-b` 独立受理，当前持有者按单一操作号发布。任一节点的管理进程停止，另一台会在租约失效后接管。若待升级的节点仍离线，操作等待该目标恢复，超过核验期限将停在未决状态。
- `executor-a` 与 `executor-b` 只执行各自收到的任务，节点级控制通过对应卷里的私有套接字完成。其他业务应用须在站点配置中为运行环境显式指定 `executor`（例如 `"executor":"b"`），并预装运行时、来源和操作授权。初始配置只批准了管理器自身。
- 管理器发布包不包含固定宿主、独立 Executor 容器、Go 桥接二进制或 PostgreSQL。更新这些组件须独立维护。入口、管理库、Redis 与物理主机当前各只有一份。管理节点故障接管不会提供这些基础设施的容灾。
- 默认镜像在 Go 构建阶段编译 [Loom Core 桥接](../bridge/README.md)。离线构建时，将受信的 Linux 二进制放入 `bridge/offline/loom-devops-bus`，设置 `DEVOPS_BUS_SHA256` 为已独立核对的摘要。另需预备基础镜像、Redis 镜像和 Python wheel。受信的管理器与执行器共享站点卷。桥接由执行器启动，正式配置不给入口挂载状态卷。

### 可重复的故障演练

仅用于专门的空白临时站点。需要主机 Python 3，首次运行只使用新的项目名。测试覆盖文件让一次性的探针在入口容器内读取实验授权。演练会强停一个管理器，恢复它，另一次会停止 Redis 并发布不可启动的候选包。两个脚本必须顺序运行，不可用在正式站点。

```sh
cat > dc-trial <<'EOF'
#!/bin/sh
exec docker compose -p loom-ops-trial-ha -f compose.cluster.yaml -f tests/compose.trial.yaml "$@"
EOF
chmod 700 dc-trial
export DEVOPS_PORT=49281 DEVOPS_HOST_IMAGE=loom-ops-trial:ha
./dc-trial up -d --build --wait
LOOM_DISPOSABLE_TEST=1 python3 tests/cluster_rollout.py ./dc-trial
LOOM_DISPOSABLE_TEST=1 python3 tests/cluster_recovery.py ./dc-trial
./dc-trial down
```

第一个脚本在非负责人更新完成后强停负责人，确认存活节点取得更高代次、在原负责人离线期间派出下一步，再恢复原容器。要求两台实际程序版本、网页标识、浏览器会话、操作号、收件与 Redis 原始信封摘要均一致。第二个脚本断开 Redis 后提交回退，验证恢复前没有副作用，恢复后只执行一次，最后验证启动失败保留旧版。两个脚本分别统计入口请求数、错误和延迟。

## 已有原生 PostgreSQL 站点接管

已有站点使用 `python3 -B -m host.native`。在固定宿主版本的仓库目录执行。保留原有站点路径、管理库和授权环境变量。不要把现有数据库指给空站点的 Compose 初始化器。

1. 备份管理库并在隔离库试恢复，备份站点目录、密钥、项目材料、旧程序和服务单元。确认没有待执行操作、监视策略或迭代任务。宿主机需提供同版 Python 依赖和从 `bridge` 编译的 `loom-devops-bus`，放在仓库根目录。工作进程以隔离模式启动，私有依赖目录通过 `LOOM_NATIVE_LIB` 指定。
2. 设置 `LOOM_NATIVE_SITE` 为原站点目录、`LOOM_NATIVE_HOME` 为权限 0700 的新目录、`LOOM_CLUSTER_NODES=a,b`。原站点的 `LOOM_DEVOPS_DATABASE_URL` 使用 PostgreSQL URL。给 Executor 提供 `LOOM_BUS_REDIS`，在新目录写入随机生成的 64 位十六进制 `bus.token`，仅服务账号可读。
3. 首次执行 `python3 -B -m host.native adopt operator v1 server=a < manager.zip`。末尾逐项指定所有物理环境的执行节点。逻辑环境从模板继承。程序复用原站点身份和数据库，新增集群表，追加 `devops-manager` 应用、`devops` 发布源和 `local/manager` 槽，只向指定操作者追加管理目标，不授予新动作或审批权限。先检查保留名称和现有通配授权。旧的公网代理应用可以继续叫 `devops`。
4. 每个节点分别启动 `serve` 与 `executor`，指定 `LOOM_NODE=a` 或 `b`。两个 `serve` 分别设置独立的回环端口 `LOOM_PORT`。用 `edge` 绑定管理入口，指定 `LOOM_PORT` 和 `LOOM_UPSTREAMS=127.0.0.1:18853,127.0.0.1:18854`。先检查两个节点的 `/health`。此时未启用调度。
5. 排空并停止原单机执行器，执行 `python3 -B -m host.native activate`。用返回的操作号查两份回执，核实成员心跳、唯一有效租约和旧部署。仅在激活后对外开放写入。后续运行 `stage v2 < manager.zip` 登记候选，再通过管理台或已授权的预览、执行流程更新。入口与执行器独立维护。
6. 首次接管需要撤回时，先停止接收写请求，确认所有在途操作都有终态，再停新管理器和执行器。恢复原站点配置和程序入口。若要完全恢复接管前的数据，在独立库恢复备份，核对接管后的新增记录后再切数据库。不要在两个调度器同时运行时切换。两副本在同一主机上只隔离进程故障，主机、数据库和入口仍需单独保障。
