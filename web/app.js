'use strict';
const $ = id => document.getElementById(id);
const paths = {
  store:'M3 10v10a1 1 0 0 0 1 1h16a1 1 0 0 0 1-1V10M2 8l2-5h16l2 5a2.5 2.5 0 0 1-5 0 2.5 2.5 0 0 1-5 0 2.5 2.5 0 0 1-5 0 2.5 2.5 0 0 1-5 0M9 21v-6h6v6',
  database:'M3 6a9 3.5 0 1 0 18 0 9 3.5 0 1 0-18 0M3 6v12c0 4.6 18 4.6 18 0V6M3 12c0 4.6 18 4.6 18 0',
  chat:'M6 4h12q3 0 3 3v8q0 3-3 3h-8l-6 4v-4q-2 0-2-3V7q0-3 4-3zM7 11h.1M12 11h.1M17 11h.1',
  link:'M10 14a5 5 0 0 1 0-7l3-3a5 5 0 0 1 7 7l-3 3M14 10a5 5 0 0 1 0 7l-3 3a5 5 0 0 1-7-7l3-3',
  key:'M11 13a6 6 0 1 1 3 3L7 23H2v-5l2-2h3v-3zM17 7h.1',
  shield:'M12 2l8 3v6q0 7-8 11-8-4-8-11V5l8-3zm-4 10 3 3 5-6',
  arrow:'M3 12h18m-7-7 7 7-7 7', right:'m9 6 6 6-6 6', down:'m6 9 6 6 6-6', sort:'m8 9 4-4 4 4m-8 6 4 4 4-4',
  stack:'m2 7 10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5',
  box:'m3 7 9-5 9 5v10l-9 5-9-5zM3 7l9 5 9-5M12 12v10M7.5 4.5l9 5',
  grid:'M3 3h7v7H3zm11 0h7v7h-7zM3 14h7v7H3zm11 0h7v7h-7z',
  download:'M12 3v12m-5-5 5 5 5-5M3 15v4q0 2 2 2h14q2 0 2-2v-4',
  hammer:'M4 4q6-4 11 1l6 6-4 4-3-3-2-1-9 10-2-2 9-10-1-2q-1-2-5-3zM14 12l4-4',
  flow:'M9 3h6v5H9zM3 16h6v5H3zm12 0h6v5h-6zM6 16v-4h12v4M12 8v4',
  clock:'M3 11a9 9 0 1 1 2 7M3 5v6h5m4-4v6l3 2',
  folder:'M2 7q0-3 3-3h5l2 3h8q2 0 2 2v9q0 2-2 2H4q-2 0-2-2zM2 10h20',
  server:'M3 3h18v7H3zM3 14h18v7H3zM7 6.5h.1M7 17.5h.1',
  computer:'M4 3h16a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2ZM12 17v4m-4 0h8',
  logout:'M10 4H5Q3 4 3 6v12q0 2 2 2h5M9 12h12m-5-5 5 5-5 5',
  settings:'M10 2h4l.6 2.5 2.4 1.4 2.5-.7 2 3.5-1.8 1.9v2.8l1.8 1.9-2 3.5-2.5-.7-2.4 1.4L14 22h-4l-.6-2.5L7 18.1l-2.5.7-2-3.5 1.8-1.9v-2.8L2.5 8.7l2-3.5 2.5.7 2.4-1.4zM15.5 12a3.5 3.5 0 1 1-7 0 3.5 3.5 0 1 1 7 0',
  panel:'M5 4h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V6q0-2 2-2zm4 0v16',
  search:'M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0ZM16 16l5 5',
  moon:'M21 14A9.5 9.5 0 0 1 10 3 9.2 9.2 0 1 0 21 14Z',
  sun:'M17 12a5 5 0 1 1-10 0 5 5 0 1 1 10 0M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1 1m12 12 1 1M5 19l1-1M18 6l1-1',
  refresh:'M20 10a8 8 0 0 0-14-4L3 9V3m0 6h6m-5 5a8 8 0 0 0 14 4l3-3v6m0-6h-6',
  plus:'M5 12h14M12 5v14', expand:'M4 9V4h5m6 0h5v5m0 6v5h-5m-6 0H4v-5',
  filter:'M3 7h10m4 0h4M3 17h4m4 0h10M17 7a2 2 0 1 1-4 0 2 2 0 1 1 4 0M11 17a2 2 0 1 1-4 0 2 2 0 1 1 4 0',
  x:'m6 6 12 12M6 18 18 6', pulse:'M2 12h5l3-9 4 18 3-9h5',
  external:'M13 4h7v7m0-7L9 15m0-10H5Q3 5 3 7v12q0 2 2 2h12q2 0 2-2v-5',
  copy:'M9 9h12v12H9zM5 15H3V3h12v2', check:'m5 12 5 5L20 6',
  terminal:'M4 5l7 7-7 7m9 0h7', branch:'M6 3v13m-3 3a3 3 0 1 0 6 0 3 3 0 1 0-6 0M15 6a3 3 0 1 0 6 0 3 3 0 1 0-6 0M18 9q0 5-6 5t-6 2',
  cube:'m12 2 9 5v10l-9 5-9-5V7zM3 7l9 5 9-5m-9 5v10',
  spark:'M11 3q1 9 9 10-8 1-9 9-1-8-9-9 8-1 9-10zM19 2v6m-3-3h6',
  world:'M22 12a10 10 0 1 0-20 0 10 10 0 1 0 20 0ZM2 12h20M12 2c-6 4-6 16 0 20 6-4 6-16 0-20Z',
};
function node(tag,css='',...children){
  const n=document.createElement(tag);
  n.className=css;
  for(const child of children) if(child!=null)n.append(child);
  return n;
}
function svg(ref,css=''){
  const ns='http://www.w3.org/2000/svg';
  const s=document.createElementNS(ns,'svg'),path=paths[ref];
  s.setAttribute('aria-hidden','true');
  s.setAttribute('class',css||(path?'ico':'object'));
  const p=document.createElementNS(ns,path?'path':'use');
  if(path){s.setAttribute('viewBox','0 0 24 24');p.setAttribute('d',path)}
  else p.setAttribute('href','#'+ref);
  s.append(p);
  return s;
}
document.querySelectorAll('[data-icon]').forEach(i=>i.replaceWith(svg(i.dataset.icon)));
document.querySelectorAll('.host').forEach(n=>n.textContent=location.host);
const actions={...netActions,publish:'构建并发布',deploy:'复用已有版本',rollback:'回滚版本',build:'构建候选版本',set_ingress:'调整域名',change_runtime:'启停与副本',undeploy:'下线部署',backup:'备份',restore:'恢复备份',prune:'清理旧制品',set_policy:'设置维护策略',save_project:'登记应用',remove_project:'移除应用'};
const kinds={project:'应用',environment:'运行环境',deployment:'部署'};
let choices={};
const results={queued:'排队中',running:'执行中',succeeded:'已完成',failed:'失败',blocked:'受阻',not_accepted:'尚未受理',cancelled:'已取消',unknown:'待核实',rolled_back:'已回滚'};
const steps={receipt:'已核对执行回执',verifying_pair:'等待管理和执行节点就绪',coordinating:'已确定发布负责人',takeover:'接管发布',dispatched:'已交给执行节点',pair_ready:'管理与执行版本已核对',executor_finished:'执行完成',reassigned:'已改派未领取步骤',definition_committed:'配置已保存',recovering:'正在恢复',recovered:'恢复完成',started:'开始执行',verified:'验证通过',switching:'切换版本',healthy:'健康检查通过',build:'构建制品',ingress:'更新入口',scale:'调整副本',restart:'重启部署',probe:'健康检查',...results};
const states={running:'运行中',stopped:'已停止',removed:'已下线',failed:'失败',starting:'启动中',unknown:'待核实'};
const errorText={
  adoption_blocked:'接管核对未通过。请核对部署详情中的现场差异、更新来源和回退条件。',
  live_state_changed:'运行实例已变化。请在执行宿主重新核对，再刷新部署详情。',
  source_binding_conflict:'来源与运行版本不匹配。请核对制品回执和部署清单。',
  gateway_scope_required:'发布需要网关路由的管理权。请在「网关管理 → 配置与归属」核对相应入口。',
  gateway_offline:'网关暂不可用。请检查接入状态与 OI 授权。',
  gateway_drift:'现场配置或归属已变化。请刷新后核对差异。',
  ownership_conflict:'部分配置已受保护、由其他管理方维护或超出权限。请刷新并重新选择。',
  listener_required:'站点有多个对外监听或缺少默认协议。请先内网发布，再到域名与路由选择协议和端口。',
  invalid_address:'请输入有效的公网 IPv4 地址。',edge_exists:'节点标识或地址已存在。',zone_exists:'根域名已登记。',
  listener_denied:'该端口未获准作为业务入口。',port_denied:'该端口未获准，请核对站点允许范围和保留端口。',
  port_conflict:'端口已占用。请换一个端口，或在新建线路时留空让站点分配。',
  invalid_weights:'请为每个副本指定 1 到 100 的整数权重。',certificate_mismatch:'证书与域名或公网地址不匹配。',
  missing_edges:'请至少选择一个节点。',unknown_edge:'该公网节点未登记。',route_conflict:'同一监听下已存在该路径。',
  domain_denied:'该域名或解析区域未获授权。',zone_denied:'未授权此区域。',zone_in_use:'请先移除该区域下的解析记录。',record_in_use:'请先解绑使用该记录的路由。',
  managed_record:'请在托管 DNS 侧处理此记录。',line_in_use:'请先解绑使用该线路的路由。',edge_in_use:'请先撤销身份并解除解析和线路关联。',
  dns_provider_required:'站点尚未配置托管 DNS。',
  unsupported_replica_action:'该运行方式目前不支持此副本操作。',already_enrolled:'该节点已绑定，请刷新查看。',
  denied:'凭据无效或没有访问权限',read_only:'当前站点只允许读取',stale_plan:'资源已变化，请重新预检',approval_required:'尚未收到站点批准，请保留这份计划。',invalid_input:'请检查变更参数',invalid_fields:'请核对参数名称和必填项',not_found:'没有找到该资源',not_running:'应用未运行',manager_busy:'站点繁忙，请稍后再试',stale_cursor:'资源已变动，请刷新后重试',dns_not_ready:'解析尚未就绪',tls_not_ready:'证书尚未就绪',business_not_ready:'业务响应尚未通过',wrong_route:'命中其他入口',auth_not_enforced:'访问控制未生效',network_unavailable:'网络不可用'};
