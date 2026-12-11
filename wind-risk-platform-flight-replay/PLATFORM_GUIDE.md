# 平台使用与运维指南

日常手动启动命令见[新版平台 README](README.md)。以下命令均以 Windows PowerShell 的仓库根目录为起点。

## 首次安装

安装 Python 3.11 或更新版本以及 Node.js 22 LTS。在新版后端目录创建独立环境并安装依赖。前端启动脚本会在首次运行时调用 `npm ci`。

```powershell
python -m venv .\wind-risk-platform-flight-replay\backend\.venv
.\wind-risk-platform-flight-replay\backend\.venv\Scripts\python.exe -m pip install -r .\wind-risk-platform-flight-replay\backend\requirements.txt
```

网关和本机备用后端共用新版的 `backend/.venv`。在本机部署中，该目录是指向 `data/platform_runtime/v3-python` 的 Windows 目录联接，使服务可按现有权限读写共享风场和航线数据。清理运行目录时需保留联接的目标。全新安装按上述命令创建普通虚拟环境即可，无需安装旧版平台。

临时公网展示需要 Cloudflare 的 `cloudflared`。可用 `winget install --id Cloudflare.cloudflared --exact` 安装并重新打开 PowerShell，也可以将 Windows 可执行文件放在仓库根目录下的 `cloudflared\cloudflared-windows-amd64.exe`。公网地址由隧道进程分配，每次重新启动都可能变化。[Cloudflare 下载说明](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/downloads/)

## V3 登录与导航

启动 V3 前端后，可从本机入口或当前临时公网地址登录。初次启动默认生成 `admin` 账号和随机密码，凭据保存在启动前端的 Windows 用户目录 `%LOCALAPPDATA%\WindRiskPlatform\initial-login.txt`。登录后可将密码移入密码管理器并移除这份初始文件。也可以在启动前端的环境中通过 `PLATFORM_LOGIN_USERNAME` 和 `PLATFORM_LOGIN_PASSWORD` 配置自己的账号。会话有效期为 8 小时，重启前端服务后需重新登录。

工作台顶部依次提供风场预测可视化、指定时间规划航线、推荐最佳起飞时间和历史航线回放。右上角可打开参数配置和退出登录。地图风级说明在整个图例的上方，单击色阶可筛选，点击“全部”恢复所有风级。

