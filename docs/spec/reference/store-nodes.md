# 应用商店的安装目标

商店里的条目可以在多个环境重复使用。站点决定给哪个环境提供哪些应用来源、运行位置和节点能力。下面的路径和名称都只是示例，先按实际节点安装并验证执行程序。软件源仓库只能声明能力标识和应用引用，不能提交要在目标机执行的命令。

## 应用和套件

- 优先核对显式的 `store_bindings`（完整条目 key 到已批准来源 ID 的映射）。没有映射时按可信官方标识、仓库和清单、镜像引用匹配。只看名字容易误认同仓的其他应用。外部资源需要已登记且能核实状态，站点关联的容器或系统服务按 `catalog_links` 实查。对同类多个实例，展示候选，不能自行改绑。
- 仓库条目使用现有 GitHub 接入流程。环境有可用部署池时可以直接按 `source.repository` 与可选的 `source.manifest` 提交预览。先尝试复用已登记来源，否则固定源码、识别清单并在预览里为本套件的每个新部署保留不同的位置。容量不足或必需输入缺失时指出具体缺项。提交时重新校验版本、授权、依赖和位置。
- 镜像条目使用 `source.image`，例如 `nginx:1.28-alpine`。可填 `source.port` 指定唯一的容器 TCP 探测端口；镜像已在本机且只公开一个 TCP 端口时自动推断。缺少本地镜像时预览通过 Docker 解析目标平台的清单，确认后按摘要下载。使用独立内网，不占用宿主机业务端口。PostgreSQL 17 和 Redis 7 沿用数据服务适配器，各自生成独立数据目录和访问配置，不能借用其他环境的挂载。
- 纯空白环境可在具备本机 Docker、可写持久目录和 `network.namespace` 的站点声明 `store_runtime` 为 `docker`。已有 Docker 运行位置或 GitHub 部署池的环境会自动识别运行能力。实际运行 Docker 的节点需要能读取同一路径的状态目录。商店不会代配应用专属密钥和外部服务授权。
- 安装套件展开同一软件源内的成员。共享依赖沿用[应用部署约定](../../application-deployment.md)，先发布提供方，再对消费者重新做发布预检。由原有发布队列验证制品、资源分配和实际运行状态。重复出现的同一成员只处理一次。
- 默认复用健康的已有部署，存在多个部署时需要先选清目标。明确要求更新才检查并发布站点来源的当前版本。修复异常的运行中应用仅尝试重发原版本，版本已撤回或数据不兼容时仍会阻塞。停止、交接或来源冲突的部署必须先单独处理。
- 有明确阻塞项时默认不执行。用户明确同意仅安装可用部分时，套件预览可传 `changes.allow_partial=true`。被阻塞的项和依赖它们的项标为跳过。仍须至少有一项实际变更。运行中出错即停，保留已验证结果。重新预览可复用已成功的组件，不自动回滚其他应用、删除共享数据或切换既有来源。
- 原操作 ID 用于续查。应用子操作在同一事务中关联商店步骤和发布队列，接管时先找原回执。结果不明时先对照节点和原操作核实，避免再次提交。

## 节点与权限

以下为 `site.json` 片段。保留原有源、运行位、环境和授权。将节点配置加入对应环境，再为获准操作者追加 `store_nodes` 的节点 ID。节点和执行器、OIC 的绑定由本机管理员负责，连接 OIS 本身不会赋予主机管理权。

```json
{
  "environments": {
    "lab": {
      "store_bindings": {"team/notes": "approved-notes"},
      "store_nodes": {
        "builder": {
          "name": "Windows 构建机",
          "platform": "windows",
          "argv": ["C:/Python/python.exe", "-I", "-B", "C:/DevOps/providers/store_host.py", "C:/DevOps/node.json"],
          "capabilities": ["git", "python", "oic", "build-use", "msvc"],
          "timeout": 600
        }
      }
    }
  },
  "grants": {
    "operator": {
      "environments": ["lab"],
      "store_nodes": ["builder"],
      "actions": ["discover", "status", "preflight", "get_operation", "deploy"],
      "approvals": ["deploy"]
    }
  }
}
```

- 工具包目标按环境、节点授权、操作系统和能力检查。省略节点时只在存在唯一适用节点时自动选择。查看需要可见环境和节点，执行缺失能力的安装还需要该环境的 `deploy` 动作及审批。套件中的应用仍独立核验来源、项目、部署范围、发布及相关资源权限。
- `argv` 由站点预设，程序路径为绝对路径，在推进该安装任务的进程所在机器调用。多副本站点必须确保各副本指向同一目标及同一份回执。远程机器需提供已受信的转接程序，把下述协议传至指定机器。不可把目录提供的参数拼入命令。
- [本机适配器](../../../providers/store_host.py) 只依赖 Python 标准库。示例给本机 Windows 使用。Linux Docker 节点把 `platform` 设为 `linux`，能力设为 `docker`、`compose`、`executor`，程序和配置路径相应改为 Linux 路径。

## 目标机配置

`node.json` 放在目标机受保护的专用目录。站点进程须能读取，安装时可在该目录下创建 `.loom-store-operations` 回执。以下安装、检查程序均由节点管理员提供，示例没有替用户部署 OIC 或新开远程访问。

```json
{
  "version": 1,
  "platform": "windows",
  "capabilities": {
    "git": {},
    "python": {},
    "msvc": {},
    "oic": {"check": ["C:/DevOps/node-ctl.exe", "check-oic"]},
    "build-use": {
      "check": ["C:/DevOps/node-ctl.exe", "check-builder"],
      "install": ["C:/DevOps/node-ctl.exe", "install-builder"],
      "timeout": 480
    }
  }
}
```

- 内置探针支持 Git、当前 Python 3.10+、MSVC、Docker 引擎、Compose V2、Node、Rust 和 .NET。Docker 引擎拒绝访问时停下核对，不尝试覆盖既有安装。
- `check` 和 `install` 为绝对程序路径开头的固定参数数组。探针应只读，15 秒内返回。退出码 0 表示已可用，1 表示确认缺失，其他值表示故障。缺失且无安装程序时明确阻塞。安装程序退出成功后还要重新检测。配置变更后须重新预览。
- OIC 探针应确认约定设备已接入。构建机还须核对受托 OIS 上 `build-use` 的实际就绪状态、平台及批准的配方，随后可按[构建规范](../architecture/builds.md)验证具体构建目标。Executor 探针应核对该环境的绑定和心跳。只检查二进制文件存在不能证明节点已就绪。
- 安装程序可从环境变量 `LOOM_INSTALL_ID` 获取步骤的幂等标识。站点层超时应大于安装及复查时间之和。默认安装超时 540 秒，站点层 600 秒。安装中断后相同标识优先复查，结果不明时不自动重复安装。

## 转接协议

执行程序通过标准输入接收一个 UTF-8 JSON 对象，通过标准输出只返回一个 JSON 回执。检查请求为 `{"action":"inspect","capabilities":["git","build-use"]}`。返回当前 `platform`、策略摘要 `policy`（64 位小写十六进制）和逐项 `capabilities`，如 `{"git":{"state":"ready"},"build-use":{"state":"missing"}}`。摘要应绑定适配器、节点策略和安装程序版本。安装请求用 `action=install`，一次只传一个能力，同时携带预览的 `policy` 和唯一 `request_id`。节点必须拒绝策略不匹配的请求。

状态包括 `ready`、`missing`、`blocked`、`failed`、`unknown`。错误只附带稳定的 `code`，不要回传脚本输出、路径或凭据。回执上限 64 KiB。节点管理员更新受托程序时应同步修订配置，避免旧预览继续生效。