Object.assign(errorText,{
  unsupported_transport:'请选择可用的连接方式。',transport_denied:'站点已禁用此连接方式，请刷新后重新选择。',
  transport_requires_environment:'请先选择回源环境。',invalid_transport_settings:'请管理员检查站点启用的连接方式和默认值。',
  direct_origin_required:'请管理员先为此环境配置可信的回源地址。',direct_has_no_control_port:'直连无需隧道端口。',
  direct_unreachable:'请核对专网可达性及回源地址。',direct_bind_failed:'请检查环境的回源地址和端口占用。',
  line_denied:'请检查节点和环境的关联权限。',route_denied:'请检查受影响路由的管理权限。',
  tunnel_capacity_exhausted:'站点端口不足，请管理员检查可分配范围。',line_unreachable:'请检查两端网络及端口放行情况。',
  frp_exit:'请查看 FRP 进程日志和端口占用。',frp_install_retry:'正在重试安装 FRP，请检查下载网络。',
  frp_binary_missing:'请在两端预装 FRP，或允许自动下载。',
  wireguard_linux_required:'WireGuard 需要两端运行 Linux。',wireguard_tools_missing:'请在两端安装 iproute2 和 wireguard-tools。',
  wireguard_permission:'请检查两端进程的网络管理权限（CAP_NET_ADMIN）。',wireguard_key_error:'请检查本机密钥目录权限。',
  wireguard_peer_pending:'正在等待对端登记。',wireguard_peer_invalid:'请检查对端的 WireGuard 配置。',
  wireguard_pool_exhausted:'地址池不足，请管理员检查在用线路。',invalid_wireguard_pool:'请管理员检查 WireGuard 地址池设置。',
  wireguard_address_conflict:'请检查地址池和已有网段是否重叠。',wireguard_interface_conflict:'请核对两端的网卡名称占用情况。',
  wireguard_config_failed:'请检查两端内核支持和网络管理权限。',wireguard_port_busy:'UDP 端口已被占用，请更换端口。',
  wireguard_unreachable:'请核对公网节点的 UDP 端口和两端握手状态。',
  binding_required:'请核对依赖资源及使用权限。',
  missing_resource:'没有符合要求的资源。请在目标环境的「资源与配置」核对能力、健康状态、剩余容量和权限。',
  missing_capability:'目标环境缺少所需能力，请检查「资源与配置」。',
  quota_exceeded:'资源配额不足，请核对环境容量、已有分配和保留记录。',
  binding_denied:'没有使用此资源的权限，请核对环境授权。',
  allocation_review_required:'资源分配记录与当前配置不符，请管理员确认资源归属。',
  migration_review_required:'当前版本或候选缺少已核准的数据兼容证明。请管理员核对数据格式、备份和回滚方案后再发布。',
  binding_change_requires_handoff:'本次变更会替换已绑定资源，请先让管理员确认迁移方案。',
  binding_delivery_unsupported:'当前运行方式不支持向此组件交付分配的资源。',
  invalid_allocation_provider:'资源提供方配置不完整，请联系管理员。',
  invalid_allocation_admin:'无法读取资源提供方的管理配置，请联系管理员。',
  allocation_adapter_failed:'资源提供方未完成分配，请核对操作记录。',
  stale_option:'可选内容已变化。请重新选择并预览。',
  invalid_path:'请检查部署清单在来源中的相对路径。',
  binding_unavailable:'已绑定的依赖不可用，请检查资源提供方的版本和健康状态。',
  mode_denied:'当前环境未开放此应用需要的运行模式，请检查环境与授权。',
  provider_not_configured:'请管理员为这个部署位置配置运行方式。',
  provider_offline:'运行环境的部署管理程序不可用，请管理员检查运行状态和配置。',
  provider_failed:'运行环境的部署管理程序执行失败，请管理员检查运行日志。',
  explicit_adoption_required:'这个位置需要先由管理员接管已有服务。',
  local_oic_unavailable:'目标主机的 OIC 不可用，请检查运行状态和配置。',
  unexpected_host:'OIC 的主机或通道与站点配置不符，请管理员核对部署位置。',
  service_not_registered:'应用尚未就绪或未完成注册，请检查 OIC 与 OIS 的连接。',
  official_service_unavailable:'服务未通过 OIS 验证，请检查运行状态和访问授权。',
  official_site_mismatch:'站点配置与批准的部署位置不符，请管理员核对来源和位置。',
  official_secret_missing:'服务凭据缺失或文件权限不符，请管理员检查凭据配置。',
  unexpected_instance:'OIC 上的实例与批准的配置不符，请管理员核对实例和服务权限。',
  unexpected_package:'OIC 上的应用包与批准的版本不符，请管理员核对来源和版本。',
  image_changed:'本机镜像与批准的版本不一致，请管理员重新核对。',
  data_source_mismatch:'数据目录和来源的授权不匹配，请管理员核对部署位置。',
  invalid_data_network:'数据库需要一条单独的 Docker 内部网桥。',
  invalid_data_path:'请检查数据目录和配置文件是否已准备好。',
  shared_data_network:'请管理员为数据服务分配独立内网。',
  health_failed:'应用未通过健康检查，请查看操作记录。',
  environment_conflict:'已有同名环境，请换个名称或到运行环境中编辑。',
  pool_full:'环境的部署容量已满，请更新部署、调整容量或选择其他环境。',
  invalid_capacity:'部署容量应为正整数，不得低于已用量或超过基础环境的上限。',
  admissions_paused:'此环境已暂停 GitHub 部署与更新，请换个环境或联系管理员。',
  project_conflict:'应用名已被其他来源使用，请在可选设置中指定不同的应用名。',
  invalid_github_url:'请粘贴仓库的 HTTPS 地址，例如 https://github.com/owner/repo，勿附带凭据、分支或路径。',
  invalid_build_provider:'请选择 DevOps 构建或 GitHub Actions。',
  invalid_build_options:'使用 GitHub Actions 时请填写工作流文件名和确切的产物名。',
  invalid_github_branch:'请检查分支名，例如 main 或 release/v1。使用默认分支时可留空。',
  github_edit_required:'请先到应用详情的「编辑构建设置」修改构建方式或分支。',
  github_login_required:'请在「设置」中核对 GitHub App 绑定和安装范围，或连接有权限的个人 GitHub 账号。',
  github_app_required:'请核对仓库地址。私有仓库需在「设置 → GitHub App 绑定」添加所属个人账号或组织的授权。',
  github_app_scope:'请核对仓库地址，并在 GitHub 的安装设置中检查仓库范围和组织审批状态。',
  github_app_disconnected:'请在「设置 → GitHub App 绑定」重新连接对应的个人账号或组织。',
  github_authorization_pending:githubApproval,
  github_login_expired:'个人授权已过期，请重新连接自己的 GitHub 账号。',
  github_configuration:'请站点管理员检查 GitHub App 绑定服务或个人授权配置。',
  github_build_pending:'已接收，后台构建中。请稍后再次检查更新，当前运行版本未变更。',
  github_not_authorized:'请核对个人 GitHub 账号的仓库权限，重新连接后再试。',
  github_service_authorization_required:'请在「设置 → GitHub App 绑定」检查仓库授权。若需审批，请联系仓库管理员按安装向导授权。',
  github_service_access_denied:'请联系仓库管理员核对 GitHub App 的安装范围和读取权限，由站点管理员确认绑定。',
  github_service_configuration:'请站点管理员检查无人值守更新使用的 github-use 绑定与 GitHub App 配置。',
  github_service_source_unavailable:'请管理员核对仓库、分支、产物及 GitHub App 安装范围。',
  github_access_denied:'当前授权无法读取该内容，请核对 GitHub App 或个人账号的仓库和工作流权限。',
  github_not_found:'请检查仓库地址、分支，以及 GitHub App 或个人账号的读取权限。',
  github_no_matching_run:'该提交还没有成功的工作流运行。请核对分支和工作流，构建成功后再试。',
  github_artifact_not_found:'未找到该提交的工作流产物，请核对产物名称和有效期。',
  github_workflow_not_found:'未找到工作流，请填写仓库内的工作流文件名，例如 build.yml。',
  github_artifact_unavailable:'无法下载工作流产物，请核对产物名称、有效期和读取权限。',
  github_rate_limited:'GitHub 请求次数已达上限，请稍后重试。',
  bad_reference:'请检查应用名或环境名。仓库名不适用时，请在可选设置中指定应用名。',
  invalid_github_revision:'未能确认仓库的提交号，请稍后重新预览。',
  github_unavailable:'暂时无法读取 GitHub 仓库，请检查地址、分支和读取授权后重试。',
  unsupported_github_project:'请确认源码或工作流产物的根目录有 index.html 或站点支持的 Dockerfile。',
  github_dockerfile_disabled:'此环境不允许构建这个 Dockerfile，请检查仓库授权或切换环境。',
  unsupported_dockerfile:'此 Dockerfile 使用了站点不支持的构建选项，请检查构建文件。',
  invalid_static_image:'站点未设置有效的静态站点镜像，请联系管理员。',
  github_port_required:'Dockerfile 未声明唯一端口，请在可选设置中填写服务监听端口。',
  invalid_port:'端口应为 1 至 65535 的整数。静态站点只支持端口 80。',
  github_source_too_large:'仓库超过站点导入限制，请精简文件后重试。',
  github_timeout:'下载仓库超时，请稍后重新预览。',
  invalid_github_archive:'仓库压缩包无法读取，请检查版本后重试。',
  invalid_github_path:'仓库中有不支持的文件名或保留路径，请检查源文件。',
  invalid_github_entry:'仓库包含不支持的文件类型，请移除符号链接等特殊文件。',
  endpoint_migration_required:'服务端口或端点发生变化，请联系管理员处理迁移。',
  busy:'已有相关操作在进行，请先查看操作记录。',
  slot_unavailable:'这里没有分配给当前应用的部署位置，请切换环境或让管理员分配。',
  deployment_exists:'这个位置已有部署，请在「已部署应用」里选择它来更新。',
  environment_offline:'运行环境离线，请切换环境或联系站点管理员。',
  domain_conflict:'域名和路径已被使用。请在「域名与访问」中查找现有绑定。',
  unknown_revision:'站点没有登记这个版本，请刷新后重新选择。',
  source_denied:'无法使用这个应用来源，请联系管理员检查授权。',
  source_changed:'来源内容与登记时不同，请管理员重新确认版本。',
  registry_migration_required:'请先将当前 Registry 索引迁入 PostgreSQL 并核对，再启用多副本。',
  chat_listener_migration_required:'首次托管 Chat 须安排端口交接。确认维护窗口后先停止原单实例，再启动托管版本。',
  invalid_rolling:'请核对滚动策略。至少保留一个可用副本，临时增量与最大不可用不能同时为零。',
  rolling_unsupported:'该运行时不支持此滚动策略。请核对可用容量与排空时间。',
  executor_unconfirmed:'执行端或管理端未确认新版本，已暂停后续切换，请核对节点状态。',
  scale_unsupported:'副本数超过已分配的容量，或此部署不支持调整副本。',
  zone_not_managed:'站点未管理这个域名，请先确认域名范围。',
  plan_expired:'计划已过期，请返回修改并重新预览。',
  stale_revision:'配置已更新，请刷新后再试。',
  dependency_in_use:'仍有使用者或保留的分配，请在「资源与配置」里核对。',
  stop_writes_first:'请先停止写入，再执行数据操作。',
  invalid_domain:'只填写完整域名，例如 music.example.com。',
  domain_denied:'当前应用未获准使用这个域名，请确认授权范围。',
  bad_release:'该构建不可用，可能已被清理，请重新选择。'
});
const stale=Symbol('superseded');
let loginRef='',page='project',env='',resources=[],catalog=[],routeChoices=[],currentRoute='',listCursor='',historyCursor='';
let dirty=false;
let target={},resource={},detail={},edit=null,plan=null,job=null,epoch=0,revision=0,panel=0,formVersion=0,noticeTimer;
const cache=new Map();
function notice(text,error=false){
  const msg=$('message');
  (document.querySelector('dialog[open]#editor')||document.querySelector('dialog[open]#drawer')||document.body).append(msg);
  msg.toggleAttribute('data-error',error);msg.textContent=text;msg.hidden=!text;
  clearTimeout(noticeTimer);
  noticeTimer=setTimeout(()=>msg.hidden=true,5000);
}
function safe(fn){
  return async e=>{
    e?.preventDefault();
    try{await fn(e)}catch(err){if(err!==stale)notice(errorText[err.message]||err.message,true)}
  };
}
function button(text,fn,css='normal',icon){
  const b=node('button',css,icon&&svg(icon),text);
  b.type='button';b.onclick=safe(fn);
  return b;
}
function copy(text){
  const b=button('',async()=>{
    await navigator.clipboard.writeText(text);
    b.replaceChildren(svg('check'));b.classList.add('copied');
    setTimeout(()=>{b.replaceChildren(svg('copy'));b.classList.remove('copied')},1500);
  },'icon','copy');
  b.title='复制';b.setAttribute('aria-label','复制');return b;
}
function options(el,list,value){
  el.replaceChildren(...list.map(([key,label])=>new Option(label,key)));
  if(list.some(([key])=>key===value))el.value=value;
}
function formatTime(v){
  if(!v)return '—';
  return new Date(v).toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false});
}
function targetOf(row){return {[row.kind]:row[row.kind]}}
function nameOf(row){return row.name||row[row.kind]||row.deployment||'—'}
// One row per deployment. A Compose component is a detail of that deployment.
const deploymentsOf=app=>catalog.filter(d=>d.kind==='deployment'&&d.state!=='removed'&&!d.infrastructure&&d.project===app);
function raw(d){return node('pre','',JSON.stringify(d,null,2))}
function badge(label,tone=''){return node('span','badge '+tone,node('b','dot'),label)}
function mark(row){
  const key=row.project||row.environment||nameOf(row);
  const seed=Array.from(key).reduce((x,l)=>x+l.charCodeAt(0),0);
  const glyph=row.kind==='environment'?'server':row.kind==='project'?'folder':['world','spark','box','terminal','flow','stack','server'][seed%7];
  return node('span','mark color'+(seed%5),svg(glyph));
}
function pairs(data){
  const dl=node('dl');
  for(const [title,value] of Object.entries(data)){
    if(value==null||value==='')continue;
    dl.append(node('dt','',title),node('dd','',Array.isArray(value)?value.join('、')||'—':value));
  }
  return dl;
}
async function call(action,input,credential){
  if(!loginRef&&!['browser_login','browser_resume'].includes(action))throw stale;
  const headers={'Content-Type':'application/json','X-Loom-Console':loginRef||'1'};
  if(credential)headers.Authorization='Bearer '+credential;
  const timeout=['preview_github','interaction.preview','check_updates'].includes(action)||action.startsWith('github_app.')?120000:30000;
  const id=epoch,controller=new AbortController(),timer=setTimeout(()=>controller.abort(),timeout);
  let r,data;
  try{
    r=await fetch('/v1/call',{method:'POST',redirect:'error',credentials:'same-origin',signal:controller.signal,
      headers,body:JSON.stringify({action,input})});
    data=await r.json();
  }catch{throw Error('无法读取站点响应，请检查连接')}
  finally{clearTimeout(timer);if(id!==epoch)throw stale}
  if(r.status===401){expireLogin();throw stale}
  if(!r.ok)throw Error(data.error||'请求失败');
  return data;
}
async function discover(input={include_choices:true},retry=true){
  const all=[];let cursor,available;
  try{
    do{
      const res=await call('discover',{...input,limit:50,...(cursor?{cursor}:{})});
      if(!cursor)available=res.choices;
      all.push(...res.items);cursor=res.cursor;
    }while(cursor);
  }catch(e){if(e.message==='stale_cursor'&&retry)return discover(input,false);throw e}
  return {items:all,choices:available||{}};
}
function mobile(){return matchMedia('(max-width:800px)').matches}
function nav(open){
  $('app').classList.toggle('open',open&&mobile());
  $('sidebar').inert=mobile()&&!open;
  $('toggle').setAttribute('aria-expanded',String(mobile()?open:!$('app').classList.contains('fold')));
}
$('toggle').onclick=()=>{if(!mobile())$('app').classList.toggle('fold');nav(true)};
$('scrim').onclick=()=>nav(false);
$('settings').onclick=safe(()=>githubAppDialog());
matchMedia('(max-width:800px)').onchange=()=>nav(false);
$('theme').onclick=()=>{
  const dark=document.documentElement.classList.toggle('dark');
  $('theme').replaceChildren(svg(dark?'sun':'moon'));
};
function signout(initial=false){
  $('loginActor').textContent=$('loginActor').title=$('loginGrant').textContent='';
  $('loomError').hidden=true;
  if(!initial||!githubReturn)clearGithubDraft();
  clearTimeout(expiryTimer);clearTimeout(poll);
  epoch++;revision++;panel++;formVersion++;loginRef='';env='';currentRoute='';page='project';
  choices={};resources=[];catalog=[];routeChoices=[];cache.clear();plan=job=edit=null;target={};resource={};detail={};selectedChange=null;
  historyCursor=listCursor='';dirty=false;resetInventory(initial);
  wireObserver.disconnect();$('track').onclick=$('fields').oninput=null;
  $('confirm').textContent='确认执行';$('filter').value='';$('editTitle').textContent=$('kind').textContent='';
  $('changeTitle').textContent='';
  document.querySelectorAll('dialog[open]').forEach(d=>d.close());
  for(const e of ['list','result','record','details','routes','planView','fields','graph','flowSelect','flowHealth','expanded','summary','networkIntro','changeScope','resourceIcon','envName','subtitle','count','appCount','envCount','taskBody','taskScope','attention','purpose'])$(e).replaceChildren();
  for(const e of ['args','publishDomain','routeDomain','routeEndpoint','credential'])$(e).value='';
  for(const e of ['preview','status','history','confirm','next','progress','health','updates','networkTab'])$(e).disabled=true;
  $('approval').hidden=$('ingressForm').hidden=true;$('ack').checked=false;
  $('search').reset();$('ingressForm').reset();$('app').hidden=true;$('welcome').hidden=false;
  $('app').classList.remove('fold','open');notice('');$('credential').focus({preventScroll:true});
}
const sessionChanges=typeof BroadcastChannel==='function'?new BroadcastChannel('loom-devops-login'):null;
let expiryTimer;
function expireLogin(){
  signout();
  notice('登录已失效，请重新连接管理台。',true);
}
function scheduleExpiry(expires){
  const left=expires-Date.now();
  if(left<=0)return expireLogin();
  // Delays over 2^31 ms overflow in browsers.
  expiryTimer=setTimeout(()=>scheduleExpiry(expires),Math.min(left,86400000));
}
sessionChanges?.addEventListener('message',({data})=>{
  if(!loginRef)return;
  if(data?.logout===loginRef)signout();
  else if(data?.login&&data.login!==loginRef)expireLogin();
});
$('logout').onclick=safe(async()=>{
  const ref=loginRef;
  if(!ref)return;
  $('logout').disabled=true;
  try{
    await call('browser_logout',{});
    signout();
    sessionChanges?.postMessage({logout:ref});
  }catch(e){
    if(e===stale)throw e;
    throw Error('未能确认退出，请检查网络后重新点击退出。');
  }finally{$('logout').disabled=false}
});
async function connect(resume=false){
  const form=$('login');
  if(form.classList.contains('busy'))return;
  const id=++epoch;
  form.classList.add('busy');
  $('credential').disabled=form.querySelector('button').disabled=true;
  try{
    const credential=$('credential').value.trim();
    $('credential').value='';
    if(!resume&&!credential)throw Error('请填写管理凭据');
    const auth=resume?await call('browser_resume',{}):
      await call('browser_login',{remember:$('remember').checked},credential);
    $('loomLogin').hidden=!auth.loom_login;
    if(location.search==='?loom_login=failed'){
      history.replaceState(null,'','/');
      $('loomError').hidden=false;
    }
    if(!auth.authenticated){
      if(githubReturn)notice('管理台登录已过期。登录后请到「设置」重新绑定 GitHub App。',true);
      return;
    }
    loginRef=auth.ref;
    const user=auth.identity;
    $('loginActor').textContent=user?user.name:(auth.actor||'站点已连接');
    $('loginActor').title=user?`${user.name} · ${user.actor.issuer} · ${user.actor.subject} → ${auth.actor}`:auth.actor||'';
    $('loginGrant').hidden=!user;
    $('loginGrant').textContent=user?`${user.actor.subject} → ${auth.actor}`:'';
    if(!resume)sessionChanges?.postMessage({login:loginRef});
    scheduleExpiry(auth.expires_at);
    if(resume&&githubReturn?.input){
      githubReturn=await githubFinish(githubReturn.input);
      if(githubReturn.redirecting)return;
    }
    const index=await discover();
    notice('');$('welcome').hidden=true;$('app').hidden=false;
    install(index);await restoreView();
    if(resume&&githubReturn)await githubResume(githubReturn);
  }catch(e){
    if(id===epoch)signout();
    throw e;
  }finally{
    const redirecting=!!githubReturn?.redirecting;
    githubReturn=null;
    if(!loginRef){
      clearGithubDraft();
      if(history.state?.githubBinding)history.replaceState(null,'');
    }
    form.classList.remove('busy');
    $('credential').disabled=form.querySelector('button').disabled=false;
    form.hidden=redirecting;
    $('restoring').hidden=!redirecting;
    if(!loginRef)$('credential').focus({preventScroll:true});
  }
}
$('login').onsubmit=safe(()=>connect());
window.addEventListener('pageshow',e=>{if(e.persisted)location.reload()});
function install(index){
  choices=index.choices;catalog=index.items;cache.clear();
  networkState=null;
}
const scopedDeployments=()=>catalog.filter(i=>i.kind==='deployment'&&i.environment===env&&i.state!=='removed');
const businessDeployments=()=>catalog.filter(i=>i.kind==='deployment'&&i.state!=='removed'&&!i.infrastructure);
function current(el,active){
  if(active)el.setAttribute('aria-current','page');
  else el.removeAttribute('aria-current');
}
const projectRows=()=>catalog.filter(r=>r.kind==='project');
const pools=()=>choices.onboarding?.environments||[];
const poolFor=name=>pools().find(p=>p.environment===name);
const githubProject=name=>choices.onboarding?.projects?.find(p=>p.project===name);
const basePools=()=>pools().filter(p=>p.base);
const canConfigure=()=>choices.onboarding?.can_manage===true;
const buildKind=kind=>kind==='package'?'仅构建':kind==='static'?'静态站点':kind==='dockerfile'?'Dockerfile':kind==='official'?'官方应用':kind;
const buildProvider=value=>value==='github_actions'?'GitHub Actions':'DevOps 构建';
const branchName=value=>!value||value==='HEAD'?'默认分支':value;
const repoName=url=>url.replace(/^https:\/\/github\.com\//i,'').replace(/\/$/,'').replace(/\.git$/i,'');
const capacityText=p=>'已用 '+p.used+' / '+p.capacity;
const poolStatus=p=>p.offline?'离线':p.paused?'已暂停':p.used>=p.capacity||p.remaining===0?'容量已满':'可部署';
const can=a=>!choices.actions||choices.actions.includes(a);
const usable=()=>scopedDeployments().filter(i=>!i.infrastructure);
const sourceFor=project=>choices.sources?.find(s=>s.project===project&&s.registered);
async function showAssembly(){
  const body=picker('组合部署','正在核对环境、应用来源和已共享的资源…');
  const marker=body.firstChild;
  const response=await siteCall('inspect',{view:'assembly',...(inEnvironment()?{environment:env}:{})});
  if(marker!==body.firstChild||!$('picker').open)return;
  body.replaceChildren();
  if(!response.suites.length)body.append(node('p','guidance','当前环境还没有可用的应用组合。可从模板添加单个应用，或在环境配置中登记组合。'));
  const reasons={source_or_slot_required:'缺少获准的来源或运行位置',select_source_or_slot:'请先选择来源或位置',
    dependency_cycle:'依赖关系有环',deployment_inputs_required:'需补齐配置'};
  for(const suite of response.suites){
    body.append(node('h3','',suite.title+' · '+suite.environment),
      node('p','hint',suite.running+' / '+suite.items.length+' 已运行 · '+suite.ready+' 可发布'));
    for(const item of suite.items){
      const ready=item.state==='ready',running=item.state==='running';
      const hint=ready?item.assembly.map(b=>b.share||b.dependency).join(' · ')||'可直接发布':
        running?'复用现有部署':item.requires?.length?'等待 '+item.requires.join('、'):
        [reasons[item.code]||errorText[item.code]||'请核对运行状态',...(item.missing||[])].join(' · ');
      const el=node(ready?'button':'div','identity resource',
        node('span','grow',node('b','',item.application),node('small','',hint)),
        badge(ready?'预览发布':running?'运行中':item.state==='waiting'?'等待依赖':'待处理',running?'ok':ready?'':'warn'));
      if(ready)el.onclick=()=>{$('picker').close();changeOptions('launch',{application:item.application,environment:suite.environment})};
      body.append(el);
    }
  }
}

function picker(title,hint){
  nav(false);
  $('taskTitle').textContent=title;
  $('taskScope').textContent=inEnvironment()?env:'全部环境';
  const body=$('taskBody');
  body.replaceChildren(node('p','',hint));
  if(!$('picker').open)$('picker').showModal();
  body.scrollTop=0;
  return body;
}
function pickService(intent,project){
  const bind=intent==='network';
  const body=picker(bind?'选择要绑定域名的部署':'选择要更新的部署',bind?'新域名会指向选中的部署，原地址和版本保持不变。':'在原位置发布新版，保留已有域名。');
  const deps=(inEnvironment()?usable():businessDeployments()).filter(d=>!project||d.project===project);
  for(const r of deps){
    const d=cache.get(r.deployment)||r;
    const btn=button(node('span','grow',node('b','',nameOf(r)),
      node('small','',[d.environment,d.project,d.version,r.domains?.join('、')||'未绑定域名'].filter(Boolean).join('  ·  '))),async()=>{
      $('picker').close();
      await openResource(r,bind?'network':'status');
      if(!$('drawer').open||resource!==r||!detail.deployment)return;
      if(bind)beginRoute();
      else publishVersion();
    },'resource');
    btn.prepend(mark(r));btn.append(pill(r),svg('right'));body.append(btn);
  }
  if(!deps.length)body.append(node('p','guidance','没有可选的部署。请先上线应用，或检查环境与权限。'),button('新建部署',()=>{
    $('picker').close();if(choices.onboarding&&!project)githubEditor();else newService(project);
  },'primary'));
}
function help(){
  const body=picker('管理台指南','从应用或环境查看同一份部署。发布前先预览，再按批准的计划执行。');
  const r=businessDeployments()[0];
  const items=[
    ['store','应用商店','挑选应用、工具包和套件，选择环境或节点后预览安装。可在「设置 → 软件源管理」同步其他仓库。','store'],
    ['grid','应用','在「添加应用」登记 GitHub 仓库，或从模板选择「仅登记」「一键拉起」。在「版本与制品」核对 Release，在「发布」管理部署、重启和回滚。','project'],
    ['hammer','构建中心','查看构建记录、日志、配方与可用节点。构建完成后可在制品仓库查看结果。','builds'],
    ['box','制品仓库','追溯版本、制品与使用位置，管理公开下载与 Registry 分发。现有设备不会自动升级。','artifacts'],
    ['download','下载中心','按应用或平台查找已公开的制品，核对 SHA-256 后下载。在「应用 → 构建」发起构建、查看日志和管理公开链接。','downloads'],
    ['server','环境',r?'例如应用 '+r.project+' 在 '+r.environment+' 中的部署名为 '+nameOf(r)+'。打开环境查看资源、运行副本和线路。':'查看主机、依赖分配、运行副本和线路。','environment'],
    ['world','根域名管理','将根记录、泛解析或单个名称关联到公网节点。外部 DNS 还需要在域名服务商处配置解析。','zone'],
    ['flow','网关管理','新建公网入口，或关联已安装 edge-use 的网关。先核对现有监听、路由与归属，再选择本站托管的配置。线路就绪后可在应用的「环境」页添加域名或裸 IP 入口。','edge']
  ];
  for(const [icon,title,desc,key] of items)
    body.append(itemName(title,desc,node('span','mark',svg(icon)),()=>{$('picker').close();return showPage(key)},'resource'));
}
$('guide').onclick=help;
function addApplication(){
  const body=picker('添加应用','选择来源。可以先登记应用，准备好后再发布到环境。');
  function choice(icon,title,subtitle,run){
    const b=itemName(title,subtitle,svg(icon,'directory-art'),()=>{$('picker').close();run()},'resource');
    b.append(svg('right'));body.append(b);
  }
  choice('repository','GitHub 仓库','粘贴仓库地址，自动检查读取权限。',()=>networkEditor('github_register'));
  choice('cluster','从模板选择','在应用商店选择应用，登记来源或预览安装。',()=>showPage('store','app'));
  choice('flow','组合部署','查看环境中的应用组合、依赖关系和可发布顺序。',showAssembly);
  if((choices.sources||[]).some(s=>!s.registered&&!s.official))
    choice('machines','站点已授权来源','从当前站点提供的来源中选择。',registerApp);
  const remote=node('button','identity resource upcoming',svg('tunnel','directory-art'),
    node('span','grow',node('b','','跨设备工作区发布'),node('small','','从已接入的设备选择工作区，打包后发送到目标环境。')),
    node('span','badge','Coming soon'));
  remote.type='button';remote.disabled=true;
  body.append(remote);
  if(choices.onboarding)body.append(button('从 GitHub 登记并发布',()=>{$('picker').close();githubEditor()},'text','branch'));
}
// An official entry describes the product. All launch choices come from the
// authenticated site's latest inventory, never from names typed by the browser.
const services=JSON.parse($('serviceCatalog').textContent);
let templateEnv='';
function serviceState(key){
  const env=templateEnv;
  const sources=(choices.sources||[]).filter(s=>s.official===key);
  const links=(choices.links||[]).filter(l=>l.environment===env&&l.official===key).map(l=>({...l}));
  const installed=businessDeployments().filter(d=>d.environment===env&&sources.some(s=>s.registered&&s.project===d.project));
  const available=sources.filter(s=>s.registered||!projectRows().some(p=>p.project===s.project));
  const allowed=(...names)=>names.every(a=>choices.actions?.includes(a));
  const candidates=available.filter(s=>s.can_launch&&s.current&&s.revisions.includes(s.current)&&
    allowed('get_operation','publish','build','deploy')&&(s.registered||allowed('save_project')));
  const launches=candidates.flatMap(s=>(choices.slots||[]).filter(p=>p.environment===env&&p.project===s.project).map(slot=>({
    service:key,source:s.source,project:s.project,revision:s.current,environment:env,name:slot.name
  })));
  const resume=allowed('get_operation','change_runtime')&&choices.intents?.includes('start');
  const ready=installed.length?resume&&installed.some(d=>d.state==='stopped'):launches.length>0;
  const connected=installed.length>0||links.length>0;
  const launchNote=!installed.length&&launches.length?services[key].launch:null;
  return {key,sources,available,candidates,installed,links,launches,launchNote,resume,ready,connected,
    rank:ready?0:installed.length?1:links.length?2:sources.length?3:4};
}
function setupInfo(state){
  const {key,sources,available,candidates}=state;
  const info=services[key];
  let title='待接入',reason='此环境没有可用的官方来源。请让管理员配置来源并授权。';
  if(sources.length&&!available.length){
    title='应用冲突';reason='同名应用已绑定其他来源。请管理员为官方应用分配独立名称。';
  }else if(available.length&&!candidates.length){
    if(!available.some(s=>s.current)){
      title='缺少版本';reason='请让管理员为官方来源指定一个可用版本。';
    }else{
      title='需授权';reason='请管理员确认应用登记、构建、发布和审批权限。需要单独批准制品的应用请按常规流程上线。';
    }
  }else if(candidates.length){
    title='缺少位置';reason='当前环境没有可用的部署位置。请让管理员分配位置，或切换运行环境。';
  }
  const more=node('div','setup-note',node('p','',reason),node('p','',info.setup),
    node('small','','官方标识 ',node('code','',key),copy(key)));
  more.hidden=true;
  const toggle=button('接入说明',()=>{
    more.hidden=!more.hidden;
    toggle.setAttribute('aria-expanded',String(!more.hidden));
    toggle.textContent=more.hidden?'接入说明':'收起说明';
    if(!more.hidden)more.scrollIntoView({block:'nearest'});
  },'text');
  toggle.setAttribute('aria-expanded','false');
  return [node('div','service-option',badge(title),toggle),more];
}
function serviceControls(root,state){
  const {key,installed,launches,resume,links}=state,info=services[key];
  root.dataset.service=key;
  for(const s of state.available.filter(s=>!s.registered&&s.current&&can('save_project'))){
    root.append(button('仅登记 '+s.project,()=>{
      $('picker').close();changeOptions('register',{application:s.project},{source:s.source});
    },'text'));
  }
  if(installed.length){
    for(const d of installed){
      const view=button('查看部署',()=>{$('picker').close();return openResource(d)},'text');
      const row=node('div','service-option',node('div','grow',pill(d),node('small','',nameOf(d))),view);
      if(d.state==='stopped'&&resume)row.append(button('启动',()=>reviewService(key,d),'primary'));
      root.append(row);
    }
  }else if(launches.length){
    let select;
    const launch=button('一键拉起',()=>reviewService(key,launches[select?.selectedIndex||0]),'primary');
    if(launches.length>1){
      select=node('select','options');
      select.setAttribute('aria-label',info.title+' 部署位置');
      options(select,launches.map((d,i)=>[String(i),[d.name,d.source,d.revision].join(' · ')]),'0');
    }
    const first=launches[0];
    root.append(node('div','service-option',node('div','grow',badge(links.length?'可新建独立实例':'可拉起','ok'),
      select||node('small','',[first.name,first.revision].join(' · '))),launch));
  }else if(!links.length)root.append(...setupInfo(state));
  for(const link of links){
    const status=node('span','link-state',link.status?pill({state:link.status}):badge('查询中'));
    const scope=node('small','','只读');
    scope.title='由站点独立维护，目录只查询进程状态';
    root.append(node('div','service-option',node('div','grow',status,node('small','',link.name)),scope));
    link.indicator=status;
  }
}
async function reviewService(key,choice){
  const env=templateEnv;
  const resume=!!choice.deployment;
  const input=resume?{deployment:choice.deployment,intent:'start'}:choice;
  const action=resume?'change_runtime':'publish_official';
  invalidate();notice('');
  $('editor').dataset.discovery='true';
  $('revise').textContent='返回商店';
  $('revise').hidden=false;
  target={};resource={};detail={};
  $('action').value=action;
  $('changeTitle').textContent=(resume?'启动 ':'拉起 ')+services[key].title;
  $('changeScope').textContent=env+'  /  '+choice.name;
  $('purpose').textContent=resume?'恢复已停止的部署，沿用原来的版本和配置。':'使用站点批准的版本和运行配置，不新增公网域名。';
  $('fields').replaceChildren();$('fields').oninput=null;$('args').value='';
  $('preview').hidden=$('params').hidden=true;
  $('planView').replaceChildren(node('p','hint','正在核对运行环境和发布权限…'));
  $('editor').showModal();
  const id=formVersion;
  try{
    const pre=await (resume?call('preflight',{action,input}):call('preview_official',input));
    if(id!==formVersion||!$('editor').open)return;
    showPlan(pre,action,input);
    if(!plan)return;
    if(!resume){
      const {launchNote,links}=serviceState(key);
      if(launchNote){
        $('purpose').textContent=(pre.registration?'首次拉起将同时登记应用。':'')+launchNote+
          '启动后通过 OIS 验证服务，不新增公网端口或域名。';
      }else if(pre.registration)$('purpose').textContent='首次拉起将同时登记应用并发布，不新增公网域名。';
      if(links.length)$('purpose').textContent+=' 只读关联的服务保持不变。';
    }
    plan.environment=env;
    $('confirm').textContent=resume?'确认启动':'确认拉起';
  }catch(e){
    if(id!==formVersion||e===stale)return;
    $('planView').replaceChildren(node('p','guidance',errorText[e.message]||e.message));
  }
}

async function refresh(){
  const v=revision;
  $('reload').disabled=true;
  try{
    const all=await discover();
    if(v===revision){install(all);await showPage(page,locationView.key,locationView.section,true);if(loginRef)notice('已刷新')}
  }finally{$('reload').disabled=false}
}
$('reload').onclick=safe(refresh);
function empty(text){$('list').replaceChildren(node('div','empty',svg('box'),text))}
function warn(r){return r.health&&r.health!=='healthy'||r.running_remote_replicas<r.remote_replicas||
  ['pending','unknown'].includes(r.ingress_status)||r.state==='failed'}
function pill(r){
  if(r.state==='running'&&r.health==='unhealthy')return badge('健康异常','bad');
  if(r.running_remote_replicas<r.remote_replicas)return badge('远程副本异常','warn');
  const label=states[r.state]||r.state||'未观测';
  return badge(label,r.state==='running'?'ok':r.state==='failed'?'bad':'');
}
function ingressLabel(r){
  return ({verified:'公网验证通过',local_only:'仅本地',pending:'等待公网验证',unknown:'待核实',disabled:'已停用'})[r.ingress_status]||'暂无公网验证';
}
function routesFor(d){return (d.ingress||[]).filter(r=>!r.deny)}
function receipt(d,r){return d.routes?.find(p=>p.ingress_id===r.ingress_id)}
function urlFor(d,r,p=receipt(d,r)){
  if(p?.public_check!=='passed'||r.deny||!p.url)return '';
  try{
    const url=new URL(p.url);
    if(url.protocol!=='https:'||url.username||url.password||url.port||!p.domain||p.domain!==r.domain)return '';
    if(url.hostname!==r.domain&&!(r.domain.startsWith('*.')&&url.hostname.endsWith(r.domain.slice(1))))return '';
    const checks=(d.public_checks||[]).filter(c=>c.domain===r.domain&&c.business==='passed');
    const paths=checks.flatMap(c=>c.requests||[]).filter(i=>i.ingress_id===r.ingress_id&&i.status===200&&
      i.path?.startsWith(r.path)&&!i.path.includes('//')&&!i.path.includes('..'));
    const dir=paths.find(i=>i.path.endsWith('/'))||paths.find(i=>i.path.startsWith('/.well-known/'));
    if(dir)url.pathname=dir.path;
    return url.href;
  }catch{return ''}
}
function link(url,label){
  const a=node('a','external',label,svg('external'));a.href=url;a.target='_blank';a.rel='noopener noreferrer';return a;
}
function serviceRow(r){
  const d=cache.get(r.deployment)||r;
  const open=itemName(nameOf(r),r.project,mark(r),()=>openResource(r,'network'),'service-name');
  const entries=routesFor(d);
  const managed=networkState?.routes.filter(i=>i.deployment===r.deployment)||[];
  const edges=uniqueValues([...entries,...managed].flatMap(i=>i.edges),e=>e);
  const tunnels=uniqueValues([...managed.flatMap(routeLines).map(l=>transportName(l.transport)),
    ...(d.routes||[]).flatMap(siteTunnels)],t=>t);
  const links=entries.map(i=>{
    const href=urlFor(d,i);
    return href?link(href,i.domain+i.path):node('span','',i.domain+i.path);
  });
  for(const route of managed)links.push(node('span','',routeAddress(route)));
  const block=node('div','address',...(links.length?links:[r.domains?.join('、')||'配置入口']));
  const label=d.ingress_status==='verified'?'已验证':entries.length?ingressLabel(d):'未开放';
  const current=managed.find(i=>i.status!=='ready')||managed[0];
  const row=node('div','service network-row',open,block,node('span','edge',edges.join('、')||r.edges?.join('、')||'—'),
    node('span','tunnels',tunnels.join('、')||r.tunnels?.join('、')||'—'),
    current?statusBadge(current.status):badge(label,d.ingress_status==='verified'?'ok':''),
    button('管理',()=>openResource(r,'network'),'text'));
  row.onclick=safe(e=>{if(!e.target.closest('a,button'))return openResource(r,'network')});
  return row;
}
function catalogRow(r){
  const github=r.kind==='project'&&githubProject(r.project);
  const pool=r.kind==='environment'&&poolFor(r.environment);
  let labels,action;
  if(r.kind==='project'){
    const src=sourceFor(r.project);
    const deps=deploymentsOf(r.project);
    labels=[github?repoName(github.repository):src?.source,github&&buildKind(github.kind),src?.current&&'推荐 '+src.current,
      !r.build_only&&deps.length+' 个部署',deps.length&&new Set(deps.map(x=>x.environment)).size+' 个环境'];
    action=github?'查看应用':'查看版本';
  }else if(r.kind==='environment'){
    const services=catalog.filter(d=>d.kind==='deployment'&&d.environment===r.environment&&d.state!=='removed'&&!d.infrastructure)
      .length;
    labels=[r.environment===env&&'当前环境',pool?.purpose,
      pool&&(pool.base?'基础环境':'来自 '+pool.host),services+' 个部署',choices.slots&&choices.slots.filter(s=>s.environment===r.environment).length+' 个空位'];
    action='查看环境详情';
  }else labels=[r.project,r.environment,r.version,r.domains?.join(' · ')];
  const entry=button(node('span','grow',node('b','',nameOf(r)),node('small','',labels.filter(Boolean).join(' · '))),()=>{
    if($('picker').open)$('picker').close();
    return openResource(r);
  },'resource');
  entry.prepend(mark(r));
  if(github&&github.commit)entry.append(node('code','version',github.commit.slice(0,8)));
  if(pool){
    const meter=node('meter');
    meter.max=pool.capacity;meter.value=pool.used;meter.setAttribute('aria-label','GitHub 部署容量');
    const capacity=node('span','capacity',capacityText(pool),meter);
    if(pool.base&&pool.remaining!=null)capacity.append(node('small','','主机可用 '+pool.remaining+' / '+pool.capacity));
    entry.append(capacity,badge(poolStatus(pool),poolStatus(pool)==='可部署'?'ok':'warn'));
  }else entry.append(node('small','',page==='search'?kinds[r.kind]:action));
  entry.append(svg('right'));
  return entry;
}
function deploymentRef(id,fallback){
  const row=catalog.find(d=>d.kind==='deployment'&&d.deployment===id);
  return row?button(row.project+' / '+nameOf(row),()=>openResource(row),'ref'):fallback||id;
}
const bindingModes={shared:'共享资源',external:'外部资源',host:'宿主机',dedicated:'独占环境'};
const bindingActions={allocate:'分配',reuse:'复用',bind:'绑定',release:'释放',retain:'保留'};
function bindingLabel(b){
  const dep=catalog.find(d=>d.kind==='deployment'&&d.deployment===(b.provider||b.ref));
  const owner=dep?dep.project+' / '+nameOf(dep):b.provider_name;
  return [owner,b.name||(!owner&&b.ref),bindingModes[b.mode]||b.mode].filter(Boolean).join(' · ');
}
function providerCard(item){
  const {name,ref,provider,provider_name,capabilities,capacity,used,health,consumers=[],allocations=[]}=item;
  const status=({healthy:'健康',unhealthy:'异常',unknown:'待核实'})[health]||states[health]||health||'待核实';
  const card=node('article','provider',node('div','bar',node('h3','',name||ref),
    badge(status,['healthy','running'].includes(health)?'ok':['unhealthy','failed'].includes(health)?'bad':'')));
  const details=[item.kind==='provider'?'资源提供方':'已有资源',...(capabilities||[])];
  if(capacity!=null)details.push('已用 '+(used??'—')+' / '+capacity);
  card.append(node('p','',details.join(' · ')));
  if(provider)card.append(node('div','owner','由 ',deploymentRef(provider,provider_name),' 提供'));
  const rows=node('div','allocations');
  for(const a of allocations){
    const state=({active:'使用中',retained:'已保留',released:'已释放',preparing:'准备中',releasing:'释放中',unknown:'待核实'})[a.state]||a.state;
    rows.append(node('div','allocation',node('div','grow',deploymentRef(a.consumer),
      node('small','',[a.dependency,a.allocation].filter(Boolean).join(' · '))),node('small','',state)));
  }
  for(const id of consumers){
    if(!allocations.some(a=>a.consumer===id))rows.append(node('div','allocation',deploymentRef(id)));
  }
  if(rows.childElementCount)card.append(node('small','usage','使用与保留记录'),rows);
  else card.append(node('small','usage','暂无可见的使用记录'));
  return card;
}
function environmentInfo(d,root){
  const items=d.resources||[];
  root.append(node('h3','','资源与分配 · '+items.length));
  if(items.length)root.append(node('div','providers',...items.map(providerCard)));
  else root.append(node('p','guidance','当前环境没有可见的资源。'));
  const pool=poolFor(d.environment);
  const spots=choices.slots?.filter(s=>s.environment===d.environment);
  if(pool){
    const bar=node('div','bar',node('h3','','GitHub 部署'));
    bar.append(button('从 GitHub 登记并发布',()=>githubEditor(),'text','branch'));
    root.append(bar,pairs({'用途':pool.purpose,'基础环境':pool.base?pool.environment:pool.host,
      '部署状态':poolStatus(pool),'部署容量':capacityText(pool),'主机共享余量':pool.remaining,'可用域名':pool.domains,'构建方式':pool.dockerfile?'静态站点、授权 Dockerfile':'静态站点'}));
    if(pool.paused)need('GitHub 部署与更新已暂停。已部署的应用会继续运行。',root);
  }
  const capabilities=Array.isArray(d.capabilities)?d.capabilities:Object.keys(d.capabilities||{});
  if(!pool||spots?.length||capabilities.length)root.append(node('h3','','运行条件'),pairs({'环境状态':d.offline?'离线':'已配置','可用能力':capabilities.join('、'),
    '可用位置':spots?.map(s=>s.name+'（'+s.project+'）').join('、')||(pool?'':'暂无可选位置')}));
  const capacity=Object.entries(d.available||{});
  if(capacity.length)root.append(valueBox('资源配额',pairs(Object.fromEntries(capacity))));
  if(!pool&&!spots?.length)root.append(node('p','lead','如需增加部署，请管理员为应用分配运行位置。'));
}
function renderList(){
  const v=revision,rows=resources;
  $('count').textContent=rows.length;
  $('list').replaceChildren();
  if(page==='search'){
    if(!rows.length)empty('没有匹配的资源。');
    else $('list').append(...rows.map(catalogRow));
    return;
  }
  renderGraph();
  if(!rows.length){empty('此环境尚未关联应用。');return}
  $('list').append(node('div','service network-row columns',
    ...['部署 / 应用','地址与路径','公网节点','回源线路','公网入口',''].map(t=>node('span','',t))));
  const queue=[];
    for(const r of rows){
      const line=serviceRow(r);
      $('list').append(line);
      if(!cache.has(r.deployment))queue.push({r,line});
    }
    // Hydrate visible rows in pairs without scheduling health checks.
    async function hydrate(){
      while(v===revision&&queue.length){
        const {r,line}=queue.shift();
        try{
          const data=await call('status',{target:targetOf(r)});
          if(v!==revision)return;
          cache.set(r.deployment,data);
          const active=line.contains(document.activeElement),updated=serviceRow(r);
          line.replaceWith(updated);
          if(active)updated.querySelector('button').focus({preventScroll:true});
          renderGraph();
        }catch(e){if(e!==stale&&v===revision)line.title='详情暂不可用，请刷新重试'}
      }
    }
    Promise.all([hydrate(),hydrate()]).then(()=>{
      if(v===revision&&routeChoices.length&&!currentRoute)renderGraph(true);
      if(v===revision&&!routeChoices.length&&!$('topology').hidden){
        $('graph').replaceChildren(node('div','empty','入口配置暂不可用，请刷新重试'));
      }
    });
}

// The map is a projection of the selected ingress receipt, never traffic telemetry.
// Position wires from the actual endpoints so zoom, device width and replica count
// cannot detach them. A moving dash indicates direction only, not measured traffic.
function wires(flow){
  flow.querySelector('.wires')?.remove();
  if(!flow.clientWidth)return;
  const ns='http://www.w3.org/2000/svg',layer=document.createElementNS(ns,'svg');
  layer.setAttribute('class','wires');layer.setAttribute('aria-hidden','true');
  const root=flow.getBoundingClientRect();
  function draw(line){
    const p=document.createElementNS(ns,'path');p.setAttribute('d',line);
    layer.append(p,p.cloneNode());
  }
  const mid=(b,axis)=>axis==='x'?(b.left+b.right)/2-root.left:(b.top+b.bottom)/2-root.top;
  const nodes=Array.from(flow.querySelectorAll('.station'),n=>{
    // Measure the stationary box so the entrance animation cannot shift the anchors.
    const slot=n.getBoundingClientRect(),width=n.querySelector('.object').getBoundingClientRect().width;
    const x=(slot.left+slot.right)/2,half=width*.38;
    return {left:x-half,right:x+half,top:slot.top,bottom:slot.top+width};
  });
  for(let i=1;i<nodes.length;i++){
    const a=nodes[i-1],b=nodes[i],y=mid(a,'y');
    if(Math.abs(mid(b,'y')-y)>10){
      const label=flow.querySelectorAll('.station small')[i-1].getBoundingClientRect();
      draw('M'+mid(b,'x')+' '+(label.bottom-root.top+2)+' V'+(b.top-root.top+4));
    }else{
      draw('M'+(a.right-root.left-3)+' '+y+' H'+(b.left-root.left+3));
    }
  }
  const end=nodes.at(-1),y=mid(end,'y');
  for(const member of flow.querySelectorAll('.member')){
    const r=member.getBoundingClientRect(),reverse=r.right<end.left;
    const start=(reverse?end.left+4:end.right-4)-root.left;
    const dest=(reverse?r.right:r.left)-root.left;
    const x=(start+dest)/2,dy=mid(r,'y');
    draw('M'+start+' '+y+' H'+(start*.7+x*.3)+' C'+x+' '+y+' '+x+' '+dy+' '+(x*.3+dest*.7)+' '+dy+' H'+dest);
  }
  flow.prepend(layer);
}
const wireObserver=new ResizeObserver(entries=>entries.forEach(e=>wires(e.target)));
function attachFlow(parent,flow){
  const old=parent.querySelector('.flow');
  if(old)wireObserver.unobserve(old);
  parent.replaceChildren(flow);wireObserver.observe(flow);
}
function renderGraph(finished=false){
  const all=scopedDeployments();
  routeChoices=all.flatMap(r=>{
    const d=cache.get(r.deployment);
    return d?routesFor(d).map(route=>({row:r,d,route,key:r.deployment+'@'+route.ingress_id})):[];
  });
  const pending=all.some(r=>r.domains?.length&&!cache.has(r.deployment));
  if(!finished&&!currentRoute&&routeChoices.length){
    const first=all.find(r=>r.domains?.length);
    if(first&&!cache.has(first.deployment)&&pending&&$('graph').childElementCount)return;
  }
  $('topology').hidden=!routeChoices.length&&!pending;
  $('enlarge').disabled=!routeChoices.length;
  if(!routeChoices.length){
    $('flowHealth').replaceChildren();$('flowSelect').replaceChildren();
    const previous=$('graph').querySelector('.flow');
    if(previous)wireObserver.unobserve(previous);
    $('graph').replaceChildren(node('div','empty','正在读取入口配置…'));return;
  }
  options($('flowSelect'),routeChoices.map(({key,row,d,route})=>[key,nameOf(row)+(routesFor(d).length>1?' · '+route.domain+route.path:'')]),currentRoute);
  const present=routeChoices.find(c=>c.key===currentRoute);
  if(!present||$('graph').firstChild?.receipt!==present.d)paintGraph();
}
function paintGraph(){
  currentRoute=$('flowSelect').value;
  const choice=routeChoices.find(i=>i.key===currentRoute);
  if(!choice)return;
  const {d,row,route:r}=choice,p=receipt(d,r),verified=p?.public_check==='passed';
  const graph=$('graph'),url=urlFor(d,r);
  const host=url?link(url,r.domain):r.domain;
  $('flowHealth').replaceChildren(badge(verified?'此域名已验证':ingressLabel(d),verified?'ok':'warn'));
  const nodes=[['globe','访问域名',host],['machines','公网节点',r.edges.join(' / ')]];
  if(p?.tunnels?.length)nodes.push(['tunnel','穿透线路',siteTunnels(p).join(' / ')]);
  nodes.push(['cluster','目标部署',nameOf(row)]);
  const flow=node('div','flow'+(verified?' online':''));
  for(const [shape,label,value] of nodes){
    const cell=node('div','station',svg(shape),node('strong','',value),node('small','',label));
    if(shape==='cluster'){
      const detailBtn=button(nameOf(row),()=>openResource(row,'network'),'text');
      cell.querySelector('strong').replaceChildren(detailBtn);
    }
    flow.append(cell);
  }
  const outputs=node('div','outputs');
  for(const m of p?.members||[]){
    outputs.append(node('span','member',svg('cube'),m));
  }
  if(!outputs.childElementCount)outputs.append(node('span','member','暂无路由成员'));
  outputs.append(node('small','', '转发目标'));
  flow.receipt=d;flow.append(outputs);attachFlow(graph,flow);
  if($('expanded').open)drawExpanded();
}
function drawExpanded(){
  const dialog=$('expanded'),x=button('',()=>dialog.close(),'icon','x');
  x.setAttribute('aria-label','关闭链路');
  attachFlow(dialog,$('graph').firstChild.cloneNode(true));
  dialog.prepend(node('header','',node('h2','grow','访问路径'),x));
  dialog.querySelector('button.text').onclick=()=>{dialog.close();safe(()=>openResource(routeChoices.find(c=>c.key===currentRoute).row,'network'))()};
}
$('flowSelect').onchange=paintGraph;
$('enlarge').onclick=()=>{drawExpanded();$('expanded').showModal()};
function historyRow(op){
  const title=actions[op.action]||({healthcheck:'检查健康'})[op.action]||op.action;
  const dep=catalog.find(i=>i.deployment&&i.deployment===op.deployment);
  const label=dep?[dep.environment,dep.project,nameOf(dep)].join(' / '):op.application||op.project||op.environment;
  const b=button(node('span','grow',node('b','',title),node('small','',label||op.operation_id)),()=>operation({operation_id:op.operation_id},op),'resource historyRow');
  b.prepend(node('span','mark',svg('clock')));
  b.append(badge(results[op.status]||op.status,op.status==='succeeded'?'ok':op.status==='failed'?'bad':'warn'),node('small','',formatTime(op.created)),svg('right'));
  return b;
}
async function activity(id,more=false){
  const r=await call('history',{target:page==='project'?{project:locationView.key}:{environment:env},limit:20,...(more?{cursor:listCursor}:{})});
  if(id!==revision)return;
  $('list').append(...r.items.map(historyRow));
  if(!$('list').childElementCount)empty('暂无操作');
  listCursor=r.cursor;
  $('next').hidden=$('next').disabled=!r.cursor;
  $('count').textContent=$('list').querySelectorAll('.historyRow').length;
}
$('next').onclick=safe(()=>activity(revision,true));

// One resource owns a drawer. A generation invalidates late responses after a tab or target change.
function drawer(row){
  panel++;resource=row;target=targetOf(row);detail={};edit=null;job=null;
  const infrastructure=!!row.infrastructure;
  $('summary').textContent=nameOf(row);
  $('kind').textContent=target.deployment?[row.environment,row.project,'运行详情'].filter(Boolean).join(' / '):kinds[row.kind];
  $('resourceIcon').replaceChildren(mark(row));
  $('health').hidden=$('health').disabled=infrastructure||!target.deployment||!can('healthcheck');
  $('updates').hidden=$('updates').disabled=infrastructure||!target.deployment||!can('check_updates');
  $('updates').textContent='检查更新';
  $('history').hidden=!can('history');
  $('change').querySelector('span').textContent=githubProject(row.project)?(target.deployment?'从 GitHub 更新':'从 GitHub 部署'):
    target.deployment?'更新部署':target.project?'新建部署':'查看已部署应用';
  $('status').disabled=$('history').disabled=false;
  $('networkTab').hidden=$('networkTab').disabled=!!target.project;
  $('nodesTab').hidden=$('nodesTab').disabled=!target.deployment||!can('status');
  $('drawer').querySelector('.raw').open=false;
  $('change').disabled=true;$('change').hidden=infrastructure;
  $('network').hidden=true;$('progress').hidden=true;
  for(const key of ['details','record','result','routes'])$(key).replaceChildren();
  if(!$('drawer').open)$('drawer').showModal();
}
function switchTab(tab){
  for(const id of ['status','history','networkTab','nodesTab'])current($(id),id===tab);
  $('details').replaceChildren();$('record').replaceChildren();
  $('progress').hidden=$('progress').disabled=true;
  $('network').hidden=tab!=='networkTab';
  $('drawer').querySelector('footer').hidden=tab!=='status'&&tab!=='healthcheck'&&tab!=='check_updates';
  $('change').hidden=tab!=='status'||!!resource.infrastructure;
  $('drawer').querySelector('.scroll').scrollTop=0;
  $('drawer').querySelector('.raw').open=false;
}
async function openResource(row,tab='status'){
  if(row.kind==='project'||row.kind==='environment')return showPage(row.kind,row[row.kind]);
  drawer(row);
  await select(tab==='network'?'networkTab':'status');
}
function valueBox(title,content){
  return node('section','info',node('h3','',title),content);
}
function result(data){$('result').textContent=JSON.stringify(data,null,2)}
function extraActions(root,rows){
  const select=node('select','options');
  select.setAttribute('aria-label','更多操作');
  options(select,[['','更多操作…'],...rows.map(a=>[a,actions[a]])],'');
  select.onchange=()=>{
    const a=select.value;select.value='';
    if(a==='publish')return changeOptions('update',target);
    if(a)editor(a);
  };
  root.append(select);
}
function summary(d){
  const root=$('details');
  const github=githubProject(d.project);
  if(target.deployment){
    if(resource.infrastructure){
      root.append(node('p','lead','此入口由站点共享网关管理。下方列出各条路由及其实际转发目标。'));
      const links=node('div','links');
      for(const r of routesFor(d)){
        const url=urlFor(d,r);
        links.append(node('div','line',url?link(url,r.domain+r.path):node('span','',r.domain+r.path),
          badge(r.service||r.endpoint||'未指定目标','')));
      }
      if(links.childElementCount)root.append(valueBox('路由与转发目标',links));
      const refs=node('details','extra',node('summary','','技术标识'));
      refs.append(node('div','idLine',node('small','','入口归属 ID'),node('code','grow',d.deployment),copy(d.deployment)));
      root.append(refs);
      return;
    }
    const buttons=node('div','line service-tools');
    if(d.state!=='removed'){
      const blocked=deploymentLocked(d);
      const unsafe=deploymentLocked(d,false);
      if(!unsafe&&!d.self_managed&&(!choices.intents||choices.intents.length))buttons.append(button('启停与副本',()=>changeOptions('runtime',target)));
      if(d.remote_replicas&&!reviewRequired(d.consistency,false)&&(!choices.intents||choices.intents.includes('restart')))
        buttons.append(button('重启原部署',()=>runtimeAction('restart',d)));
      if(!blocked)buttons.append(button('复用已有版本',()=>changeOptions('reuse',target)));
      if(!unsafe)buttons.append(button('回滚版本',()=>changeOptions('rollback',target)));
      buttons.append(button('管理域名',()=>select('networkTab')));
      const more=unsafe?['backup','set_policy']:['backup','restore','prune','set_policy','undeploy'];
      if(github&&sourceFor(d.project)&&!blocked)more.unshift('publish');
      extraActions(buttons,more);
    }
    const dates=formatTime(d.observed_at)+(d.stale?' · 非实时记录':'');
    root.append(node('div','line',pill(d),badge(routesFor(d).length?ingressLabel(d):'未绑定域名',d.ingress_status==='verified'?'ok':'')),
      node('p','lead','应用 '+d.project+' 部署在 '+d.environment+'，登记版本为 '+(d.version||'未知')+'。'+
        (d.services?.length?'更新和回滚以整个部署为单位。':'')),buttons);
    if(d.remote_replicas)root.append(node('p','guidance','更新或回滚前，请在「主机」中将此部署的远程副本缩至零。重启只作用于原部署。'));
    if(d.consistency){
      const review=reviewPanel(d.consistency);
      if(d.consistency.source_binding&&d.consistency.source_binding.state!=='bound'&&projectRows().some(r=>r.project===d.project)){
        review.append(button('查看更新来源',()=>{
          $('drawer').close();
          return showPage('project',d.project,'info');
        },'text','branch'));
      }
      root.append(review);
    }
    root.append(valueBox('登记 Release 出处',originView(d.origin)));
    if(d.services?.length&&!d.unit_versions)root.append(valueBox('组件',node('div','',d.services.join('、'))));
    if(d.unit_versions){
      const entries=Object.entries(d.unit_versions);
      const rows={},repos={};
      for(const [name,item] of entries){
        const digest=(item.digest||'').replace(/^sha256:/,'');
        const parts=[item.commit?item.commit.slice(0,8):item.provenance_status==='partial'?'无源码提交':'未溯源'];
        if(item.version&&item.version!==item.digest)parts.push(item.version);
        if(item.kind==='bundle')parts.push('Bundle'+(item.members?.length?' · '+item.members.join('、'):''));
        if(item.host&&item.channel)parts.push(item.host+'/'+item.channel);
        if(digest)parts.push(digest.slice(0,8));
        rows[name]=parts.join(' · ');
        const repo=repositoryLink(item.repository,item.commit);
        if(repo)repos[name]=repo;
      }
      root.append(valueBox('组件版本与来源',pairs(rows)));
      if(Object.keys(repos).length)root.append(valueBox('GitHub 仓库',pairs(repos)));
    }
    if(d.maintenance_error)root.append(node('p','danger','自动维护遇到问题，请检查操作记录。'));
    if(routesFor(d).length){
      const links=node('div','links');
      for(const r of routesFor(d)){
        const url=urlFor(d,r);
        links.append(url?link(url,new URL(url).host+new URL(url).pathname):node('span','',r.domain+r.path+' · 尚未通过公网验证'));
      }
      root.append(valueBox('访问地址',links));
    }
    const members=[...new Set(Object.values(d.ingress_members||{}).flat())];
    const bindings=Object.entries(d.bindings||{});
    if(bindings.length){
      const rows=node('div','allocations');
      for(const [key,b] of bindings){
        const provider=b.provider||b.ref;
        const value=provider?deploymentRef(provider,b.ref||provider):'';
        rows.append(node('div','allocation',node('div','grow',node('b','',key),
          node('small','',[bindingModes[b.mode]||b.mode,b.allocation].filter(Boolean).join(' · '))),value));
      }
      root.append(valueBox('已绑定资源',rows));
    }
    if(d.consumers?.length)root.append(valueBox('使用此部署的应用',node('div','allocations',
      ...d.consumers.map(id=>node('div','allocation',deploymentRef(id))))));
    if(d.unit_replicas)root.append(valueBox('各单元登记副本数',pairs(d.unit_replicas)));
    root.append(valueBox('运行情况',pairs({'单元数':unitCount(d),[unitCount(d)>1?'每单元运行副本':'运行副本']:d.running_replicas??'未报告',
      [d.remote_replicas?'总副本数':'副本设置']:d.replicas,'原部署副本':d.base_replicas,
      '远程副本':d.remote_replicas?d.running_remote_replicas+' / '+d.remote_replicas+' 就绪':null,'转发目标':members.join('、'),
      '上次检查':({healthy:'健康',unhealthy:'异常',unknown:'未知'})[d.health]||d.health,
      '记录时间':dates,'公网检查':d.ingress_observed_at&&formatTime(d.ingress_observed_at)})));
    const refs=node('details','extra',node('summary','','技术标识'));
    for(const [k,key] of [['部署 ID','deployment'],['发布 ID','release_id']])if(d[key]){
      refs.append(node('div','idLine',node('small','',k),node('code','grow',d[key]),copy(d[key])));
    }
    root.append(refs);
  }else if(target.environment)environmentInfo(d,root);
  if(d.pending?.length)root.append(valueBox('进行中的操作',node('div','',...d.pending.map(id=>button(id,()=>operation({operation_id:id}),'resource')))));
}
let poll;
function accessLinks(box,data,routes){
  box.replaceChildren();
  const links=node('div','links');
  for(const route of routes){
    const url=urlFor(data,route,route);
    if(url)links.append(link(url,url));
  }
  if(links.childElementCount)box.append(valueBox('已验证的访问地址',links));
  box.hidden=!links.childElementCount;
}
function watchAccess(receipt,box,hint){
  // The operation is an immutable receipt. Only refresh this exact release
  // and route revision, and stop when the operator leaves the record.
  const id=panel,deadline=Date.now()+90000;
  const visible=()=>id===panel&&$('drawer').open&&hint.isConnected;
  async function observe(){
    if(!visible())return;
    const live=await call('status',{target:{deployment:receipt.deployment}});
    if(!visible())return;
    if(live.state!=='running'||live.release_id!==receipt.actual||
       live.ingress_revision!==receipt.ingress_revision){
      hint.textContent='运行状态或配置已有变化，请查看最新运行情况。';
      return;
    }
    const routes=(live.routes||[]).filter(r=>receipt.ingress.some(i=>i.ingress_id===r.ingress_id&&i.domain===r.domain));
    accessLinks(box,live,routes);
    if(live.ingress_status==='verified'&&!box.hidden){
      cache.delete(receipt.deployment);dirty=true;
      hint.textContent='公网验证通过，可以直接打开应用。';
    }else if(Date.now()<deadline&&live.ingress_status==='pending'){
      poll=setTimeout(safe(observe),5000);
    }else hint.textContent='公网验证尚未通过，请到域名与访问查看原因。';
  }
  poll=setTimeout(safe(observe),2500);
}
function progress(data){
  clearTimeout(poll);
  result(data);
  job=data.operation_id?{operation_id:data.operation_id}:data.plan_ref?{plan_ref:data.plan_ref}:null;
  const running=['queued','running'].includes(data.status);
  $('progress').hidden=$('progress').disabled=!job;
  const box=$('record');
  const title=data.deployed===false?'已构建，尚未上线':results[data.status]||data.status;
  box.replaceChildren(node('div','line',node('h3','',actions[data.action]||data.action||'操作进度'),
    badge(title,data.status==='failed'?'bad':running||data.deployed===false?'warn':'ok')));
  const message=data.deployed===false?'还需要批准构建产物。获批后在应用或部署中选择「复用已有版本」继续。':
    data.recovery==='restored'?'变更未成功，已恢复之前的版本。':
    data.status==='unknown'?'执行结果尚未核实。先查询原操作，请勿重复提交。':
    running?'正在自动查询进度。关闭面板后，可在操作记录中继续查看。':
    data.ingress_status==='pending'?'变更已受理，公网地址仍在验证。请到域名与访问查看。':'';
  const hint=node('p','guidance',message);
  if(message)box.append(hint);
  if(data.status==='succeeded'&&data.deployed!==false&&data.action!=='undeploy'){
    const access=node('div');
    box.append(access);
    accessLinks(access,data,routesFor(data));
    if(data.ingress_status==='pending'&&data.deployment&&data.actual&&data.ingress?.length){
      hint.textContent='应用已运行，公网地址仍在验证。通过后将在这里显示访问链接。';
      watchAccess(data,access,hint);
    }
  }
  box.append(pairs({'应用':data.application||data.project,'环境':data.environment,'操作人':data.actor,'受理时间':formatTime(data.created),
    '完成时间':data.finished&&formatTime(data.finished),'说明':errorText[data.code]||data.code}));
  for(const step of data.steps||[])box.append(node('div','step',node('span','dot'),[steps[step.step]||step.step,step.owner&&('负责人 '+step.owner),step.epoch&&('任期 '+step.epoch),typeof step.target==='string'?step.target:''].filter(Boolean).join(' · '),node('small','',formatTime(step.at))));
  if(data.operation_id)box.append(node('div','idLine',node('small','','操作号'),node('code','grow',data.operation_id),copy(data.operation_id)));
  if(dirty)cache.delete(target.deployment);
  if(data.status==='succeeded'&&data.deployed!==false&&data.deployment&&data.action!=='undeploy'){
    const view=button(data.action==='set_ingress'?'查看域名验证':'查看运行情况',async()=>{
      const id=panel;
      const index=await discover();
      if(id!==panel)return;
      const dep=index.items.find(r=>r.kind==='deployment'&&r.deployment===data.deployment);
      if(!dep)throw Error('当前没有查看该部署的权限');
      install(index);dirty=true;return openResource(dep,data.action==='set_ingress'?'network':'status');
    },'normal','right');
    box.append(view);
  }
  if(running&&job){
    const id=panel,ref=job;
    poll=setTimeout(safe(async()=>{
      if(id!==panel||!$('drawer').open)return;
      const update=await call('get_operation',ref);
      if(id===panel){dirty=true;progress(update)}
    }),2200);
  }
}
async function operation(ref,op){
  if(!$('drawer').open){
    const row=catalog.find(i=>i.deployment&&i.deployment===op?.deployment)||catalog.find(i=>i.kind==='environment'&&i.environment===env);
    if(row)drawer(row);
    else drawer({kind:'environment',environment:env||op?.environment||'本站'});
  }
  const v=++panel;
  switchTab('history');
  const data=await call('get_operation',ref);
  if(v===panel){if(data.status==='succeeded'&&job)dirty=true;progress(data)}
}
async function select(action='status',more=false){
  if(action==='nodesTab'){
    ++panel;switchTab(action);
    return deploymentNodes(resource,panel);
  }
  const request=action==='networkTab'?'status':action;
  if(['healthcheck','check_updates'].includes(request)&&!target.deployment)return;
  const v=++panel;
  if(!more){
    switchTab(action);$('result').replaceChildren();$('network').hidden=true;
    $('details').append(node('p','hint','正在读取…'));
  }
  const args=['status','history'].includes(request)?{target,...(more?{cursor:historyCursor}:{})}:target;
  let data;
  try{data=await call(request,args)}
  finally{if(v===panel)$('details').replaceChildren()}
  if(v!==panel)return;
  result(data);
  if(request==='status'){
    detail=data;
    $('change').disabled=data.state==='removed'||deploymentLocked(data);
    if(target.deployment){
      cache.set(target.deployment,data);
      $('health').disabled=data.state!=='running'||!can('healthcheck');
    }
    if(action==='networkTab'){
      showNetwork(data);
      if(choices.network)await deploymentNetwork(data,v);
    }
    else summary(data);
  }else if(request==='history'){
    $('record').querySelector('.more')?.remove();
    $('record').append(...data.items.map(historyRow));
    historyCursor=data.cursor;
    if(data.cursor)$('record').append(button('更多操作',()=>select('history',true),'text more'));
    if(!$('record').childElementCount)$('record').textContent='暂无操作';
  }else if(action==='check_updates'){
    $('details').append(updateComparison(data,resource));
    if(data.update_source?.delivery==='github_use')$('details').append(githubAccessGuide());
  }else{dirty=true;progress(data)}
}
for(const [id,a] of Object.entries({status:'status',history:'history',networkTab:'networkTab',nodesTab:'nodesTab',health:'healthcheck',updates:'check_updates',networkRefresh:'networkTab'})){
  $(id).onclick=safe(async()=>{const btn=$(id);btn.disabled=true;try{await select(a)}finally{if(loginRef&&$('drawer').open)btn.disabled=false}});
}
$('progress').onclick=safe(()=>operation(job));
document.querySelectorAll('.close').forEach(b=>b.onclick=()=>b.closest('dialog').close());
for(const dia of document.querySelectorAll('dialog')){
  dia.addEventListener('click',e=>{
    if(e.target!==dia)return;
    const r=dia.getBoundingClientRect();
    if(e.clientX<r.left||e.clientY<r.top||e.clientX>r.right||e.clientY>r.bottom)dia.close();
  });
}
$('expanded').onclose=()=>{const flow=$('expanded').querySelector('.flow');if(flow)wireObserver.unobserve(flow)};
$('drawer').onclose=()=>{
  clearTimeout(poll);panel++;notice('');edit=null;detail={};target={};
  if(loginRef&&dirty){dirty=false;safe(refresh)()}
};
function editRoute(route=null,replace=false){
  edit=route?{route,replace}:null;
  $('ingressForm').reset();
  $('editTitle').textContent=route?(replace?'更换域名 · ':'增加别名 · ')+route.domain:'绑定新域名';
  $('routePath').value=route?.path||'/';$('routeEndpoint').value=route?.endpoint||'';
  $('routeExtra').open=!!route&&route.path!=='/';
  $('addRoute').hidden=!target.deployment||!!route;
  $('ingressForm').hidden=!route;
  if(route)beginRoute();
}
function beginRoute(){
  if(!target.deployment)return;
  $('addRoute').hidden=true;
  $('ingressForm').hidden=false;
  $('drawer').querySelector('.scroll').scrollTop=0;
  $('routeDomain').focus({preventScroll:true});
}
function routeDraft(changes){
  if(!target.deployment)return;
  editRoute();
  editor('set_ingress',{...target,expected_revision:detail.ingress_revision||0,...changes});
}
function withdrawal(route){return {ingress_id:route.ingress_id,fallback:'deny'}}
function evidence(c){
  const labels={passed:'通过',pending:'待验证',not_checked:'未检查',true:'通过',false:'未通过'};
  const check=(title,value)=>value==null?'':title+' '+(labels[value]||value);
  return [c.edge,c.sample!==c.domain&&c.sample,check('DNS',c.dns),check('TLS',c.tls),c.services?.length&&('服务 '+(Array.isArray(c.services)?c.services.join('、'):c.services)),check('业务',c.business),errorText[c.code]||c.code].filter(Boolean).join(' · ');
}
function showNetwork(d){
  $('network').hidden=false;$('routes').replaceChildren();$('managedRoutes').replaceChildren();
  editRoute();
  if(target.deployment){
    $('networkIntro').textContent=[ingressLabel(d),d.ingress_observed_at&&formatTime(d.ingress_observed_at)].filter(Boolean).join(' · ');
    if(!routesFor(d).length&&!choices.network)beginRoute();
    for(const r of d.ingress||[]){
      const url=urlFor(d,r),p=receipt(d,r);
      const row=node('div','route',url?link(url,r.domain+r.path):node('b','',r.domain+r.path));
      if(r.deny){row.append(node('p','','已保留拒绝规则'));$('routes').append(row);continue}
      const groups=r.backends.map(b=>b.group+' '+b.weight+'%').join(' / ');
      const strategy=({failover:'主备',single:'单节点',active_active:'多节点'})[r.strategy]||r.strategy;
      row.append(pairs({'转发应用':r.service,'内部端点':r.endpoint,'访问':r.access==='authenticated'?'需要认证':'公开','节点':strategy+' · '+r.edges.join(' / '),'分流':groups,'回源线路':siteTunnels(p),'转发目标':p?.members}));
      const checks=(d.public_checks||[]).filter(c=>c.domain===r.domain&&(!c.path||c.path===r.path));
      for(const c of checks)row.append(node('p','evidence',evidence(c)));
      row.append(node('div','line',button('添加别名',()=>editRoute(r)),button('更换域名',()=>editRoute(r,true)),button('解绑',()=>routeDraft({remove:[withdrawal(r)]}),'text danger')));
      $('routes').append(row);
    }
  }else{
    $('networkIntro').textContent=d.network?'当前环境获准使用的网络资源':'暂无可见的网络资源';
    for(const [k,t] of Object.entries({zones:'域名区域',edges:'公网节点',tunnels:'穿透线路',endpoints:'服务端点',services:'转发目标'})){
      const values=d.network?.[k]||[];
      if(values.length)$('routes').append(valueBox(t,node('div','line',...values.map(v=>node('span','tag',v)))));
    }
  }
}
$('ingressForm').onsubmit=safe(()=>{
  const item={domain:$('routeDomain').value.trim(),path:$('routePath').value.trim()};
  const endpoint=$('routeEndpoint').value.trim();
  if(endpoint)item.endpoint=endpoint;
  if(edit){
    item.access=edit.route.access;
    if(endpoint===edit.route.endpoint)item.backends=edit.route.backends;
  }
  routeDraft({add:[item],...(edit?.replace?{remove:[withdrawal(edit.route)]}:{})});
});
$('addRoute').onclick=()=>{editRoute();beginRoute()};
$('cancelRoute').onclick=()=>editRoute();


// The draft is local. Only the exact plan returned by preflight can be submitted.
function invalidate(){
  formVersion++;plan=null;$('ack').checked=false;$('approval').hidden=true;
  $('confirm').disabled=$('confirm').hidden=true;$('track').hidden=true;$('planView').replaceChildren();
  $('revise').hidden=true;$('preview').hidden=$('params').hidden=false;
}
// The manager owns selection, permissions and revision checks. Use a single
// opaque option reference for preview. Never infer a position or version ID.
const optionInfo={
  register:['登记应用','选择站点已授权的发布来源。登记后可部署或单独构建版本。'],
  switch_source:['更换来源','今后构建将使用新的来源，已有部署继续运行。'],
  update:['更新部署','使用所选版本，沿用原有部署位置和域名。'],
  launch:['新建部署','从可用位置中选择一项。留空域名时仅在内部运行。'],
  reuse:['复用已有版本','使用已构建的制品，不会重新构建源码。'],
  rollback:['回滚版本','选择此部署用过的版本。已有数据和域名保持不变。'],
  build:['只构建版本','构建产物供以后安装，保持当前部署不变。'],
  scale:['扩缩容','选择目标副本数。按当前版本和配置调整。'],
  restart:['重启','使用当前发布的版本和配置重启。'],
  runtime:['启停与副本','保留当前版本。停止运行期间，已有地址暂时无法访问。']
};
let selectedChange=null;
function optionSummary(c){
  const lines=[c.environment,c.name,c.application,c.source&&[c.previous_source,c.source].filter(Boolean).join(' → ')];
  if(c.release_id)lines.push([c.revision,c.release_id.slice(-8)].filter(Boolean).join(' · '));
  const radio=node('input');radio.type='radio';radio.name='candidate';radio.value=c.ref;
  const row=node('label','choice',radio,node('span','grow',
    node('b','',c.title),node('small','',lines.filter(Boolean).join(' · '))));
  if(['switch_source','register'].includes(c.intent)){
    const source=c.update_source||choices.sources?.find(s=>s.source===c.source&&s.project===c.application)?.update_source;
    if(source)row.querySelector('.grow').append(node('small','',[source.label||sourceTypes[source.kind],
      source.ref,source.artifact,source.revision].filter(Boolean).join(' · ')));
  }
  if(c.used_by?.length){
    const consumers=c.used_by.map(d=>d.environment+' / '+d.name).join('、');
    row.querySelector('.grow').append(node('small','','使用中 · '+consumers));
  }
  if(c.previous)row.append(badge('上一版'));
  if(c.readonly)row.append(badge('仅预览'));
  return row;
}
function changeOptions(intent,scope={},match={}){
  const [title,description]=optionInfo[intent];
  const fields=$('fields'),dialog=$('editor');
  selectedChange=null;
  invalidate();notice('');
  $('action').value='apply';
  $('changeTitle').textContent=match.revision?'发布已检查的版本':title;
  $('purpose').textContent=match.revision?'核对目标环境和已检查的推荐版本。预览不会替换当前部署。':description;
  const focused=scope.deployment&&catalog.find(d=>d.deployment===scope.deployment);
  if(focused&&target.deployment!==focused.deployment){
    resource=focused;target=targetOf(focused);detail=cache.get(focused.deployment)||focused;
  }
  $('changeScope').textContent=[scope.environment||focused?.environment,scope.application||focused?.project,focused?.name].filter(Boolean).join('  /  ')||'本站';
  $('advanced').hidden=$('publishField').hidden=true;
  $('args').value=$('publishDomain').value='';
  fields.replaceChildren(node('p','hint','正在查询可用变更…'));
  fields.oninput=null;fields.hidden=false;$('preview').disabled=true;
  if(!dialog.open)dialog.showModal();
  dialog.querySelector('.scroll').scrollTop=0;
  const session=node('div','change-options');
  fields.append(session);
  const current=()=>session.isConnected&&dialog.open;
  const list=node('div','choice-list'),custom=node('div','modifiers');
  const items=[];
  function choose(c){
    invalidate();
    if(reviewRequired(c.consistency)){
      selectedChange=null;
      $('preview').disabled=true;
      $('publishField').hidden=true;
      custom.replaceChildren(reviewPanel(c.consistency));
      return;
    }
    selectedChange=match.revision?{...c,checkedRevision:match.revision}:c;
    $('preview').disabled=false;
    custom.replaceChildren();
    const fresh=!c.deployment&&['launch','reuse'].includes(c.intent)||choices.network&&c.intent==='update';
    $('publishField').hidden=!!match.revision||!fresh;
    $('publishDomain').value='';
    if(match.revision){
      custom.append(pairs({'已检查版本':match.revision,'来源':match.source}));
    }else if(c.revisions?.length&&['launch','update','build'].includes(c.intent)){
      const revisions=node('select');
      revisions.required=true;revisions.name='revision';
      const source=c.update_source||choices.sources?.find(s=>s.source===c.source&&s.project===c.application)?.update_source;
      const recommended=source?.mode==='auto'?' · 推荐':' · 已登记';
      const versions=c.revisions.map(v=>[v,v+(v===c.revision?recommended:'')]);
      options(revisions,c.revision?versions:optionList(versions,'选择源码版本'),c.revision);
      custom.append(node('label','','源码版本',revisions));
    }
    if(['switch_source','register'].includes(c.intent)||c.registration){
      const manifest=node('input');
      manifest.name='manifest';manifest.autocomplete='off';
      manifest.placeholder=c.manifest||'使用标准清单';
      custom.append(node('details','extra',node('summary','','自定义部署清单'),
        node('label','','来源中的相对路径',manifest)));
    }
    if(c.intent==='scale'){
      const replicas=node('input');
      replicas.type='number';replicas.name='replicas';replicas.min='1';replicas.required=true;replicas.value=c.replicas||detail.replicas||1;
      if(c.max_replicas)replicas.max=c.max_replicas;
      custom.append(node('label','','目标副本数'+(c.max_replicas?' · 最多 '+c.max_replicas:''),replicas));
      if(c.rolling){
        const limits=node('div','rolling-limits'),summary=node('p','guidance');
        const labels={max_unavailable:'最多不可用',max_surge:'最多临时新增',min_ready_seconds:'就绪观察（秒）',drain_timeout:'排空超时（秒）'};
        const values={};
        for(const [key,label] of Object.entries(labels)){
          const el=node('input');
          el.type='number';el.required=true;el.name='roll_'+key;el.value=c.rolling[key];
          el.min=key==='drain_timeout'?1:0;el.max=key.startsWith('max_')?c.max_replicas:300;
          if(c.runtime==='docker'){
            if(key==='max_surge')el.readOnly=true;
            if(key==='drain_timeout')el.max=c.defaults.drain_timeout;
          }
          values[key]=el;
          limits.append(node('label','',label,el));
        }
        const update=()=>{
          const n=Number(replicas.value),down=Number(values.max_unavailable.value),extra=Number(values.max_surge.value);
          values.max_unavailable.max=Math.max(0,n-1);
          const valid=down<n&&extra+down>0;
          values.max_unavailable.setCustomValidity(valid?'':'至少保留一个可用副本，临时增量与最大不可用不能同时为零');
          summary.textContent=valid?'逐个更新 · 至少保留 '+(n-down)+' 个就绪副本 · 最多占用 '+(n+extra)+' 个槽位':'请调整滚动策略，确保至少一个副本可用';
        };
        limits.addEventListener('input',update);replicas.addEventListener('input',update);update();
        custom.append(summary,node('details','extra',node('summary','','滚动更新策略'),limits,
          node('small','',c.runtime==='docker'?'固定端口不支持临时新增。':'应用升级、重启和回滚沿用此策略。')));
      }
    }
    if(c.requires_digest_approval)custom.append(node('p','guidance','构建完成后，需先由站点批准制品才能安装。'));
    custom.oninput=event=>{
      invalidate();$('preview').disabled=false;
      if(['revision','manifest'].includes(event.target.name))
        for(const item of custom.querySelectorAll('.dependency'))item.remove();
    };
  }
  function emptyChoices(hint){
    if(intent==='switch_source'){
      session.append(node('p','guidance','尚无其他已授权的来源。请让站点管理员为这个应用登记并授权更新源，再刷新页面。'));
      return;
    }
    if(match.revision){
      session.append(node('p','guidance danger','推荐版本不再可用，或来源与部署已经变化。请刷新后重新检查更新。'));
      return;
    }
    const reason=intent==='reuse'&&!scope.deployment?
      '没有可复用的版本或空闲位置。要替换已运行的版本，请打开对应部署，再选择「复用已有版本」。':hint;
    session.append(node('p','guidance',reason||'没有符合条件的变更，请核对运行位置和权限。'));
    if(intent==='launch'){
      const existing=(scope.environment?usable():businessDeployments()).filter(d=>!scope.application||d.project===scope.application);
      if(existing.length)session.append(button('更新部署',()=>{
        dialog.close();pickService('publish',scope.application);
      },'normal'));
      if((choices.sources||[]).some(s=>!s.registered&&!projectRows().some(r=>r.project===s.project)))
        session.append(button('登记应用',()=>changeOptions('register'),'text','plus'));
    }
  }
  async function load(cursor){
    const args={...scope,limit:30,...(cursor?{cursor}:{})};
    const response=intent==='runtime'?
      await Promise.all(['start','stop','restart','scale'].filter(i=>!choices.intents||choices.intents.includes(i))
        .map(i=>call('options',{...args,intent:i}))) : [await call('options',{...args,intent})];
    if(!current())return;
    const next=response[0]?.cursor;
    const offers=response.flatMap(r=>r.items).filter(c=>{
      if(match.providerRef)return c.ref===match.providerRef;
      if(match.revision)return c.intent==='update'&&c.deployment===scope.deployment&&
        (!match.source||match.source===c.source)&&(!match.current||c.current_release===match.current)&&
        (c.revisions?.includes(match.revision)||c.revision===match.revision);
      if(match.source&&intent==='switch_source')
        return c.intent===intent&&c.source===match.source&&c.application===scope.application&&!c.same_source;
      if(match.release)return c.release_id===match.release;
      if(match.source)return c.source===match.source;
      return scope.deployment?c.deployment===scope.deployment:!c.deployment;
    });
    if(!cursor){
      fields.firstElementChild.remove();
      session.append(list,custom);
    }
    list.querySelector('.more')?.remove();
    for(const c of offers){
      items.push(c);
      const row=optionSummary(c);
      const radio=row.querySelector('input');
      radio.onchange=()=>choose(c);
      list.append(row);
    }
    if(next){
      const more=button('加载更多',async()=>{
        more.disabled=true;
        try{await load(next)}finally{more.disabled=false}
      },'text more');
      list.append(more);
    }else if(!items.length)emptyChoices(response.find(r=>r.hint)?.hint);
    else if(!cursor&&items.length===1){
      list.querySelector('input').checked=true;
      choose(items[0]);
    }
  }
  load().catch(e=>{
    if(current()&&e!==stale)fields.replaceChildren(node('p','guidance',errorText[e.message]||e.message));
  });
}
// A preview can offer alternatives even when automatic placement succeeded.
// Keep the draft in the form so that changing a choice invalidates confirmation.
function placementFields(pre,draft){
  const root=$('fields').querySelector('.modifiers')||$('fields');
  if(!pre.dependency_choices&&!pre.state_choices)return;
  for(const old of root.querySelectorAll('.dependency'))old.remove();
  const group=node('div','dependency placement-fields');
  function add(row,state){
    const key=state?row.key:row.dependency;
    const label=state?(row.kind==='identity'?'设备身份':'数据卷')+' · '+row.unit+' / '+key:'依赖 · '+key;
    const last=state?draft.state_mounts?.[row.unit]?.[key]:draft.bindings?.[key];
    const picks=[['',state?(row.retained?'沿用当前状态':row.candidates.length?'请选择数据来源':'自动 · 独立新建'):'自动 · 优先复用']];
    for(const c of row.options.includes('reuse')?row.candidates:[]){
      const value={strategy:'reuse',ref:c.ref,...(c.mode?{mode:c.mode}:{})};
      picks.push([JSON.stringify(value),'复用已有 · '+(state?c.name:bindingLabel(c))]);
    }
    if(row.options.includes('new'))picks.push([JSON.stringify({strategy:'new'}),'独立新建']);
    const selector=node('select');
    selector.dataset.dependency=key;
    if(state)selector.dataset.stateUnit=row.unit;
    const selected=picks.find(([v])=>v&&last&&JSON.parse(v).strategy===last.strategy&&JSON.parse(v).ref===last.ref);
    options(selector,picks,selected?.[0]||'');
    selector.required=state&&!row.retained&&!!row.candidates.length;
    selector.disabled=!!row.retained;
    if(last&&!selected)selector.setCustomValidity('原选择已失效，请重新选择');
    selector.onchange=()=>{selector.setCustomValidity('');invalidate();$('preview').disabled=false};
    group.append(node('label','',label,selector));
  }
  for(const row of pre.dependency_choices||[])add(row,false);
  for(const row of pre.state_choices||[])add(row,true);
  if(group.childElementCount)root.append(group);
}
function placementDraft(){
  const bindings=Object.create(null),mounts=Object.create(null);
  for(const b of $('fields').querySelectorAll('select[data-dependency]')){
    if(!b.reportValidity())throw Error('请重新核对依赖和运行状态。');
    if(!b.value)continue;
    const values=b.dataset.stateUnit?(mounts[b.dataset.stateUnit]??=Object.create(null)):bindings;
    values[b.dataset.dependency]=JSON.parse(b.value);
  }
  return {...(Object.keys(bindings).length?{bindings}:{}),...(Object.keys(mounts).length?{state_mounts:mounts}:{})};
}
function placementSummary(pre,body){
  if(!pre.dependency_choices?.length&&!pre.state_choices?.length)return;
  const section=node('div','allocations');
  function line(row,state){
    const title=state?(row.kind==='identity'?'设备身份':'数据卷')+' · '+row.unit+' / '+row.key:row.dependency;
    const value=row.candidates.find(c=>c.ref===row.ref);
    const label=value?(state?value.name:bindingLabel(value)):row.ref;
    const text=row.retained?'沿用当前':row.strategy==='new'?'独立新建':row.strategy==='reuse'?'复用已有':'自动';
    section.append(node('div','allocation',node('b','grow',title),node('span','',[text,label].filter(Boolean).join(' · '))));
  }
  for(const row of pre.dependency_choices||[])line(row,false);
  for(const row of pre.state_choices||[])line(row,true);
  body.append(valueBox('依赖、数据与设备身份',section));
  if(pre.state==='ready'||pre.plan_ref)body.append(button('调整装配方式',()=>{
    invalidate();$('fields').querySelector('.placement-fields select')?.focus();
  },'text'));
}
function requestBinding(pre){
  const custom=$('fields').querySelector('.modifiers');
  const selector=node('select');
  selector.dataset.dependency=pre.dependency;
  selector.required=true;
  const choices=pre.candidates.map(b=>[JSON.stringify({mode:b.mode,ref:b.ref}),
    [bindingLabel(b),...(b.capabilities||[])].join(' · ')]);
  options(selector,optionList(choices,'选择资源'),'');
  const field=node('label','dependency','为 '+pre.dependency+' 选择资源',selector);
  const previous=[...custom.querySelectorAll('select[data-dependency]')].find(s=>s.dataset.dependency===pre.dependency);
  if(previous)previous.closest('.dependency').replaceWith(field);else custom.append(field);
  selector.focus();
}
async function previewOption(id){
  const c=selectedChange;
  if(!c?.ref)throw Error('请选择变更');
  const f=namedFields(),params={ref:c.ref};
  for(const field of $('fields').querySelectorAll('[required]'))if(!field.reportValidity())return;
  if(c.checkedRevision)params.revision=c.checkedRevision;
  else if(f.revision&&f.revision.value!==c.revision)params.revision=f.revision.value;
  if(f.replicas)params.replicas=Number(f.replicas.value);
  if(f.roll_max_surge)params.rolling=Object.fromEntries(Object.entries(f).filter(([key])=>key.startsWith('roll_')).map(([key,el])=>[key.slice(5),Number(el.value)]));
  if(f.manifest?.value.trim())params.manifest=f.manifest.value.trim();
  if(!$('publishField').hidden&&$('publishDomain').value.trim())params.domain=$('publishDomain').value.trim();
  Object.assign(params,placementDraft());
  $('preview').disabled=true;
  try{
    const pre=await call('preview',params);
    if(id!==formVersion)return;
    if(c.checkedRevision&&pre.state==='ready'&&(pre.revision!==c.checkedRevision||
        pre.deployment!==c.deployment||pre.current_release!==c.current_release||pre.source!==c.source))
      throw Error('预览版本与已检查的版本不一致。请刷新后重新检查更新。');
    placementFields(pre,params);
    if(!pre.dependency_choices&&pre.code==='binding_required'&&pre.dependency&&pre.candidates?.length){
      requestBinding(pre);return;
    }
    const input={...c,...params,project:c.application};
    if(!['restart','start','stop','scale'].includes(c.intent))delete input.intent;
    showPlan(pre,'apply',input);
    if(plan){
      plan.environment=c.environment;
      if(c.intent==='register')plan.registered=c.application;
    }
    if(c.checkedRevision&&pre.code==='stale_option')$('planView').append(node('p','danger','候选版本已变化。请关闭窗口并重新检查更新。'));
    else if(pre.code==='stale_option')$('planView').append(button('重新选择',()=>changeOptions(
      ['restart','start','stop','scale'].includes(c.intent)?'runtime':c.intent,
      c.deployment?{deployment:c.deployment}:{application:c.application,...(c.environment?{environment:c.environment}:{})}
    )));
  }finally{if(id===formVersion)$('preview').disabled=false}
}
function defaults(a){
  const dep=target.deployment?target:{deployment:''};
  return ({
    backup:{...dep,data:''},restore:{...dep,data:'',destination:'new',backup_id:''},
    set_policy:{...dep,expected_revision:detail.policy_revision||0,changes:{on_failure:'pause'}},
    remove_project:{project:target.project,expected_revision:detail.revision}
  })[a]||dep;
}
const descriptions={
  remove_project:'移除应用登记前，请先下线该应用的所有部署。',
  set_ingress:'只调整域名指向。解绑后将拒绝通过该地址访问，应用继续运行。',
  undeploy:'停止这份部署并撤下它的入口。若只想暂停，请改用「启停与副本」。',
  prune:'清理不再使用的构建产物。清理后无法再选择这些版本回滚。',
  set_policy:'设置维护失败时的处理方式。其他维护参数可在高级选项中设置。',
  backup:'备份这份部署的数据。开始前需先停止写入。',restore:'选择备份和恢复位置。覆盖原数据前，请确认已停止写入。'
};
function optionList(items,placeholder='请选择'){
  return [['',placeholder],...items.map(i=>Array.isArray(i)?i:[i,i])];
}
function need(text,parent=$('fields')){
  parent.append(node('p','guidance',text));
}
function fields(a,draft=defaults(a)){
  invalidate();
  $('preview').disabled=false;
  const root=$('fields');
  root.replaceChildren();$('advanced').open=false;
  $('publishField').hidden=true;
  $('publishDomain').value='';
  function put(){$('args').value=JSON.stringify(draft,null,2)}
  put();
  function field(key,title,list,value,onChange,group=root){
    const c=node(list?'select':'input');
    c.name=key;c.autocomplete='off';c.required=true;
    if(list)options(c,list,value);
    else{
      if(typeof value==='number'){c.type='number';c.min='1'}
      c.value=value||'';c.placeholder='输入'+title;
    }
    group.append(node('label','',title,c));
    c.oninput=()=>{
      invalidate();
      const v=c.type==='number'?Number(c.value):c.value;
      if(onChange)onChange(v);else draft[key]=v;
      put();
    };
    return c;
  }
  if(!can(a))need('当前身份仅能预览这项变更。实际执行需要站点管理员授权。');
  if(a==='set_ingress'){
    const names=(draft.remove||[]).map(item=>{
      const r=detail.ingress?.find(x=>x.ingress_id===item.ingress_id);
      return r?r.domain+r.path:item.ingress_id;
    });
    root.append(pairs({'绑定到':nameOf(resource),'新增地址':draft.add?.map(r=>r.domain+r.path).join('、'),'解绑地址':names.join('、')}));
    return;
  }
  if(a==='set_policy'){
    field('on_failure','维护失败时',[['pause','暂停自动更新'],['rollback','回滚']],'pause',v=>draft.changes.on_failure=v);
    return;
  }
  if(a==='restore'){
    const c=field('backup_id','可用备份',[['','正在读取记录…']],'',v=>{
      draft.backup_id=v;
      draft.data=c.selectedOptions[0].dataset.data||'';
    });
    c.disabled=true;
    safe(async()=>{
      let cursor;const items=[];
      do{
        const res=await call('history',{target,kind:'backup',limit:50,...(cursor?{cursor}:{})});
        if(!c.isConnected)return;
        items.push(...res.items);cursor=res.cursor;
      }while(cursor);
      const allowed=items.filter(x=>x.verified&&x.release_id===detail.release_id);
      const rows=allowed.map(x=>[x.backup_id,[x.data,x.created&&formatTime(x.created),x.backup_id.slice(-6)].filter(Boolean).join(' · ')]);
      options(c,optionList(rows,rows.length?'请选择':'没有符合条件的记录'),'');
      allowed.forEach((b,i)=>c.options[i+1].dataset.data=b.data);
      c.disabled=false;
      if(!rows.length)need('未找到可用记录。请检查历史记录与权限。');
    })().finally(()=>{if(c.isConnected&&c.disabled){c.disabled=false;options(c,[['','无法读取记录，请重新打开重试']],'')}});
    field('destination','恢复到',[['new','新位置'],['replace','覆盖原数据']],'new');
  }
  if(a==='backup'){
    const input=field('data','备份数据',[['','正在读取记录…']],'');
    input.disabled=true;
    safe(async()=>{
      const {items}=await call('options',{...target,intent:'backup'});
      if(!input.isConnected)return;
      const data=items[0]?.data_keys||[];
      options(input,optionList(data,'选择数据'),'');
      if(!data.length)need('当前部署没有可供备份的数据，请核对数据登记与权限。');
      input.disabled=false;
    })().finally(()=>{if(input.isConnected&&input.disabled){input.disabled=false;options(input,[['','无法读取记录，请重新打开重试']],'')}});
  }
  if(['undeploy','prune','remove_project'].includes(a))need('请仔细核对影响范围和保留内容。');
  put();
}
function editor(a,draft){
  $('action').value=a;
  $('changeTitle').textContent=actions[a];
  $('changeScope').textContent=[resource.environment,resource.kind&&nameOf(resource),detail.version&&'当前 '+detail.version].filter(Boolean).join('  /  ');
  $('purpose').textContent=descriptions[a];
  $('fields').oninput=null;
  $('advanced').hidden=$('fields').hidden=false;
  fields(a,draft);$('editor').showModal();$('editor').querySelector('.scroll').scrollTop=0;
}
function newService(project){
  target={};resource={};detail={};
  changeOptions('launch',{...(inEnvironment()?{environment:env}:{}),...(project?{application:project}:{})});
}
function publishVersion(){
  if(target.deployment&&deploymentLocked(detail))return;
  const project=githubProject(resource.project);
  if(project)githubEditor(project,target.deployment?resource:null);
  else if(target.deployment)changeOptions('update',target);
  else changeOptions('launch',{application:target.project});
}
function registerApp(){
  target={};resource={};detail={};
  changeOptions('register');
}
$('change').onclick=safe(publishVersion);
$('revise').onclick=()=>{
  if($('editor').dataset.discovery){
    $('editor').close();
    return;
  }
  invalidate();$('editor').querySelector('.scroll').scrollTop=0;
};
$('args').oninput=()=>{invalidate();$('fields').hidden=true;$('preview').disabled=false};
$('publishDomain').oninput=()=>{invalidate();$('preview').disabled=!selectedChange};
$('editor').onclose=()=>{
  selectedChange=null;
  clearNetworkDraft();$('fields').onchange=null;
  delete $('editor').dataset.discovery;
  $('revise').textContent='返回修改';
  invalidate();notice('');
};
$('ack').onchange=()=>{$('confirm').disabled=!plan||!$('ack').checked};

// Intake forms use only the references supplied by discover. Keep the ordinary
// preflight JSON editor separate from these two narrower request formats.
function namedFields(){
  return Object.fromEntries([...$('fields').querySelectorAll('[name]')].map(c=>[c.name,c]));
}
function intakeForm(template,action,title,scope,description){
  invalidate();
  notice('');
  $('action').value=action;
  $('changeTitle').textContent=title;
  $('changeScope').textContent=scope;
  $('purpose').textContent=description;
  $('args').value=$('publishDomain').value='';
  $('advanced').hidden=$('publishField').hidden=true;
  $('preview').disabled=$('fields').hidden=false;
  $('fields').replaceChildren($(template).content.cloneNode(true));
  $('fields').oninput=()=>{invalidate();notice('')};
  return namedFields();
}
function startIntake(focus){
  $('editor').showModal();
  $('editor').querySelector('.scroll').scrollTop=0;
  focus.focus({preventScroll:true});
}
function githubAccount(){
  const login=node('div','github-login','正在检查个人 GitHub 连接…');
  login.setAttribute('aria-live','polite');
  window.githubLogin?.(login);
  return node('div','github-access',login,githubAccessGuide());
}
function githubBuildFields(after,source={}){
  const account=githubAccount();
  after.after(account,$('githubBuildFields').content.cloneNode(true));
  const f=namedFields();
  if(f.repository&&!f.repository.readOnly)githubRepositoryAccess(f.repository,account);
  f.build_provider.value=source.build_provider||'devops';
  f.branch.value=source.branch==='HEAD'?'':source.branch||'';
  f.workflow.value=source.workflow||'';
  f.artifact.value=source.artifact||'';
  function refresh(){
    const actions=f.build_provider.value==='github_actions';
    f.workflow.disabled=f.artifact.disabled=$('workflowFields').hidden=!actions;
    $('buildHint').textContent=actions?
      '需要 Actions 读取权限。仅读取该提交的成功构建，不会触发工作流。产物根目录需包含 index.html 或获准的 Dockerfile。':
      'DevOps 会固定源码提交，发布时从源码构建。';
  }
  f.build_provider.onchange=refresh;
  refresh();
}
function githubSettings(f,editing=false){
  const branch=f.branch.value.trim(),build_provider=f.build_provider.value;
  const draft={};
  if(branch||editing)draft.branch=branch||'HEAD';
  if(build_provider==='github_actions'||editing)draft.build_provider=build_provider;
  if(build_provider==='github_actions'){
    draft.workflow=f.workflow.value.trim();
    draft.artifact=f.artifact.value.trim();
    validate(f.workflow,/^[a-zA-Z0-9_.-]{1,100}\.ya?ml$/.test(draft.workflow),'请填写工作流文件名，例如 build.yml。');
    validate(f.artifact,/^[a-zA-Z0-9_.-]{1,100}$/.test(draft.artifact)&&!['.','..'].includes(draft.artifact),
      '请填写工作流产物名，可使用字母、数字、点、下划线和连字符。');
  }
  return draft;
}
function githubBuildDetails(source){
  const proof=source.candidate_origin||source;
  return {'构建方式':buildProvider(proof.build_provider),'分支':branchName(proof.branch),
    '读取授权':proof.authorization==='github_app'?'GitHub App':undefined,
    '仓库可见性':proof.private?'私有仓库，本站获准的操作者可复用此快照':undefined,
    '工作流':proof.workflow,'产物':proof.artifact,'构建记录':proof.run_id&&'#'+proof.run_id,
    '应用类型':buildKind(source.kind),'服务端口':source.port};
}
function githubEditor(project,service){
  const f=intakeForm('githubFields','publish_github',service?'从 GitHub 更新':'从 GitHub 部署',
    project?.project||'添加仓库',service?'按应用的构建设置检查更新。新填的域名会新增一个地址，保留已有入口。':
      project?'使用已登记的固定版本。需要变更分支或构建方式时，请先在应用详情中编辑构建设置。':
      '粘贴 GitHub 仓库地址，自动检查读取权限。核对版本后再上线。');
  if(project){
    f.repository.value=project.repository;
    f.project.value=project.project;
    f.repository.readOnly=f.project.readOnly=f.port.readOnly=true;
    f.repository.dataset.pinned=service?'no':'yes';
    $('githubOptions').hidden=true;
    f.repository.parentNode.after(...(service?[githubAccount()]:[]),
      pairs({...githubBuildDetails(project),'已登记提交':project.commit}));
  }else githubBuildFields(f.repository.parentNode);
  const available=pools().filter(p=>!project?.host||(project.hosts||[project.host]).includes(p.host));
  const current=service?.environment||(inEnvironment()?env:null);
  const selected=available.find(p=>p.environment===current)||(!service&&available.length===1?available[0]:null);
  const list=available.map(p=>[p.environment,[p.environment,p.purpose,poolStatus(p)].filter(Boolean).join(' · ')]);
  const prompt=!service&&available.length?'请选择运行环境':'没有可用环境';
  options(f.environment,selected?list:optionList(service?[]:list,prompt),selected?.environment);
  f.environment.disabled=!!service||!available.length;
  if(service)f.domain.value=routesFor(detail.deployment===service.deployment?detail:service).find(r=>r.path==='/')?.domain||service.domains?.[0]||'';
  function suggest(){
    const pool=poolFor(f.environment.value);
    const hint=$('domainHint');
    hint.replaceChildren();
    $('preview').disabled=!pool||!!pool.paused||!!pool.offline;
    $('envHint').textContent=!pool?(!service&&available.length?'选择环境后可查看部署容量和域名范围。':'请联系管理员开通 GitHub 部署环境。'):
      pool.offline?errorText.environment_offline:pool.paused?errorText.admissions_paused:
      [capacityText(pool),poolStatus(pool)==='容量已满'?'仅可更新部署':'',pool.dockerfile?'根目录有 index.html 或已授权的 Dockerfile':'根目录需有 index.html'].filter(Boolean).join(' · ');
    if(!pool)return;
    const slug=repoName(f.repository.value.trim()).split('/')[1]||'';
    const name=(f.project.value.trim()||slug).toLowerCase().replace(/[^a-z0-9-]+/g,'-').replace(/^-+/,'').slice(0,48).replace(/-+$/,'');
    const domains=pool.domains||[];
    const active=catalog.find(d=>d.kind==='deployment'&&d.state!=='removed'&&d.project===name&&d.environment===pool.environment);
    const picks=new Set([...(active?.domains||[]),...domains.map(pattern=>pattern.replace('*',name||'*'))]);
    hint.append(node('small','',picks.size?(name?'可选域名':'可用范围'):'可在发布后配置公网入口。'));
    for(const host of picks){
      if(host.includes('*'))hint.append(node('code','version',host));
      else hint.append(button(host,()=>{f.domain.value=host;changed();f.domain.focus()},'suggestion'));
    }
    f.domain.placeholder=domains[0]?.replace('*','app')||'app.example.com';
  }
  function changed(){invalidate();notice('');suggest()}
  $('fields').oninput=changed;
  suggest();
  startIntake(project?service?f.domain:f.environment:f.repository);
}
function environmentEditor(pool){
  if(!canConfigure())return;
  const f=intakeForm('environmentFields','configure_environment',pool?'编辑环境':'按 GitHub 部署配额创建环境',
    pool?.environment||'运行环境',pool?'容量按部署数量计算。基础环境的容量由站点配置。':
      '从基础环境划分 GitHub 部署配额并沿用它的域名范围。其他主机可在环境详情中单独关联。');
  f.environment.value=pool?.environment||'';
  f.environment.readOnly=f.base.disabled=!!pool;
  f.environment.dataset.revision=pool?.revision??0;
  f.purpose.value=pool?.purpose||'';
  const bases=basePools();
  options(f.base,bases.map(p=>[p.environment,p.environment]),pool?.host||poolFor(env)?.host);
  f.capacity.readOnly=!!pool?.base;
  f.capacity.value=pool?.capacity??1;
  f.paused.checked=!!pool?.paused;
  function capacity(){
    const base=poolFor(f.base.value);
    $('preview').disabled=!base;
    if(!base){$('capacityHint').textContent='找不到基础环境，请刷新后重试。';return}
    f.capacity.min=Math.max(pool?.used||0,1);
    f.capacity.max=base.capacity;
    $('capacityHint').textContent=[pool&&'已用 '+pool.used,'上限 '+base.capacity,base.remaining!=null&&'主机共享余量 '+base.remaining].filter(Boolean).join(' · ');
  }
  f.base.onchange=capacity;capacity();
  startIntake(pool?f.purpose:f.environment);
}
function validate(control,valid,message){
  if(valid)return;
  const options=control.closest('details');
  if(options)options.open=true;
  control.focus();
  throw Error(message);
}
function checkName(control){
  validate(control,/^[a-z0-9][a-z0-9-]{0,47}$/.test(control.value.trim())&&!control.value.trim().endsWith('-'),
    '名称请用 1 至 48 个小写字母、数字或连字符，首尾不能是连字符。');
}
function environmentDraft(f){
  checkName(f.environment);
  validate(f.capacity,f.capacity.checkValidity(),errorText.invalid_capacity);
  const environment=f.environment.value.trim();
  validate(f.environment,f.environment.readOnly||!poolFor(environment),errorText.environment_conflict);
  return {environment,base:f.base.value,purpose:f.purpose.value.trim(),capacity:f.capacity.valueAsNumber,
    paused:f.paused.checked,expected_revision:Number(f.environment.dataset.revision)};
}
function githubDraft(f){
  const repository=f.repository.value.trim(),domain=f.domain.value.trim().toLowerCase();
  validate(f.repository,githubRepositoryName(repository),errorText.invalid_github_url);
  validate(f.domain,!domain||domain.includes('.')&&domain.split('.').every(part=>/^[a-z0-9][a-z0-9-]{0,62}$/.test(part)&&!part.endsWith('-')),errorText.invalid_domain);
  const draft={environment:f.environment.value,...(domain?{domain}:{})};
  if(f.repository.dataset.pinned!=='yes')draft.repository=repository;
  if(f.build_provider)Object.assign(draft,githubSettings(f));
  if(f.project.value.trim()){checkName(f.project);draft.project=f.project.value.trim()}
  validate(f.port,f.port.checkValidity(),errorText.invalid_port);
  if(f.port.value)draft.port=f.port.valueAsNumber;
  return Object.assign(draft,placementDraft());
}
function intakeReview(action,input,pre){
  const github=action==='publish_github';
  if(github&&!pre?.plan_ref)throw Error('未收到有效的部署计划，请重新预览。');
  const title=github?(pre.updating?'更新部署':'新建部署'):$('changeTitle').textContent;
  const body=node('div','plan',badge(title,github&&pre.updating?'warn':'ok'));
  if(github){
    const existing=catalog.find(d=>d.kind==='deployment'&&d.deployment===pre.deployment);
    const extra=pre.updating&&!existing?.domains?.includes(pre.domain);
    planRoutes(pre,body);
    placementSummary(pre,body);
    if(pre.kind==='dockerfile')body.append(node('p','guidance','仅部署信任的源码与基础镜像，构建期间 RUN 无网络，运行时使用独立内网。'));
    body.append(pairs({'运行环境':pre.environment,'部署':pre.name||pre.deployment,'访问域名':pre.domain,
      '仓库':pre.repository,'提交':node('code','',pre.commit),'应用':pre.project,
      ...githubBuildDetails(pre),'计划有效至':pre.expires_at&&formatTime(pre.expires_at)}),
      node('p','',pre.domain?(extra?'将保留原有地址。':'')+'此域名将对外公开，请在公网验证通过后分享。':'不新增公网地址，已有入口保持不变。'),
      node('details','raw',node('summary','','查看完整部署计划'),raw(pre)));
  }else body.append(pairs({'环境':input.environment,'基础环境':input.base,'用途':input.purpose||'未填写','部署容量':input.capacity,
    'GitHub 部署':input.paused?'暂停部署与更新':'允许部署与更新'}),node('p','','已部署的应用会继续运行。'));
  $('planView').replaceChildren(body);
  plan=github?{action,ref:pre.plan_ref,environment:pre.environment}:{action,input};
  $('preview').hidden=$('params').hidden=true;
  $('revise').hidden=$('confirm').hidden=$('confirm').disabled=false;
  $('confirm').textContent='确认'+(github?pre.updating?'更新':'部署':'保存');
  $('editor').querySelector('.scroll').scrollTop=0;
}
function showPlan(pre,a,input){
  const pending=pre.approval==='pending';
  const ready=pre.state==='ready'&&pre.plan_ref&&(pending||pre.approval==='approved');
  const verdict=pre.state==='no_change'?'无需变更':!ready?'预检未通过':pending?'等待站点批准':'预检通过';
  const tone=pre.state==='no_change'?'':!ready?'bad':pending?'warn':'ok';
  const body=node('div','plan',badge(verdict,tone));
  const scope=pre.target||input;
  const title=catalog.find(i=>i.deployment&&i.deployment===scope.deployment);
  const oldVersion=input.current_version||(target.deployment&&input.deployment===target.deployment&&detail.version);
  const nextVersion=pre.revision||input.revision||input.release_id;
  const keep={persistent_data:'持久数据',backups:'备份',history:'历史记录'};
  const intent=pre.intent||input.intent;
  body.append(pairs({'操作':pre.title||$('changeTitle').textContent,'部署':input.name||title?.name||scope.deployment,'应用':pre.application||scope.project||input.application,'环境':scope.environment||input.environment,
    '版本编号':input.release_id,'清单路径':input.manifest,'依赖':pre.assembly?.length||pre.dependency_choices?.length?undefined:input.bindings&&Object.entries(input.bindings).map(([key,b])=>key+' → '+(b.ref||b.strategy||b.mode)).join('、'),
    '版本':nextVersion&&[oldVersion,nextVersion].filter(Boolean).join(' → '),'执行顺序':pre.sequence,'变更意图':({scale:'调整副本数',stop:'停止',start:'启动',restart:'重启'})[intent],'副本数':input.replicas&&[detail.replicas,input.replicas].filter(Boolean).join(' → '),
    '自更新':pre.strategy==='owner_last'?(pre.replicas+' 个节点 · 管理端与执行端逐一核对 · 负责人最后更新'):undefined,
    'Compose 单实例':pre.strategy==='in_place'?'仅操作当前服务，保留原挂载。重启或换版时会短暂断开。':undefined,
    '滚动策略':pre.rolling&&('至少 '+pre.min_ready+' 个就绪，临时新增上限 '+pre.rolling.max_surge+'，观察 '+pre.rolling.min_ready_seconds+' 秒，排空 '+pre.rolling.drain_timeout+' 秒'),
    '应用来源':[input.previous_source,input.source].filter(Boolean).join(' → '),'恢复目标':input.destination==='replace'?'覆盖原数据':input.destination==='new'?'新位置':'','数据':input.data,
    '新增地址':!pre.ingress&&input.domain||input.add?.map(x=>x.domain+(x.path||'/')).join('、'),
    '解绑地址':input.remove?.map(x=>{const r=detail.ingress?.find(i=>i.ingress_id===x.ingress_id);return r?r.domain+r.path:x.ingress_id}).join('、'),
    '变更后的地址':(pre.ingress||input.ingress||[]).map(r=>r.domain+(r.path||'/')+(r.deny?'（拒绝访问）':'')).join('、'),
    '保留内容':pre.retained?.map(v=>keep[v]||v),'待清理制品':a==='prune'?pre.candidates?.join('、'):undefined,'待绑定资源':pre.dependency,
    '所需能力':pre.missing?.join('、'),'原因':errorText[pre.code]||(!pre.line&&(!ready||!scope.gateway)&&pre.hint)||pre.code,'计划有效期':pre.expires_in_seconds&&pre.expires_in_seconds+' 秒'}));
  planRoutes(pre,body);
  placementSummary(pre,body);
  if(a!=='interaction.apply'&&pre.candidate_origin?.kind==='github')
    body.append(valueBox('候选版本出处',originView(pre.candidate_origin)));
  if(pre.assembly?.length){
    const rows=node('div','allocations');
    for(const item of pre.assembly){
      const label=bindingActions[item.action]||item.action;
      const manual=input.bindings?.[item.dependency];
      const action=!manual&&item.action==='allocate'?'自动分配':!manual&&item.action==='bind'?'自动绑定':label;
      rows.append(node('div','allocation',node('div','grow',node('b','',item.dependency+' → '+bindingLabel(item)),
        item.share?node('small','','共享 · '+item.share+(item.sharing_group==='default'?'':' · '+item.sharing_group)):null,
        item.allocation?node('small','','分配编号 · '+item.allocation):null),badge(action,item.action==='release'?'warn':'')));
    }
    body.append(valueBox('资源变更',rows));
    if(pre.assembly.some(item=>item.action==='retain'))
      body.append(node('p','guidance','下线后保留数据和分配记录，仍会占用提供方的容量。'));
  }
  if(pre.state==='blocked'&&pre.supply_options?.length){
    const rows=node('div','allocations');
    for(const option of pre.supply_options){
      rows.append(node('div','allocation',node('div','grow',
        node('b','',[option.application,option.environment,option.name].join(' / ')),
        node('small','',[option.source,option.revision,...(option.capabilities||[])].filter(Boolean).join(' · '))),
        button('预览独立部署',()=>changeOptions('launch',
          {environment:option.environment,application:option.application},{providerRef:option.ref}),'normal')));
    }
    body.append(valueBox('可先单独部署以下资源提供方',rows),node('p','','提供方就绪后，请重新预览当前部署。'));
  }
  for(const effect of pre.affected||[]){
    const reason=effect.reason==='override'?'覆盖原有泛域名路由':effect.reason;
    body.append(node('p','danger',[effect.domain,reason,effect.deployment].filter(Boolean).join(' · ')));
  }
  if(pending){
    body.append(node('p','guidance','请将计划号交给站点负责人审批。站点核准后，勾选下方确认。'));
    for(const [label,value] of [['计划号',pre.plan_ref],['指纹',pre.fingerprint]])if(value)
      body.append(node('div','idLine',node('small','',label),node('code','grow',value),copy(value)));
  }
  body.append(node('details','raw',node('summary','','查看完整预检结果'),raw(pre)));
  $('planView').replaceChildren(body);
  if(ready){
    plan={action:a,ref:pre.plan_ref,pending};
    $('preview').hidden=$('params').hidden=true;$('revise').hidden=$('confirm').hidden=false;
    $('confirm').textContent='确认'+(({scale:'调整副本',start:'启动',restart:'重启',stop:'停止'})[intent]||$('changeTitle').textContent);
    $('approval').hidden=!pending;$('confirm').disabled=pending;
  }
  if(ready)$('editor').querySelector('.scroll').scrollTop=0;
  else $('planView').scrollIntoView({block:'nearest'});
}
$('preview').onclick=safe(async()=>{
  invalidate();
  notice('');
  const id=formVersion,a=$('action').value;
  if(a==='interaction.apply')return previewNetwork(id);
  if(a==='apply')return previewOption(id);
  if(a==='configure_environment')return intakeReview(a,environmentDraft(namedFields()));
  if(a==='publish_github'){
    const draft=githubDraft(namedFields());
    $('preview').disabled=true;
    $('planView').replaceChildren(node('p','hint','正在读取仓库并检查部署条件…'));
    try{
      const pre=await call('preview_github',draft);
      if(id===formVersion){
        placementFields(pre,draft);
        if(pre.state==='blocked')showPlan(pre,a,draft);
        else intakeReview(a,draft,pre);
      }
    }catch(e){
      if(id===formVersion){$('planView').replaceChildren();throw e}
    }finally{
      if(id===formVersion)$('preview').disabled=false;
    }
    return;
  }
  let input;
  try{input=JSON.parse($('args').value)}catch{throw Error('请检查高级参数中的 JSON 格式')}
  if(!$('fields').hidden){
    const missing=[...$('fields').querySelectorAll('[required]')].find(c=>c.disabled||!c.checkValidity());
    if(missing){missing.focus();throw Error('请先填写或选择'+missing.parentNode.firstChild.textContent)}
  }
  if(!input||Array.isArray(input)||typeof input!=='object')throw Error('预检输入应为 JSON 对象');
  if(target.deployment&&input.deployment!==target.deployment)throw Error('请在当前部署内操作');
  if(input.environment&&input.environment!==(resource.environment||env))throw Error('请先切换到目标环境');
  if(target.project&&input.project!==target.project)throw Error('请先打开目标应用');
  $('preview').disabled=true;
  try{
    const pre=await call('preflight',{action:a,input});
    if(id===formVersion)showPlan(pre,a,input);
  }finally{if(loginRef)$('preview').disabled=false}
});
function operationView(data,environment){
  dirty=true;
  $('editor').close();
  const destination=environment||env;
  if(!$('drawer').open||environment){
    const row=catalog.find(i=>i.deployment&&i.deployment===data.deployment)||catalog.find(i=>i.kind==='environment'&&i.environment===env);
    drawer(row||{kind:'environment',environment:destination||'本站'});
    cache.clear();
  }
  panel++;switchTab('history');progress(data);
}
$('confirm').onclick=safe(async()=>{
  const p=plan;
  if(!p||(p.pending&&!$('ack').checked))return;
  plan=null;$('confirm').disabled=true;
  const id=formVersion;
  const locked=$('editor').querySelectorAll(':is(input,textarea,select,button):enabled:not(.close)');
  for(const c of locked)c.disabled=true;
  let accepted;
  try{
    const input=p.action==='configure_environment'?p.input:p.action==='publish_github'?{plan_ref:p.ref}:{plan_ref:p.ref,confirm:true};
    accepted=await call(p.action,input);
  }catch(e){
    if(id!==formVersion||e===stale)return;
    if(p.action==='configure_environment')throw e;
    if(p.action==='publish_official'&&['busy','plan_expired','stale_plan','denied','deployment_exists','source_denied','approval_required'].includes(e.message))throw e;
    if(p.action==='publish_github'&&['busy','plan_expired','stale_plan','admissions_paused','pool_full','denied'].includes(e.message))throw e;
    if(e.message==='approval_required'){
      plan={...p,pending:true};$('approval').hidden=false;$('ack').checked=false;
      throw e;
    }
    $('track').hidden=false;
    $('track').onclick=safe(async()=>{const o=await call(p.fabric?'interaction.get_operation':'get_operation',{plan_ref:p.ref});if(id===formVersion){if(p.fabric)return finishNetwork(o,p);operationView(o,p.environment)}});
    throw Error((errorText[e.message]||e.message)+'。请先查询原计划的受理情况。');
  }finally{
    for(const c of locked)c.disabled=false;
    if(id===formVersion){$('preview').disabled=!loginRef;$('confirm').disabled=true}
  }
  if(id!==formVersion)return;
  if(p.fabric)return finishNetwork(accepted,p);
  if(p.registered)return finishNetwork(accepted,{intent:'register',changes:{application:p.registered}});
  if(p.action!=='configure_environment')return operationView(accepted,p.environment);
  $('editor').close();
  env=p.input.environment;
  if($('drawer').open){dirty=false;$('drawer').close()}
  try{install(await discover());await showPage('environment',p.input.environment,'resources')}
  catch(e){if(e!==stale)throw Error('环境已保存，列表暂时无法更新，请刷新。')}
});
initInventory();signout(true);
safe(()=>connect(true))();