风场预测可视化的右侧显示区域平均风速、最高格点风速、主要来向和达阈值格点占比，下方可展开风级分布。选择片区时统计定位框，省份和项目按定位后的地图视野统计。所有指标使用地图当前显示的风场帧及有效格点，最高格点风速是空间最大值。主要来向按平均风矢量计算。风速、来向和阵风的展示口径参考天气预报说明。[英国气象局](https://weather.metoffice.gov.uk/guides/what-does-this-forecast-mean) · [美国国家气象局](https://forecast.weather.gov/glossary.php?word=gust)

## 数据与页面操作

| 数据源 | 数据位置与时间含义 |
| --- | --- |
| GFS | 本机实时 GRIB2 通常位于仓库根目录的 `data/gfs_hourly_windcheck/`。平台每 30 分钟检查更新，地图可切换起报批次、预报时效与高度。 |
| WRF | 新版本机缓存为 `wind-risk-platform-flight-replay/data/wrf_platform_cache_10min/`，可用 `WRF_CACHE_DIR` 覆盖。d02 原生数据每 10 分钟一帧，48 小时完整批次共 289 帧。10:03 使用 10:00 帧，10:10 切换下一帧。 |

先选择风场来源、起报批次和离地高度。在“指定时间规划航线”中选择起终点、起飞时刻和策略后提交规划。算法按设定地速推算各位置的经过时间，并复核沿途风速、水平风切变和预报覆盖。坐标使用经度、纬度顺序，高度单位为米，风速和地速单位为 m/s。

A*、LPA* 和 WA-LPA* 在双向时空搜索期间交替尝试两类候选路线。一类按所选策略权衡里程和风况，另一类优先沿较短的可通行路径接近终点。两类候选均须通过全程验收，后续按用户所选策略比较路线。

指定时刻搜索期间，页面先显示任务阶段和搜索进展。首条路线通过全程复核后，地图开始绘制蓝色实线，每约 2 秒画出 10 分钟航程。后台继续比较候选，每当更优路线改变了路径，地图就清除旧线，从起点重新分段绘制。如果一次收到多条改进路线，地图按验收顺序显示各自的首段。最终路线画完后进入飞行回放。

首解的默认计算时间取决于最低航时，即起终点（或依次经过必经点）的直线距离除以设定地速。最低航时不超过一小时时分配 120 秒；超过一小时时按比例增加，向上取整到秒，最高 600 秒，并受整个任务剩余预算约束。排队时间单列。例如 108 km、10 m/s 的最低航时为 3 小时，首解预算为 360 秒。起点在起飞时刻已达到风速硬上限时可直接比较未来时刻。搜索超时或达到状态数上限只说明原时刻仍未确认；缺数据或内存不足会显示相应原因。未来方案由用户决定是否采用。

在“推荐最佳起飞时间”中绘制起点、必经航点和终点，按界面提示指定未来时间段。比较完成后，地图一次显示方案 1 的完整航线。点击其他方案可切换整条航线，飞行回放可手动启动。

选中固定航线后，可在右侧查看所选时刻的通航判断和未来可起飞区间。窗口长度表示可选择起飞时刻的范围，预计航时单独显示。点击风速曲线可定位对应航段，飞行回放可查看沿途的经过时间与风场。

需要保留结果时点击“保存航线”，从历史记录重新打开或导出。气象缓存、航线数据库、导出文件和本机凭据由部署环境管理。

## 本机直连与服务器主算

README 中的本机直连模式将前端 `5174` 的 API 请求发送到本机后端 `8001`。V3 前端代理要求先登录。运维可在工作站直接查询后端健康状态。

```powershell
(Invoke-RestMethod http://127.0.0.1:8001/api/health).status
```

已部署服务器主算并登记节点密钥的工作站使用另一条启动路径。打开两个 PowerShell 窗口，分别执行下面的命令。第一条启动本机备用后端和网关，第二条将前端指向网关。公网隧道仍指向前端 `5174`。

```powershell
.\wind-risk-platform-flight-replay\backend\scripts\start_platform_gateway.ps1 -StartLocal
```

```powershell
$env:BACKEND_PORT = "18080"
.\wind-risk-platform-flight-replay\frontend\start_frontend.bat
```

在此部署中，`/api/platform/status` 的 `active` 字段显示新规划的执行节点。服务器连续失联 18 秒且备用节点就绪后，新规划转本机。服务器上已有的规划允许重连 40 秒，期间优先恢复原任务。前端和临时隧道都运行在工作站上，公网展示期间工作站需保持在线。

切换风场、查询地图点位和播放风场帧时，网关优先读取本机的 WRF/GFS 数据。底图瓦片也由本机缓存和下载。航线规划、通航窗口计算仍使用规划节点。地图目录版本属于发布它的节点；跨节点规划或回放时，网关会核对所选批次、层位和风场文件指纹。地图帧响应头 `X-Weather-Node` 表明实际供图节点；页面顶部的“服务器计算／本机接管”表示新规划的执行位置。

服务器部署、隔离验收和回退流程见[服务器主算与本机接管](backend/SERVER_PRIMARY.md)。

## 更新前端与排查

- 拉取前端更新后，在原前端窗口按 `Ctrl+C`，再运行启动命令。脚本构建并启动生产预览；若锁文件有变化，先在前端目录执行 `npm ci`。
- 后端提示 `No module named uvicorn` 时，使用“首次安装”中的新版虚拟环境补装依赖。可通过 <http://127.0.0.1:8001/docs> 查看本机接口。
- 公网页面打不开时，先检查本机 `5174` 的登录页及后端 `8001/api/health`，再确认隧道窗口仍在运行，并使用该次启动时打印的地址。
