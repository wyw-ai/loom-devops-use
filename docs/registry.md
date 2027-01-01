# OI Registry 发布与设备接入

## 标准 OI 与独立站点

### 订阅有构建配方的私有软件源

软件源在 `registry.json` 中声明 GitHub 仓库和包名。站点在 [Worker 配方](../catalog/worker_profiles.py) 中审核所有者、项目、Worker 类型、目录、平台和额外输入。多个包可共享仓库。标准站点自动生成包与仓库的固定对应关系、构建范围及具名发布渠道。独立部署在装配站点策略时调用 `host.registry_service.assemble_profiles(policy, cfg, channels)`，传入发布器策略、对应的 `distributions` 项和已有渠道，同时保存两侧配置。保留已有发布身份和授权范围。软件源不能自行提供脚本、添加发布凭据或使用通配渠道。

在「分发仓库」选择「从源码构建」。确认前核对仓库、提交和平台。管理器使用该站点已有的 GitHub App 读取私有仓库，执行器只接收固定提交的 ZIP（最多 64 MiB）。没有该仓库权限时，在「设置 → GitHub App 绑定」检查组织或个人的授权。无需为执行器配置访问令牌。之后单独确认上架，安装或更新设备另行操作。

### 连接发布器与构建执行器

新装标准 OI 或用包含该功能的种子更新已有标准环境时，由种子维护专用发布授权、只读目录与下载入口。标准站点复用原来的卷、站点和 OIS 身份。确认 Registry 已就绪后，在分发仓库选择源码构建，预览并确认。构建成功后再确认分发。已有 CI 候选可以直接预览分发。

独立部署沿用下方的站点策略。可参考 [构建 socket](../catalog/registry-executor.socket) 和 [执行服务](../catalog/registry-executor@.service)，使用独立构建账号。发布器策略的 source_build.repositories 列出已有策略中的仓库键，source_build.argv 指向 Python、catalog/build_socket.py、forward 和套接字路径。执行器读写隔离缓存，通过固定提交取得源码。私有仓库应使用获准的签收通道或可信镜像，禁止把发布身份交给构建器。站点可在 distributions 的具体目标下设置 recipe_sources，将软件源 ID 绑定到已审核的软件源 URL。构建时会取有效订阅和发布策略的交集。

Agent 先查询 `options(intent="build", target="registry")`，指定 application 和 package_kind 后按 ref 预览。成功回执的 distribution_options 直接用于查询确切的分发选项。首发的成员先上架。更新已有关联成员时，一次分发预览包含派生 Bundle。检查实际摘要和设备版本，避免重复发布。

