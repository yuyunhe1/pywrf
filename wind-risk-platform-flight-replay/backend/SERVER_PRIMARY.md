# 服务器主算与本机接管

## 日常使用

当前页面入口是本机 `http://127.0.0.1:5174`。临时公网继续使用本机已有的 Cloudflare 隧道。VPN 在线时，网页、HTTP 代理和 SSH 客户端运行在本机，规划、评估、回放取数和 GFS 下载由服务器承担。本机关闭会同时关闭这两个页面入口。

在工作区根目录的 PowerShell 7 中启动。重复执行命令会检查已有监听端口。

```powershell
.\wind-risk-platform-flight-replay\backend\scripts\start_platform_gateway.ps1 -StartLocal -StartFrontend
Invoke-RestMethod http://127.0.0.1:18080/api/platform/status
```

页面顶部显示新任务的执行位置和等待同步的保存数量。VPN 断开期间可以使用旧批次覆盖范围内的地图、规划、回放、窗口、历史浏览、导出和新增保存。本机继续执行 2 GiB 单进程保护与 2 GiB 可用内存保护。历史改名、修改、删除在服务器恢复后开放。历史主库在服务器，断线新增记录先写入本机 SQLite 和持久待传表。重连、关闭页面或网关重启后，以同一个 UUID 和内容摘要确认保存。

| 服务 | 地址 |
| --- | --- |
| 前端与现有公网隧道的目标 | 本机 5174 |
| 本机请求网关 | 本机回环 18080 |
| 本机备用 API | 本机回环 8001 |
| 经 VPN 的 SSH 转发 | 本机回环 18081 到服务器回环 18081 |

网关每 2 秒探测一次，每次最多等待 2 秒。第一次探测失败后，页面显示“服务器重连中”。从本次连续失联的首个失败探测起计满 18 秒，且本机就绪时，新规划才切换至本机。中间一次成功探测会清零失联计时。规划提交前的预报查询和批次确认可重试。持续切到本机后，服务器需连续健康 30 秒才恢复接收新规划。

正在计算的任务单独获得 40 秒重连时间。页面轮询优先查询原节点的任务编号，查询成功即清零任务失联计时，即使新规划已转本机。如果持续失联且已有验收结果，网关保留该结果。尚无结果时，网关等待本机就绪，核对原批次、高度、时间模型、空间风险模型及文件哈希后，使用原起飞时刻在本机重算一次。指纹不同则提示用户重新选择预报。页面拥有者的失联回收时限仍为 60 秒。节点切换和 SSH 转发退出记录在网关错误日志中。

创建任务的页面在每次进度查询中携带页面标识和本次提交序号。执行节点收到匹配查询或 WebSocket 心跳时，均会重置 60 秒离线计时。其他页面、旧提交和普通状态查询不能续期。关闭页面仍会立即请求取消；关闭通知丢失时，从最后一次有效联系起满 60 秒回收。网关断线时从缓存返回的进度不会延长执行节点上的任务。

## 每日清理

`wind-platform-retention.timer` 在服务器本地时间（Asia/Shanghai）02:00 唤起一次维护任务。使用 `Persistent=true`，错过执行时间可在恢复后补跑。脚本按当前运行的主节点容器 ID 和实际挂载定位数据，仅当身份、部署目录和访问模式匹配时才进入普通风场清理。API 容器开启 `PLATFORM_SERVER_RETENTION=1`，用跨进程批次锁保护读者，GFS 清理和下载互斥。

- 平台只处理可识别的旧 GFS 文件、派生风场及遗留临时文件。已发布的 WRF 批次、仍在预报期内的批次、最近两个受管 GFS 批次、最近 24 小时使用或写入的批次、已保存航线引用的批次和有读取锁的文件优先保留。
- 原始 d02 输出、GPU 工作文件、WPS 的 GFS 输入需起报至少 72 小时，且已超过 24 小时未写入。保留最新两个完整预报、保存记录、运行中的自定义任务和打开的文件。仅处理已退出发布目录索引的 NPZ 批次，不改两个发布索引。地理资料、程序和航线数据库均不参与回收。
- 自定义降尺度结果仅处理已完成或失败超过 24 小时、目录完整且未在使用的任务。详情见[自定义降尺度](CUSTOM_DOWNSCALE.md)。

在本机 `backend` 目录执行 `.\.venv\Scripts\python.exe scripts/deploy_server_retention.py --install` 可更新管理脚本；先在服务器试算，三部分均成功才启用定时器。可直接在服务器检查状态或只读预演：

```bash
systemctl list-timers --all wind-platform-retention.timer
/opt/miniconda3/envs/pywrf/bin/python3.7 -B /root/pyWRF-automation/operations/platform_retention/current/daily_retention.py
journalctl -u wind-platform-retention.service -n 30 --no-pager
cat /root/pyWRF-automation/operations/platform_retention/last-run.json
```

`last-run.json` 在首次正式执行后生成。`planned_*` 为试算值，`removed_bytes` 为实际删除文件的统计值；使用中或清理前发生变化的文件可在正式执行时跳过。

## 部署和数据

服务器工程位于 `/root/pyWRF-automation/wind-platform-api/`。生产容器为 `wind-platform-primary`，代码只读挂载在 `/srv/platform`。容器只监听服务器回环，通过 VPN 内的 SSH 访问。生产端口 8000、8001 继续由原服务使用。

