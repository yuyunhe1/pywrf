# 平台使用与运维指南

日常手动启动命令见[新版平台 README](README.md)。以下命令均以 Windows PowerShell 的仓库根目录为起点。

## 首次安装

安装 Python 3.11 或更新版本以及 Node.js 22 LTS。在新版后端目录创建独立环境并安装依赖。前端启动脚本会在首次运行时调用 `npm ci`。

```powershell
python -m venv .\wind-risk-platform-flight-replay\backend\.venv
.\wind-risk-platform-flight-replay\backend\.venv\Scripts\python.exe -m pip install -r .\wind-risk-platform-flight-replay\backend\requirements.txt
```

临时公网展示需要 Cloudflare 的 `cloudflared`。可用 `winget install --id Cloudflare.cloudflared --exact` 安装并重新打开 PowerShell，也可以将 Windows 可执行文件放在仓库根目录下的 `cloudflared\cloudflared-windows-amd64.exe`。公网地址由隧道进程分配，每次重新启动都可能变化。[Cloudflare 下载说明](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/downloads/)

## 数据与页面操作

| 数据源 | 数据位置与时间含义 |
| --- | --- |
| GFS | 本机实时 GRIB2 通常位于仓库根目录的 `data/gfs_hourly_windcheck/`。平台每 30 分钟检查更新，地图可切换起报批次、预报时效与高度。 |
| WRF | 新版本机缓存为 `wind-risk-platform-flight-replay/data/wrf_platform_cache_10min/`，可用 `WRF_CACHE_DIR` 覆盖。d02 原生数据每 10 分钟一帧，48 小时完整批次共 289 帧。10:03 使用 10:00 帧，10:10 切换下一帧。 |

先选择风场来源、起报批次和离地高度。在“指定时间规划航线”中选择起终点、起飞时刻和策略后提交规划。算法按设定地速推算各位置的经过时间，并复核沿途风速、水平风切变和预报覆盖。坐标使用经度、纬度顺序，高度单位为米，风速和地速单位为 m/s。

在“推荐最佳起飞时间”中绘制起点、必经航点和终点，按界面提示指定未来时间段。选中固定航线后，可在右侧查看所选时刻的通航判断和未来可起飞区间。窗口长度表示可选择起飞时刻的范围，预计航时单独显示。点击风速曲线可定位对应航段，飞行回放可查看沿途的经过时间与风场。

需要保留结果时点击“保存航线”，从历史记录重新打开或导出。气象缓存、航线数据库、导出文件和本机凭据由部署环境管理。

## 本机直连与服务器主算

README 中的本机直连模式将前端 `5174` 的 API 请求发送到本机后端 `8001`。通过前端地址检查代理和后端是否连通。

```powershell
(Invoke-RestMethod http://127.0.0.1:5174/api/health).status
```

已部署服务器主算并登记节点密钥的工作站使用另一条启动路径。打开两个 PowerShell 窗口，分别执行下面的命令。第一条启动本机备用后端和网关，第二条将前端指向网关。公网隧道仍指向前端 `5174`。

```powershell
.\wind-risk-platform-flight-replay\backend\scripts\start_platform_gateway.ps1 -StartLocal
```

```powershell
$env:BACKEND_PORT = "18080"
.\wind-risk-platform-flight-replay\frontend\start_frontend.bat
```

在此部署中，`/api/platform/status` 的 `active` 字段显示当前主算节点。VPN 断开后，本机备用节点可使用已缓存的批次。前端和临时隧道都运行在工作站上，公网展示期间工作站需保持在线。

## 更新前端与排查

- 拉取前端更新后，在原前端窗口按 `Ctrl+C`，再运行启动命令。脚本构建并启动生产预览；若锁文件有变化，先在前端目录执行 `npm ci`。
- 后端提示 `No module named uvicorn` 时，使用“首次安装”中的新版虚拟环境补装依赖。可通过 <http://127.0.0.1:8001/docs> 查看本机接口。
- 公网页面打不开时，先检查本机 `5174` 及其 `/api/health`，再确认隧道窗口仍在运行，并使用该次启动时打印的地址。