[可构建的应用、Bundle 和前置条件](../catalog/BUILD.md) · [构建工作流](../.github/workflows/registry-build.yml) · [设备命令](https://github.com/wyw-ai/loom-oi/blob/main/docs/spec/reference/cli.md)

**只要发布到 Registry，操作到核对上架结果为止。** 在管理台打开[分发仓库](console.md#发布到分发仓库)，或让 Agent 使用[分发接口](spec/reference/actions.md#distribution)。例如“把 filesystem 的新版本发布到 Polaris-B 的 Registry，连同受影响的 Workspace Bundle 一起更新，保留所有设备现状”。设备安装与升级是独立决定。

## 受管软件包从构建到上架

1. 来源仓库在 main 有相应路径变动时构建，也可在 main 手动触发。可访问 DevOps 构建器的仓库可调用可复用工作流。公开的 loom-oi 使用本仓库的 [Registry 工作流](https://github.com/wyw-ai/loom-oi/blob/main/.github/workflows/registry.yml)，上传目标由站点提供的 `LOOM_SERVER_HOST` 指定。普通 CI 版本取提交的 UTC+08 日期和 `1000 + 100 × 工作流运行序号`，每批留出 99 个后续版本号供 Bundle 重组等派生发布。调用方确认只有特定配方受影响时可向 `packages` 目标传入逗号分隔的 `packages` 配方名，省略时构建该目标的所有配方。同一次运行的不同平台与重试沿用原版本。Windows Code Mode 使用独立的 Windows Runner 和 MSVC，先解压成品并通过启动和 Lua 求值检查。
2. 上传作业通过 GitHub OIDC 向 `https://devops-b.canfuu.com/registry/v1/upload` 分块交付。接收端核对工作流、仓库身份、可见性、提交、发布者、归档坐标和通道。在站点策略的 `repositories.loom-oi` 配置 `"native_registry_workflow": true` 后，该来源只接受自身 main 上 `.github/workflows/registry.yml` 的直接作业，其他来源仍须满足各自的原工作流约束。受管包进入私有候选区。日志中的 `delivered` 只能证明交付。站点当前保留未列入 `managed` 的获准包的直接发布路径，迁入时须明确覆盖相关 App 和 Bundle。服务端 Release 仍按[来源交付流程](update-sources.md)处理。
3. 已发布版本来自站点制品元数据及通道清单。候选按种类、包名、版本、来源仓库和提交组织。所需平台未到齐时，目录可以有候选，仍无法确认分发。若没有候选，先查来源 CI 与站点签收。没有匹配的 CI 候选时，可在支持源码构建的站点单独预览和提交构建。仅查询不会触发构建。
4. 预览 filesystem 时，站点用同平台、架构下已发布的最新 Workspace Bundle 和固定摘要的成员归档重建。保留 workspace、shell、skills 的版本、文件和声明，替换 filesystem。实际影响集合按清单解析。核对两个平台的 App 和 Bundle，允许派生 Bundle 使用独立的新版本。若该 Bundle 从未发布，先交付所有成员并单独发布首份 Bundle，站点不会猜测组合关系。
5. 确认整批后，发布进程通过 OIS 调用指定 Registry 实例的 `publish_package` 和 `publish_bundle`。逐项核对发布者、种类、包名、版本、平台、架构和 SHA-256。全部匹配才替换制品访问清单。回查 DevOps 目录、两台 OIS 的可见版本与实际摘要，按[验收标准](spec/goals/acceptance.md#distribution)区分已签收、已上架、可下载和已安装。管理台显示的站点目录本身不能证明外部下载成功。

<a id="setup"></a>

## 接入站点

已有 Registry、OIS 与 CI 上传链路的站点需要同时配置发布服务和 DevOps 管理器。以下为合并到各自站点文件的片段，路径和授权为示例。保留其他仓库、通道、工作流和授权。安装管理器发行包不会自动替换独立发布服务。

### 1. 发布服务策略

在发布端的 `site.json` 中原有 `repositories["loom-oi"]` 规则上，确认 `app` 包含 `filesystem`，`bundle` 包含 `workspace`，保留对应的 `repository`、`id`、`visibility`、`channels` 与平台约束。按需合并以下字段。私有仓库必须列举允许的通道。

```json
{
  "managed": ["app/filesystem", "bundle/workspace"],
  "required_platforms": {
    "app/filesystem": ["linux", "windows"],
    "bundle/workspace": ["linux", "windows"]
  }
}
```

`managed` 使用 Registry 包名，`bundle/workspace` 与 `app/workspace` 是两个对象。平台约束用于同一构建候选，限制直接上架。成员更新只重建受影响平台上存在且引用该成员的 Bundle。要保证两端都有模板，先核对已上架记录及归档。站点还需维护 `publisher`、`workflow`、`audience`、`spool`、`directory`、`origin`、`ois`、`instance_ref`、`channel` 和 `credential` 文件路径，按需指定 `ca`。发布凭据留在站点。

**可选的跨仓库定向构建**使用 DevOps 仓库的 `registry-build.yml` 手动触发，选 main 或已获准的 `codex/` 分支，提供 `source=loom-oi`、`commit`（完整提交）、`packages=filesystem`（构建配方名，多个以逗号分隔）、`version`（获准的三段数字版本）。该作业从公开的 wyw-ai 来源检出固定提交，在 Linux 构建可跨平台生成的配方。站点需事先在顶层 `candidate_builds["wyw-ai/loom-devops-use"]` 固定以下值，完成后可撤销该项。普通来源仓库的 main 工作流无需此例外。

| 字段 | 配置值 |
| --- | --- |
| `id`、`visibility`、`ref`、`builder` | 构建器仓库的数字 ID、实际可见性、完整分支引用和完整构建器提交 |
| `source`、`commit`、`version` | 来源全名（如 `wyw-ai/loom-oi`）、完整源码提交和批准版本 |
| `packages`、`platforms` | 允许交付的包键数组（如 `["app/filesystem"]`）和平台数组（如 `["linux","windows"]`） |

### 2. 发布进程与私有目录

使用 Linux、Python 3.11+、PyYAML 及支持 RS256 的 PyJWT。同步本版本 `catalog/` 的 Python 模块到发布端。公网入口仅转发 CI 上传路径，`ingest.py` 接收上传。参考 [socket 模板](../catalog/registry-distribution.socket) 和 [service 模板](../catalog/registry-distribution.service) 替换服务账号、目录和套接字路径，另配置独立的 systemd Unix 流式套接字，`Accept=no`，仅允许管理器连接。对应服务以站点发布账号运行下列命令，继承一个监听描述符。不能将发布套接字暴露给设备、浏览器或公网。

```sh
python3 /opt/polaris-b-catalog/registry_lane.py /var/lib/polaris-b-catalog/site.json
```

接收端和发布端共用同一策略与持久存储。私有 `spool/candidates` 保存归档及来源证据，`spool/distribution` 保存预览制品、计划和操作检查点。已上架制品目录 `directory` 存放归档、元数据和 `access.json`。OIS 只读已发布目录。两个管理器副本连接同一发布进程，容器内配置可见的 socket 路径。策略变化须同步更新并重载对应服务。

### 3. 管理器和 Agent 的权限

在 DevOps 管理器站点配置中登记仓库并按调用身份授权。以下示例只覆盖 filesystem 和关联 Bundle。浏览器账号另需 `discover`，分发目录不要求普通部署的 `status` 权限。只经 OI 调用分发接口的身份无需部署权限。OIS 和 OIC 仍按 DevOps 实例和允许的 Action 授权。

```json
{
  "distributions": {
    "polaris-b": {
      "title": "Polaris-B Registry",
      "socket": "/run/loom/registry-publisher.sock",
      "packages": ["app/filesystem", "bundle/workspace"]
    }
  },
  "grants": {
    "release-agent": {
      "actions": ["distribution_read", "distribute"],
      "approvals": ["distribute"],
      "registries": ["polaris-b"],
      "packages": ["app/filesystem", "bundle/workspace"]
    }
  }
}
```

只读角色保留 `distribution_read` 和可见范围，移除 `distribute` 动作与批准。若仅允许指定构建，在该身份下配置 `distribution_only`，以仓库 ID 为键，值恰好包含 `kind`、`application`、`commit`、`version`。例如限制为 `app`、`filesystem` 和获准的提交、版本。此限制作用于发起分发的候选，自动重建的 Bundle 仍须在包范围内。无需给 RA 工作区、SSH 或设备软件管理权限。

## 设备

RA 的「添加设备」为 Windows amd64 分发带有 Registry 接入描述的 OIC。使用网页生成的短期邀请命令，在本机选择工作区目录、权限和是否安装 Code Mode。OIC 在 WSS 登记后接收 OIS 提供的源，通过同一个 OIS 下载并校验包。仅在用户选择时安装 Code Mode。普通设备没有站点发布权。

单独使用 OIC 时，在已接入 B 区的设备上可执行下列命令。使用自定义配置的设备在每条命令的 `oic` 后加 `--config <路径>`。先确认自动发现的源名，示例采用默认连接的 `default`。工作区和程序存储各用一个独立目录。

```powershell
oic registries
oic search workspace --packages --registry default
oic install default/bundle/polaris-b/workspace --version latest --set root=E:/Work --set name=MyWork
oic install default/app/polaris-b/code-mode --version latest --run --set state_dir=E:/LoomState/code-mode
```

这里的 `latest` 由 OIC 解析。若要安装 DevOps 当前推荐的版本，先查目标应用的 `recommended` 记录，再把 `--version` 的值换成该记录的 `revision`。推荐可能已回退，此时与最高版本号不同。

## 升级

Registry 上架后设备保留现有版本。先确认升级影响哪些实例，再选择重启时间。

```powershell
oic upgrade bundle:workspace --version latest --dry-run
oic upgrade code-mode --version latest --dry-run
oic upgrade bundle:workspace --version latest --restart
oic upgrade code-mode --version latest --restart
```

从本地包切换时，需给出完整来源，例如 `oic upgrade loom-chat default/app/polaris-b/loom-chat --version latest --dry-run`。预检结果不会改动运行实例。管理 Registry 自身时须保留独立恢复通道及旧版本。

如果工作区委派发生变化，在本机核对预检中的目录、权限、摘要和审阅编号。若 OIS 的受邀工作区绑定也发生变化，由站点管理员通过 `/api/v1/channels/{channel}/workspace-binding` 先 GET 审阅，再确认本次变更。不要在定时脚本里自动同意授权。验证时应从工作区实例 读取一个已知文件，并确认 Code Mode 原有程序仍可执行。

## Polaris-B 既有路径与恢复

| 对象 | Polaris-B 部署值 |
| --- | --- |
| 入口 | `/srv/polaris-b/stack/portal/registry.sock`，仅反向代理和接收进程可访问 |
| 发布端 | `/opt/polaris-b-catalog/ingest.py`、`publish.py`，账号 `polaris-b-catalog` |
| 站点策略 | `/var/lib/polaris-b-catalog/site.json`，由站点维护，引用本机凭据文件与 CA |
| 可写目录 | 发布服务的 `incoming` 暂存目录和 `artifacts` 挂载，后者对应 `/srv/polaris-b/stack/runtime/ois/config/registry` |
| 只读源 | `polaris-b-artifacts.service` 运行 `publish.py serve`，保留 DevOps 原有制品回退目录 |
| OIS | `device_registry: registry`，两台实例配置相同的只读源和访问控制文件 |

新增应用时修改构建器、来源工作流路径和站点的对应仓库白名单。新增仓库使用[调用模板](../catalog/caller.yml)。恢复站点应同时恢复管理库、两套站点策略、私有暂存区和操作检查点、Registry 数据、制品及对应的访问清单。遇到内容冲突时用新版本发布，不覆盖已有版本。

先用原操作号或计划查进度。发布进程重启时会从检查点恢复已受理且未结束的任务。部分条目已签收时，Registry 可能已存在这些记录，整批在访问清单更新前仍未放开。核对各项回执和通道可见性后再处理失败。不得按旧版本覆盖归档或将设备升级当作发布验证。

上传失败先查看工作流日志和站点服务日志中的错误种类。相同内容可以重试并断点续传。确认 `polaris-b-ops`、`polaris-b-registry-ci.socket`、`polaris-b-artifacts` 正常，检查两个 OIS 副本和本机回环制品源。更新网关前留意仍在使用旧连接的长连接设备，排空超时先核实实际流量，不要连续提交相同部署。

```sh
python -m unittest discover -s tests -p 'test_registry*.py'
python -m unittest tests.test_catalog_distribution tests.test_distribution_manager tests.test_distribution_ui
```
文件锁及发布回执重试测试在 Linux 上运行。管理台测试需要 Node、Playwright 和 Chromium，使用模拟接口。真实站点验收需另取线上证据。

## 按应用追溯和撤回 Registry 推荐

安装或更新时，一起更新管理器和发布进程。发布进程用同一目录下的 `registry_lane.py`、`publish.py`、`candidates.py`、`distribution.py` 与构建模块。保留站点配置、制品目录和私有 spool。升级前一起备份数据库、制品目录和 spool，在副本核对历史记录、ZIP 及其摘要。升级会一次性导入已完成的分发记录并规范现有计划及操作。首次读取受托目录时补全各版本和历史平台的构建信息。目录不可用时历史记录显示待核验，禁止利用缓存发起分发。

管理台与 Agent 共用以下操作。

- `inspect(view=releases,target=registry,application=filesystem)` 查看候选、已发版本与当前推荐，记下 release_id。可切换到 `artifacts` 和 `dependencies` 核对平台、架构、大小、摘要、派生组合和成员锁。查历史分发回执用 `history(view=distribution)`。
- `options(intent=distribute,target=registry,application=filesystem,release_id=候选编号)` 只返回满足平台要求的组合。用 `preview(ref=返回的引用)` 核对原版本、目标制品和关联 Bundle。只有获准的发布方才能用 `apply(plan_ref=计划编号,confirm=true)` 提交。跟踪原操作的 `get_operation`，成功后查询各平台回执。
- `options(intent=withdraw,target=registry,release_id=当前推荐编号)` 只在同一来源有完整、较早的已发版本时可用。预览里的 previous 指当前推荐，version 指回退目标。提交时重新验证推荐、目标 ZIP、成员与摘要，持锁原子写入 spool 中的 `withdrawn.json`。计划过期或制品损坏时保持原推荐。回退某个应用不会改写独立 Bundle 的成员锁。如需同时回退组合，另行预览该组合的推荐。
- 推荐由 DevOps 管理。撤回只改变本目标的推荐记录，不调用 Registry 停用，也不删除 ZIP 或修改 access.json。对已安装设备、运行副本与读取授权没有写操作。新版本可在完整签收后接替推荐。回滚服务端时，数据库、spool 和制品目录须一致恢复。

在隔离数据库运行 `python -m unittest tests.test_package_versions`。测试覆盖完整平台组合、派生版本、回退、损坏目标、历史迁移和授权可见性。
