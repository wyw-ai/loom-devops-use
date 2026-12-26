# 在官方模板中提供 PostgreSQL 和 Redis

站点管理员可给一个环境预留一个单实例数据库位置。生成器只写新目录中的部署清单和配置增量，不连接 Docker、读取口令、修改站点或授予权限。操作者获准后可从「应用 → 添加应用 → 从模板选择」发起标准 `publish`。数据库不依赖域名和公网网关。

## 准备内网和持久目录

在运行管理器的 Linux Docker 主机上，提前准备来自受信来源的 PostgreSQL 17 或 Redis 7 官方镜像。下例沿用 RA 的镜像系列。确认本机镜像 ID 与站点核准的制品一致，发布时只使用已固定的本地镜像。管理器自己的 PostgreSQL 必须独立于这些受管实例。

如果本机只有按仓库摘要导入的镜像，生成时可另加 `--image-ref postgres@sha256:<仓库摘要>` 或 `--image-ref redis@sha256:<仓库摘要>`。仍需填写版本标签和 `--image-id`。执行器按此引用检查本机镜像 ID，无需给镜像重新打标签。

给每个位置单独建立内部网桥，只让获准的消费者接入。不要使用 GitHub 部署池的网桥。以下示例各准备一条新网桥，已有同名网络时先核对归属。

```sh
docker network create --driver bridge --internal lab-postgres
docker network create --driver bridge --internal lab-redis
```

- 每个位置使用一个已存在的空数据目录。确保镜像内的数据库进程可写。位置下线后保留目录，复用前核对数据归属和版本。
- 由站点机密管理工具准备独立文件。PostgreSQL 文件只含初始化用的随机口令。Redis 文件是受保护的 `redis.conf`，含一行 `requirepass`、空格和不带引号的随机十六进制口令，使用默认端口。模板强制在 `/data` 开启 AOF。
- 使用绝对路径，不用符号链接。口令或私密配置文件放在数据目录与发布源之外，只读挂载，并保证容器内对应进程可读。不要把口令写进命令行或站点 JSON。

## 生成配置增量

在管理器程序目录执行。每个 `--out` 都要指向新目录。可只生成需要的服务。

```sh
python3 -B -m providers.data_service postgres \
  --environment lab --slot db-main --network lab-postgres \
  --data-dir /srv/ops/data/pg --secret-file /srv/ops/private/pg-password \
  --tag 17-alpine --image-id "$(docker image inspect -f '{{.Id}}' postgres:17-alpine)" \
  --out /srv/ops/sources/postgres-r1

python3 -B -m providers.data_service redis \
  --environment lab --slot cache-main --network lab-redis \
  --data-dir /srv/ops/data/cache --secret-file /srv/ops/private/redis.conf \
  --tag 7.4-alpine --image-id "$(docker image inspect -f '{{.Id}}' redis:7.4-alpine)" \
  --out /srv/ops/sources/redis-r1
```

每个输出目录含两部分。

- `source/deploy/deployment.yaml` 是标准 v1 单元清单，只含项目、镜像、版本和失败策略。生成后将 `source/` 作为只读快照保留在原路径。
- `site.patch.json` 包含 `sources`、`pins` 和 `environments.<环境>.slots` 的新增条目。保留原有站点配置，逐项核对和合并这些条目。遇到名称冲突可用 `--project`、`--source` 或 `--revision` 修改默认值。前两者默认为服务标识，修订默认为镜像标签。

`source.official` 为 `postgres` 或 `redis`。管理员还需按[站点说明](running.md)授权具体项目、来源、环境、部署位置和操作。首次上线需登记和发布审批，已有项目须绑定同一来源。生成器不会创建操作身份。

## 上线和维护

在「应用 → 添加应用 → 从模板选择」选择目标环境和相应卡片，核对上线计划。服务就绪后，同一专用桥上的获准容器可用 `postgres:5432` 或 `redis:6379` 访问。凭据由站点单独交付。模板不会发布宿主端口，也不会自动把其他项目接入该网桥。

- PostgreSQL 使用 `pg_isready` 检测本机 TCP 是否已接受连接。已有数据库的口令不会随初始化文件自动变更。Redis 使用 `redis-cli` 验证匿名访问被拒绝且认证后返回 `PONG`。客户端读写权限仍由应用单独验收。
- 数据项名为 `db`。先停止写入、停止服务并验证备份和恢复路径。更新时保留旧修订、快照、镜像和固定 ID，以不同的镜像标签追加新修订。确认新旧镜像都能使用同一份数据后，才在对应位置设置 `"compatible": true` 并发布。审核完成后撤销该设置。
- 回滚只切回原镜像，数据恢复需单独操作。模板支持同一数据布局下的更换镜像，不执行跨主版本迁移、自动扩容或数据清除。停用和下线也保留数据目录。若执行结果未知，先查原操作和容器现场。

## 把数据库部署用于自动分配

具备运行位置和数据库管理员授权后，在该提供方的环境位置配置 `provides`。仅配置镜像不会开放分配权限。以下内容放在站点配置中，不能写入应用仓库。

```json
{
  "provides": {
    "database": {
      "driver": "postgres",
      "capabilities": ["postgres"],
      "capacity": 8,
      "admin_url_file": "/srv/loom/private/storage-admin.url"
    }
  }
}
```

1. 管理员文件存放指向目标 PostgreSQL 的管理连接 URI。文件必须是私有普通文件，不能使用链接。管理器进程需能连接管理库和分配出的逻辑库。业务节点必须能访问同一地址。容器中的 127.0.0.1 指向容器自身，注意专用网络和名称解析。
2. 在环境与调用方的 `modes` 中允许 `shared`，给调用方明确的提供方、消费者范围，并将环境资源目录中的资源引用加入 `resources` 和 `allocations`。按[清单示例](spec/reference/runtime.md#assembly)声明依赖。环境详情只展示有权查看的记录，不展示管理路径或连接串。
3. 预览确认分配范围。分配器为每笔分配创建独立逻辑库与普通登录角色，核对归属，限制其他角色对该库的访问并验证实际读写。推荐使用专门的业务集群。分配器不修改无关库和角色，管理员仍需检查无关库原有的 PUBLIC 授权。
4. 本机受信任适配器从 `binding_files.database` 获得凭据文件路径。普通单容器从只读挂载和 `DATABASE_FILE` 获取路径，需支持读文件且具备文件权限。每个别名生成各自的路径，不能将凭据内容写入日志或命令行。当前多副本、Compose 和 OIC 单元不接受托管分配文件。原有直接绑定不受此限制。
5. 下线会撤销登录、断开连接并保留数据。重新部署时复核原有身份。若提供方不可用、配置改变、原库缺失或状态未知，需先核实原分配。禁止将未知分配视为空闲容量。迁移或彻底删除保留数据需单独的运维流程。

其他后端可用 `driver: adapter` 和固定 `argv`。首项必须是绝对路径。适配器按标准输入中的 `action`、`allocation_id`、`credential_file` 实现幂等的 prepare 和 release。带有 `existing: true` 时必须核对原有身份，禁止新建替代资源。prepare 在指定的临时路径写私有文件，管理器原子移动至交付路径。release 撤销访问后保留数据。成功退出码为零。Redis 可按已有外部能力绑定，单独分配需要站点适配器。
