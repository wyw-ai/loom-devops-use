# DevOps 开发指南

## deployment.yaml 速查 · 原生运行与依赖绑定示例

先看项目文件和运行位置说明。单应用写 deploy/deployment.yaml，同仓多应用各写 deploy/<应用标识>/deployment.yaml。能推断就保留原配置。只声明自己的单元。

~~~yaml
version: 2
project: report-worker
units:
  worker:
    native: {file: worker.py}
    bindings: {database: db}
dependencies:
  db: {kind: resource, capabilities: [postgres], allocate: true}
~~~

- 按运行位置替换标识、单元名与入口。来源四选一，路径相对仓库根。还可将 native 一行换成 `dockerfile: {file: Dockerfile, context: .}`、`compose: {file: compose.yaml, service: api}` 或 `oiapp: {file: app.yaml}`。执行方式由环境提供，清单不写命令或密钥。
- HTTP 服务加顶层 `endpoints: {public: {unit: worker, protocol: http, port: 8080, health: /health, default: true}}`，按实际服务修改。
- bindings 左侧是运行位置定义的输入槽，右侧是 dependencies 的别名。顶层 inputs 另列环境输入名。凭据由环境注入。
- 复用资源按 capabilities 匹配，每项各写依赖和绑定。需专属分配时加 allocate: true，直接复用时省略。依赖另一应用用 kind: deployment。普通复用省略 share。只有多个消费者须绑定同一契约角色才指定 share。
- 明确单元、入口和依赖后写清单。用 preview 查缺项，按需查约定。文件名、槽名、环境变量和端口以项目与环境为准。

## 来源与发布顺序

- 本地工作区来源须接入站点。自动采集快照时，保存源码和清单，等采集完成再选候选。普通目录不会自动上传。
- GitHub 先用 inspect(query=仓库地址) 查来源。只登记选 github_register，同时上线选 connect。默认省略应用名和端口。
- 已有来源首次发布用 options(intent="launch",environment=环境,query=应用) 取候选。preview 核对快照、分配与缺项。获批后 apply，用 get_operation 核实。发布后改源码要再次发布才生效。

遇到 application_selection_required 选应用，github_port_required 补容器端口。deployment_inputs_required 按缺项补条件，approved_binding_delivery 需授权注入适配器，approved_runtime_slot 需匹配的运行位置。

## 商店与依赖

inspect(view="store") 选工具包或套件，按步骤 id 补 changes.inputs、changes.selections 再预览，见 docs(doc="store")。依赖顺序查 inspect(view="assembly",environment=环境)。shared_binding_conflict 核对共享组和迁移影响。

## 构建与下载

文件用 target=download，build 默认私有，公开选 distribute。节点查 inspect(view="builds")。见 docs(doc="deployment",section="build.targets")。

## 更新、回滚与故障

用 `inspect(deployment=部署,updates=true)` 检查更新。选 `options(intent="update",deployment=部署)`，预览固定版本。查历史用 `history`。回滚选 `options(intent="rollback",deployment=部署)`，核对原有数据与共享依赖。失败先用 `diagnose` 查原因，核实业务就绪。

## 确认可用范围

部署状态看操作回执和 inspect。内部按运行位置取端点。公网查 inspect(view="network") 的实际入口。按需开放路由。说明未验范围。
