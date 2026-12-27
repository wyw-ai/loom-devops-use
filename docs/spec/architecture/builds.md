# 构建节点与制品

应用的来源固定到提交和快照。一次构建选择其中一个目标，得到不可变 Release。构建平台和部署环境独立。服务由 Executor 的 Docker 或已登记原生适配器构建，OIApp 与 Bundle 由目录配方打包交付 Registry。下载目标从授权 OIS 发现 build-use。三条交付路径各自保留验证方式，不能拿本地镜像标识当下载文件，也不能让公开链接授予设备安装权。

## 桌面与其他文件

```yaml
version: 2
project: desktop
units: {}
build:
  targets:
    win:
      platform: windows/amd64
      requires: [node, rust]
      recipe: desktop-win
      outputs: [desktop-setup.exe]
      distribution: download
```

仅文件交付允许空 units。配方在构建机由操作者预置，限制仓库、可构建的提交、命令和输出路径。清单只引用名称，不携带命令、环境变量或密钥。站点配置 build_oi 的 url、instance_id、grant_file，与网关使用相同的 OIS 访问约束。目录按授权实时计算，无需单独注册机器。接入机只需 OIC 与工具链。可为站点指定 download_base_url 作为可分享地址的前缀。多实例必须共享站点制品目录。

Manager 在预览时绑定来源、目标、节点和动作来源。OIS 返回修订号时同时固定该修订，目录不提供修订时依靠实例标识、动作来源和配方授权核对。提交沿用原操作。Executor 使用 operation_id 作为任务标识，按原节点和原任务查询或重试。跨进程使用已有指令、执行权与回执，构建机无需加入管理集群。只接收声明的文件名，分块下载、校验长度和摘要，在站点 artifacts 目录按内容原子落盘，全部成功再登记。日志受审计授权保护。发布和撤销只改变单个文件的可见性，不能改写 Release 或影响运行实例。

## 站点接入

将 DevOps 已有的 OIS 消费者授权给 build-use 实例的 capabilities、build、status、logs、cancel、read_artifact。站点配置例如

```json
{
  "build_oi": {
    "url": "https://ois.example.org",
    "instance_id": "example",
    "grant_file": "/run/secrets/build-consumer"
  },
  "download_base_url": "https://devops.example.org"
}
```

Manager 和 Executor 均需可读该授权文件。仓库匹配使用 owner/repo。构建机可核对本地 Git 引用，也可在配方中配置 fetch，先从预置远端更新指定的跟踪分支。两种方式都要求获准的引用指向预览的提交。分支已前移时须重新核对来源，不能悄悄改用新提交。

代理转发 /downloads/ 与 /artifacts/ 时保留路径。授予 history、项目与来源后可查看及下载私有文件，查看其他操作者的构建需要 audit.others，读日志需要 audit.logs。发起构建依赖 build，公开和撤销依赖 share_artifact，变更同时检查 approvals。公开 URL 变化后旧链接保持失效，已经下载的副本无法收回。
