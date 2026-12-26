# DevOps 的 Loom Core 桥接

每个实例内运行一个 `loom-devops-bus` 子进程。它嵌入 Loom Core Go 库，负责当前站点的传输、请求关联和收件去重。不会启动独立的 Core 服务或接收管理请求。单机模式无需这个进程。

## 构建

在本目录使用 Go 1.25 或以上版本。依赖版本和摘要保存在 go.mod、go.sum。

```sh
go mod verify
go test -mod=readonly ./...
CGO_ENABLED=0 go build -mod=readonly -trimpath -buildvcs=false -o /tmp/loom-devops-bus .
```

可选的 `TestInterruptedTransportAck` 需要一次性 PostgreSQL 库。先调用 `manager.fabric.initialize` 初始化测试站点的表，使用测试 UUID `aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa`，并将测试库连接通过 `LOOM_DEVOPS_BRIDGE_TEST_PG` 交给 `go test`。该项会写入独立请求，需每次使用新的空站点。它在发送确认前暂停一个副本，模拟 Redis 重启丢失已发送的数据，验证另一副本在前者完成确认后仍能使用原始字节补发，且两个副本重复消费只产生一条收件记录。

跨平台构建 Linux 版本时设置 `GOOS=linux` 与对应的 `GOARCH`。Compose 镜像只需在 Go 构建阶段复制本目录，最后将可执行文件复制到运行镜像。离线构建需提前准备 Go 模块缓存或平台对应的受信二进制文件。

[third_party/loom-core](third_party/loom-core) 是同组织 [loom-core 的 c403ff808e4cce23719bcbed5165181161cc6d65](https://github.com/wyw-ai/loom-core/tree/c403ff808e4cce23719bcbed5165181161cc6d65) 的 Go 生产源码快照。保留原始模块名，由 `replace` 绑定，构建时无须访问私有仓库。快照只包含该提交的 go.mod、go.sum 及 storage、wire、transport 软件包中的非测试 Go 文件。升级时从核准提交重新导出这组文件，核对差异，更新依赖版本与校验和，重跑本目录测试及双实例接管验收。不要在快照中单独修改协议。

## 站点绑定

| 私有环境变量 | 含义 |
| --- | --- |
| `LOOM_BUS_PG` | 同一站点的 PostgreSQL 管理库连接，需有 Core 表的建表和读写权限 |
| `LOOM_BUS_SITE` | 站点小写 UUID，供 Core 命名空间和通信域 `devops-<uuid>` 隔离使用 |
| `LOOM_BUS_REDIS` | 受信 Redis Streams 地址，需支持 XAUTOCLAIM |
| `LOOM_BUS_KEY` | 站点独立生成的 32 字节密钥，以 64 位十六进制传入 |
| `LOOM_BUS_NODES` | 本站点获准的执行节点，逗号分隔 |

节点共用一个站点的数据库与传输授权。只允许同一信任边界内的宿主运行此进程。站点凭据和密钥不得经消息传输或写入日志。实例身份每次启动随机生成。

- `manager → observer` 传递 devops.operation 事实。逻辑订阅为 devops.observer，按原事实标识存档。
- `manager → executor-<node>` 定向发出 devops.step 命令。请求号、目标、正文与首次截止时间固定。执行端用站点派发记录的期限和实时授权核对后才执行。
- `executor-<node> → manager` 按原请求返回唯一一次结果。Core 检查反向路径、序号和状态，超时或不确定结果交给部署逻辑核验。

## 事务和恢复

[管理器与执行器](../manager/fabric.py) 在业务事务写入站点 outbox。桥接只领取已提交的记录，使用 PostgreSQL 行锁跳过其他副本正在处理的项。同一短事务保存原始信封字节及 Core 的请求和发件记录。随后使用 Core 的出站租约发送，外部网络调用不占用数据库事务。Core 保存发送前后的恢复点。

接收端核对签名、站点、端点、消息类型以及原始登记字节。回执先经 Core 关联到原请求。消费事务通过 Core 登记收件、按订阅去重并写入业务 inbox，提交后才确认 Redis 消息。进程在关联与消费之间退出时，重放相同回执仍可继续。无效输入只记录隔离标识。

任一存活的副本都可以处理所有已登记方向。未确认的消费可被接管。站点通过 `retry_at` 每隔约两秒核对尚无收件记录的消息，复用原始字节再次提交给 Core。`sent_at` 只记录成功写入流的时间，重排时不会清除该记录。已有终态的请求受 Core 抑制。每个目标独立发送，网络请求有时限，单个方向的失败不会阻塞其他方向或站点事务。发送者中途退出时，现有 Core 发送租约需先过期，恢复时间还取决于网络和积压量。Redis 恢复后可从站点库补投。收件确认只代表消息持久化，实际操作结果以执行端记录与相应回执为准。此方式要求同一份持久管理库，无法从库本身的历史丢失中自动恢复。