生产镜像 `wind-platform-api:py31118-v2` 使用 CPython 3.11.18。2026 年 11 月 30 日 18:36 的推荐任务在旧解释器上报告 `AST constructor recursion depth mismatch`，2.61 秒后终止。升级时复用原数值依赖、挂载和并行配置。部署脚本核验固定 Python 归档的 SHA256。可用 `docker exec wind-platform-primary python -V` 核对运行版本。[CPython 并发解析问题记录](https://github.com/python/cpython/issues/106905)

- `releases/` 存放按时间命名的源码包。部署脚本通过 SSH 校验包的 SHA256。
- `shared/primary/` 存放主库、导出文件、私有节点配置及按部署版本隔离的派生风场缓存。`shared/gfs/` 存放 GFS 文件。`logs/` 存放下载及构建日志。
- 生产 WRF 十分钟 NPZ 目录只读挂载。API 按已发布索引的文件身份刷新缓存。服务器每 30 分钟检查 GFS 更新。本机网关校验各文件的大小及 SHA256，并在 f001–f012 全部齐备后原子发布镜像索引，保留最近两个完整批次供查询。作为备用节点运行时本机暂停独立 GFS 下载。完整回退到直连模式会恢复本机下载。本机 WRF 同步沿用现有十分钟整批校验机制。
- 容器采用 CPU 标量验收，CPU 配额为 16，内存和内存加交换空间上限均为 48 GiB。宿主机预留 32 GiB、容器预留 6 GiB，单进程保护线 8 GiB。一个 API 工作进程管理最多四个方向搜索子进程。完整 WRF 风场、60 万标签、120 秒指定时刻首解预算、后续起飞时刻每次 60 秒及 7200 秒父级预算继续生效。
- 派生数据开始新写入前检查至少 100 GiB 磁盘余量。服务器脚本 `prune_platform_cache.py` 默认列出退役超过 72 小时、且未被运行容器挂载的缓存代际；`--apply` 才执行清理。数据库、发布的原生 WRF 产品和当前计算中的缓存保留。

初次部署或升级使用已有本机 API Python 环境，SSH 主机密钥须已登记。先运行隔离节点验收，再在任务结束后更新生产。脚本为新节点生成独立凭据，复用已存在的主库。

```powershell
$py = '.\wind-risk-platform-flight-replay\backend\.venv\Scripts\python.exe'
$scripts = '.\wind-risk-platform-flight-replay\backend\scripts'
& $py "$scripts\deploy_platform_node.py" --trial
& "$scripts\start_platform_gateway.ps1" -Trial -StartLocal
& $py "$scripts\verify_platform_gateway.py" --quick --restart
& $py "$scripts\deploy_platform_node.py"
```

## 回退

临时固定本机计算或恢复自动选择可分别执行以下命令。现有任务保持执行节点，新的请求使用所选模式。

```powershell
.\wind-risk-platform-flight-replay\backend\scripts\start_platform_gateway.ps1 -ForceLocal
.\wind-risk-platform-flight-replay\backend\scripts\start_platform_gateway.ps1 -Auto
```

需要让当前 V3 前端永久直连本机 8001 时，运行 `backend/scripts/restore_local_entry.ps1`。它核实本机健康、等待历史同步结束、备份本机数据库与导出文件，然后使用当前 V3 构建启动前端。已确认的历史和待传路线均已落入本机库。进入直连模式后，本机可独立修改历史；再次启用服务器主库前应核对直连期间的变更，避免镜像覆盖。网关和本机后端使用新版平台的 `backend/.venv`。节点私钥和 `node.key` 仅用于本机运维。

## 2026-11-29 验收

已核对迁移时的 1 条固定航线、原 route_id、几何、时间字段和 2 个导出文件的字节哈希。生产历史库只用于迁移和读取验证。断线写入使用独立测试库。

| 项目 | 实测结果 |
| --- | --- |
| WRF 100 m AGL，约 0.77 km，WA-LPA*／A*／LPA* | 经前端代理从提交到取得首解分别为 2.62／1.35／1.24 秒 |
| WRF 200 m AGL，首次使用及复用该高度的派生缓存 | 5.72／1.14 秒，完整风场加载 3.31／0.23 秒 |
| GFS 100 m AGL，同一短线首次调用及热缓存调用 | 21.61／1.51 秒，完整风场加载 13.77／0.009 秒 |
| 长线资源对照 | 11 月 29 日 06 UTC WRF，23:35 北京时间、100 m AGL、10 m/s、避风优先。使用已保存“默认航线 A”的端点。完整风场加载 0.21 秒，搜索约 76.60 秒后达到 60 万标签保护线，当时未发布原时刻首解 |
| 断开测试 SSH 转发 | 两轮独立演练分别用 7.26／7.27 秒改由本机接管；未完成任务只重算一次 |
| 断线期间重启本机后端和网关 | 待传记录、UUID、回放帧的原预报身份保留；恢复后重复保存和补传仍只有一条记录；改名／删除在离线时被拦截 |
| 本地及临时公网入口 | 同一前端构建和网关，能读取实际执行位置；服务器只监听 127.0.0.1:18081 |

原任务 `3ff8fd93` 在本机完整风场准备阶段约 0.04 秒触发内存保护。该任务未留下可核实的起终点，表中长线为同气象配置的对照。短线均独立查询了同版本的飞行剖面、风场二进制帧和通航窗口。时间截至接口返回，浏览器绘制由使用者人工验收。逐次测量、断线重启记录和测试输出保存在工作区 `data/platform_gateway/`。

生产容器在本次测量中的 cgroup 内存峰值约 1.44 GiB。最终逐项核对了两端 WRF、GFS 同批次的预报指纹、历史记录和导出文件哈希；公网入口完成了实际任务创建、拥有者 WebSocket 心跳确认及取消。隔离节点验证了固定本机及恢复自动选择，验收结束后已停用。后端 API 环境通过 477 项测试，V3 独立数值环境通过 18 项，前端通过 199 项测试及生产构建。
