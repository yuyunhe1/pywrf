# 自定义降尺度：运行与验收

入口与参数见[平台指南](../PLATFORM_GUIDE.md#自定义-wrf-降尺度)。此流程只提供自定义风场浏览，常规 WRF 的发布目录与航线规划数据源保持独立。

## 运行路径

- 已登录页面通过网关 `18080` 或本机直连 `8001` 使用 `/api/downscale/options`、`/api/downscale/jobs` 及对应任务的进度、`times`、`frame` 和 `point`。只有提交任务使用 POST。前端只持有任务编号，不连接 SSH。任务编号仅在当前标签页的会话存储中恢复，不保存定位坐标草稿。
- 网关通过登记过主机密钥的 SSH 连接调用服务器固定命令，JSON 经标准输入传递。Windows 沿用 `PLATFORM_SSH_HOST`、`PLATFORM_SSH_KEY` 或既有默认配置。远端只接受四个数值边界与整数时长，禁止从请求中指定程序、路径、CPU 或物理参数。状态及产品通过 SFTP 按需读取，首个地图请求不下载整批数据。
- 服务器服务为 `wind-custom-downscale.service`。独立根目录 `/root/pyWRF-automation/operations/custom_downscale` 下的 `current` 指向当前代码，`jobs/<任务编号>` 存放状态、命名表、日志及产品。一次执行一个任务，在队和运行合计不超过三个；同一区域、时长、起报和起始时刻的重复请求复用已有非失败任务。单次执行上限 7200 秒。网络中断不会停止已受理的任务。
- 选择现有 GFS 全球 WPS 文件，逐小时检查同一起报、时效与网格边界；输入以硬链接固定。用户可见选区同时受平台中国区范围约束。额外的外层边界区必须在全球输入覆盖内。生产 HPBL 已覆盖时复用；否则只获取同一批次的 HPBL 变量并按目标区域处理。时间和单位不匹配时拒绝发布。
- 复用服务器现役 `operations/native_wrf_10min/active.json` 所指的 WPS、REAL、C1R SLAB、垂直分层及导出器。外层 9 km、内层 3 km，投影中心取选区中心；按投影尺寸和 3:1 嵌套要求补充网格，含边界缓冲。小选区保留模式所需最小计算网格，展示时按用户边界裁剪，缩小区域不会提高模式分辨率。
- 气象输入最多 6 组并行，REAL 初始化最多 64 个逻辑 CPU，避开生产 CPU 24–39 和对应同核线程 72–87。积分按现役引擎探测可用 GPU；最多 8 个进程导出原生 10 分钟帧。检查完成标志、源时次、U/V 有效性、文件大小和 SHA256，整批完成后才将 `product` 目录原子发布。
- 服务器剩余空间不足 100 GiB 时暂停新任务。任务结束或服务恢复中断任务时释放该任务的输入链接和临时计算产物。

## 进度和地图

- 运行中的任务约每 5 秒更新进度。预计剩余时间按实际积分时长、两层网格大小和已完成阶段估算；积分时统计稳定的原生时次文件，导出时统计请求时段内已写好的时次。排队时显示预计计算耗时；等待 GPU 时保留已完成比例、显示预计剩余计算耗时，暂不报预计完成时刻。所有时次验收并发布后才达到 100%。
- 地图在选区内显示自定义 WRF，选区边界外约 180 公里内用 GFS 补充显示。以 WRF 有效时刻所在小时为准，优先用该任务的 GFS 驱动批次，缺失时仅尝试同一有效小时的 GFS；仍缺数据则不显示背景。两层的数据版本分别管理，GFS 背景不改变自定义 WRF 产品或航线规划输入。

## 每日空间回收

- **服务器：北京时间 02:00。** `wind-platform-retention.timer` 运行统一维护任务，其中自定义降尺度分支仅清理超过 24 小时的、状态明确且内容可识别的已完成或失败任务。提交锁避免与接收请求冲突；运行和排队任务、仍有文件打开的任务、过去 24 小时内读取过产品的任务、未知文件和清单不完整的目录均跳过。地理资料、共享静态输入和历史航线不属于自定义任务清理范围。定时生产风场和派生缓存由统一维护任务的其他分支处理。
- **本机：北京时间 02:00。** Windows 任务 `WindPlatform-CustomDownscaleRetention` 同时清理网关和本机直连模式的自定义 WRF 派生缓存，按最近使用时间保留 24 小时，并跳过其他进程正在读取的缓存。网关也按 `FORECAST_DISK_RESERVE_GIB` 预留空间。计划时间错过后可在账户登录且任务可运行时补执行。

在服务器查看下次执行时间、配置和清理日志：

```bash
systemctl list-timers --all wind-platform-retention.timer
systemctl cat wind-platform-retention.timer wind-platform-retention.service
journalctl -u wind-platform-retention.service -n 50 --no-pager
```

在本机 `backend` 目录查看计划任务及上次清理报告，或仅预览待清理数据：

```powershell
Get-ScheduledTask -TaskName WindPlatform-CustomDownscaleRetention | Get-ScheduledTaskInfo
Get-Content ..\..\data\platform_gateway\custom-downscale-retention.json
.\.venv\Scripts\python.exe scripts/prune_local_downscale.py
```

## 安装或更新

在已有生产 WRF 工具链的主机上，首次将本目录 `server_wrf_10min/custom_geog.py` 放到独立的自定义降尺度工作区，使用 `/opt/miniconda3/envs/pywrf/bin/python3.7 custom_geog.py` 准备静态资料。脚本将 `WRF_GEOG/WPS_GEOG_LOW_RES` 与 `WPS_GEOG_HIGH_RES` 中的现有资料按只读方式引用，补齐缺失的 UCAR 默认静态字段，生成 `geog/manifest.json`。已有完整压缩包可加 `--offline`。不修改原 WPS 表或生产地理资料。

在本机 `backend` 目录运行：

```powershell
.\.venv\Scripts\python.exe scripts/deploy_custom_downscale.py
```

部署程序只发布自定义服务，验证包摘要、运行依赖、GFS 可用性和地理数据清单，遇在队或运行中的自定义任务会停止切换。新版本由系统服务管理，服务器上的 `systemctl status wind-custom-downscale.service` 查看运行情况。在 `jobs/<任务编号>/` 查看 `status.json`、`worker.log`、`gpu.log` 及 `receipt.json`。前端更新使用原有 `npm run release` 和平台启动脚本。

## 进度与周边补图验收

两条 6 小时历史任务用于初始校准：从相应 GFS 起报点分别需要积分 11、15 小时，估时为 371、499 秒，记录的工作进程耗时约 368、497 秒。这是校准回算，不能据此推断其他区域、时长及排队时的误差。进度回归覆盖等待资源、帧落盘、导出、发布前小于 100%、断线和过期响应。真实任务的 14:20 UTC、100 m AGL 自定义帧与同批次 14:00 UTC 的 GFS 数据通过网关解码，选区边界和外围数据覆盖检查通过。

## 实测记录

| 检查项 | 结果 |
| --- | --- |
| 真实 6 小时任务：119.65°E–120.55°E、30.44°N–31.38°N | 使用完整默认静态资料。网关提交至服务就绪约 370.54 秒，工作进程 368.25 秒，其中积分 286.43 秒；使用 64 个逻辑 CPU 和一张 GPU |
| 产品和视图 | 37 个连续的 10 分钟时次，大小合计 80,349,512 字节，逐文件 SHA256 和 U/V 有效性通过；实际地图包按边界裁剪，100 m AGL 和 250–350 m 平均层均可解码并统计 1,225 个有效格点 |
| 取数 | 本机网关至服务器 SSH 已连接时，首次读取三个未缓存时次各约 0.96–1.02 秒；重复读取同一帧约 5 毫秒。未计公网与浏览器绘制时间 |
| 另一地点：114.56°E–117.99°E、38.54°N–41.22°N | 约 299.04 × 297.57 公里，校验了 24 小时驱动文件、两层网格和异地 HPBL 单时次补取；未执行该区域完整 24 小时积分 |
| 回归范围 | 前端 244 项、后端 97 项相关测试通过。后端覆盖输入、队列、隔离、逐帧结果、网关和原生时间模型。三种时长均核对了可用驱动；12/24 小时未做完整积分耗时测量。浏览器定位授权与交互由用户人工验收 |
