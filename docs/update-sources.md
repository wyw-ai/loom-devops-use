# 为已有部署接入更新来源

管理员先核对应用、运行 Release、已授权来源和回滚所需的旧快照。仅需查看或更新时，直接用[八个 Action 中的来源检查流程](spec/reference/actions.md#updates)。检查只刷新候选，CI 不直接上线。

## 选择交付方式

**服务端构建优先用 OIDC 签收。** 本仓[工作流](../.github/workflows/server-build.yml)从干净的触发提交生成 Linux amd64 的 `manager.zip`、`source.json` 和 `SHA256SUMS`。构建、送达站点、发布 GitHub Release 是独立结果。具体接入按下列顺序进行。

1. 在[现有 HTTPS 上传接收端](registry.md)部署匹配的 [ingest.py](../catalog/ingest.py) 和 [server_receipts.py](../catalog/server_receipts.py)。接收策略的 `audience` 为 `https://<主机名>/registry/v1/upload`。在 `servers["组织/仓库"]` 填真实仓库 `id`、`visibility`、制品名 `artifact` 和 `refs`。后者将完整引用如 `refs/heads/main` 映射到获准的 40 位提交。只有明确长期信任主分支时，才可对该分支使用 `follow`。
2. 在 GitHub 仓库变量中设 `LOOM_SERVER_HOST` 为纯主机名，`LOOM_SERVER_DELIVERY=true`。本仓推送到 `main` 或 `codex/**` 可构建，也可手动触发。向站点交付还要求工作流允许该分支，当前为 `main` 和 `codex/gateway-management`。只给交付任务短时 OIDC 身份，无需站点发布凭据。
3. 接收端核验仓库、事件、GitHub 托管运行器、工作流、分支和提交，再校验大小与 SHA-256。服务端文件上限 128 MiB。完整回执位于 `<spool>/servers/<run_id>/receipt-<run_attempt>.json`，同目录按摘要存放制品。此目录独立于公开 OIApp 包，导入器仅需读取。

## 让管理器检查候选

网页登记的[公开 GitHub 源码](spec/reference/projects.md#github-网页接入)由管理器按默认分支刷新，保留原项目类型、端口和清单约束。下列其他自动检查方式需要另行配置站点导入器。仅更新管理器程序包不会安装此服务。

在 Linux 站点用 systemd 向 [host.feeds](../host/feeds.py) 传入一个监听中的 Unix 套接字，限制连接权限，在 `site.json` 顶层设置同一路径的 `source_socket`。从配套源码根目录执行的服务命令为 `python3 -B -m host.feeds --site /srv/ops/site --home /srv/ops`。替换成该站点的绝对路径，配置同一管理库的 `LOOM_DEVOPS_DATABASE_URL`。导入器需要写站点配置和候选目录，管理器和执行器应能访问相同路径。凭据、内部路径和收件配置留在站点，公开的 `label`、`location` 只填可展示的信息。

以下仅示例已有管理器来源的 `sources.<来源键>.upstream`，保留原有 `project`、`revisions`、`current` 等字段。

```json
{
  "kind": "github_release",
  "repository": "https://github.com/wyw-ai/loom-devops-use",
  "ref": "main",
  "artifact": "manager.zip",
  "inbox": "/srv/ops/spool/servers",
  "manager": true
}
```

| 方式 | 核对范围 |
| --- | --- |
| OIDC 收件箱 | 上例的 `inbox` 指向接收端的 `<spool>/servers`。按仓库、分支、制品和可选 `pin` 筛选，取运行序号和重试序号最大的回执。同分支拒绝旧序号覆盖。未收到新构建时只能说明已签收的最新候选 |
| 公开 GitHub Release | 去掉上例的 `inbox` 或显式设 `transport="github_release"` 才走网络。无自动降级。仅支持公开仓库，核对分支头提交、可选 `pin`、正式标签 `loom-ci-<完整提交>`、`source.json` 与指定资产的长度和摘要。本仓仅主分支自动发布这种 Release |
| 工作区 | `kind="workspace"`，`workspace` 为批准的绝对目录，按需用 `relative` 限定子目录。导入前后复核内容，把独立快照放在 `<home>/updates`。目录中不要混入凭据、状态或导入器的输出 |
| 固定镜像 | `kind="image"`，`location` 填镜像名，`ref` 填已批准的来源修订。该快照清单只能有一个 `registry` 或 `offline` 镜像制品。站点 `pins["镜像名:标签"]` 固定本地镜像 ID，构建时再次核对。检查不会遍历远端标签或自动拉取新镜像 |
| 手工快照 | 仅人工导入时设 `kind="manual"`。缺少 `upstream` 表示未绑定。保留原有快照和 Release，不能推断上游版本 |

普通服务端制品去掉 `manager`，用 `template` 指定已核准的模板修订，`replace` 指定模板中已有文件的相对路径，文件名必须与 `artifact` 一致。导入器校验模板并在副本中替换文件。管理器走专用暂存，限 `devops` 或 `devops-manager` 项目的 `manager.zip`，另受宿主的 32 MiB 包大小和依赖兼容检查约束。

## 验证与恢复

授权操作者查询目标部署、执行 `check_updates` 并访问运行和候选两方来源。检查后对照提交、制品摘要和当前 Release，确认尚未切换。若返回 `unavailable`，核查收件回执、套接字、访问权限和在途操作。需要限定单次构建时，可在非本机调用者的授权中用 `updates_only[部署标识]` 绑定 `repository`、`commit`、`sha256`。它只允许向指定运行部署发布当前已核验的不同修订，参数仅限部署与修订，不额外授予发布权。

获准后按[更新契约](spec/reference/actions.md#updates)预览和确认。自更新使用[原站点的管理器部署](self-host.md)，断线查原操作。完成后核对真实运行版本、健康和历史出处。回退时选择本部署曾成功且仍获准的 Release，保留现有数据。备份时一并保留站点配置、管理库、快照和自更新程序包。

## 长连接服务的滚动更新与重启

仅当两个 Docker 副本均接流量、应用可自行收尾且客户端支持重连时，站点管理员可在 `site.json` 的 `environments.<环境>.slots.<位置>.units.<单元>` 中与 `members` 同级设置 `"graceful_stop_seconds": 35`（整数 1–120 秒）。OIS 自身收尾约需 22 秒。未配置时仍按原规则等待旧 worker 退出或确认目标 TCP 连接排空。

执行器逐台核验另一副本健康，确认 Docker 网关的新 Nginx worker 已接管、旧 worker 已退出或正在关闭，等待 12 秒重试窗口并复核目标身份，再用 `docker stop --time -1` 让应用结束已有连接。该配置只限制客户端等待时间。超时按 `outcome_unknown` 处理，核对原操作和容器状态后再继续，禁止强杀。
