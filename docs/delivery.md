# 应用交付速查

## 找到应用和版本

用 inspect(query=名称) 搜索，inspect(application=应用名) 看详情。inspect(view=builds) 看构建节点和任务，inspect(view=artifacts) 看输出与摘要，inspect(view=releases) 看 Release 及去向。传 application 缩小范围，按 release_id 或 artifact_id 追溯，分页沿用原过滤条件。候选、待核验和已撤回的内容不可当作可用版本。

## 构建与部署

服务只构建选 options(intent=build, application=应用名)。用已有版本上线选 options(intent=reuse, application=应用名, release_id=构建回执中的版本, environment=目标环境)，无需重建。首次从来源构建并上线用 launch。回滚已运行的服务才用 rollback。部署后核对实际 Release 和健康状态。

## 下载中心

安装包构建用 options(intent=build, target=download, application=应用名)，默认私有。明确要求公开时选择构建回执里的 share_ref，或用 options(intent=distribute, target=download, application=应用名, release_id=版本) 核对文件。撤销公开下载用 withdraw 和同样的 target、release_id。查看现有链接用 inspect(view=downloads)，查看变更记录用 inspect(view=deliveries)。不要公开私有地址。

## Registry 上架与推荐版本回退

从源码构建 OIApp 或 Bundle 时，用 options(intent=build, target=registry) 查配方，已知包名可直接加 application=包名。用 package_kind=app 或 bundle 区分同名包。预览要确认仓库、提交、平台和版本。按 preview → apply → get_operation 完成构建，制品只进入候选区。没有配方时核对软件源和可用的构建服务。已收到所需的 CI 候选可直接预览分发。

若要求上架，继续选择同一仓库、种类和版本的候选，核对本次构建摘要，再单独确认分发。首次发布 Bundle 要先上架尚未发布的成员。更新已有关联 Bundle 的成员只分发该成员，预览中核对所有联动变更，无需再构建 Bundle。分发成功后核对回执和推荐版本，不自动更新设备。

用 inspect(view=distribution, application=包名) 核对平台和关联的 Bundle。上架用 options(intent=distribute, target=registry, application=包名)。成员变化时系统重组依赖它的 Bundle，未变化成员继续锁定原版本。用 inspect(view=dependencies, application=包名) 查成员、摘要和使用方。

撤回当前推荐用 inspect(view=releases, application=包名)，取 recommended=true 的 withdraw 对象作为 options 的参数，即 intent=withdraw, target=registry, release_id=当前推荐版本。先核对预览中的历史目标和平台。一个包一次推荐变更，若要一起回退，先核对依赖，逐个确认相应 Bundle 和成员。回退不删包、不调整已安装设备。使用 history(view=distribution) 核对批次。

## 提交与核验

变更均以 preview(ref) 核对范围，授权且批准后 apply(plan_ref, confirm=true)。处理中复查原 operation_id，不重复提交。按用户目标验证下载文件、运行健康或推荐指针。
