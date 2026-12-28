# 低空风场与无人机航线规划（单时刻版）

`master` 使用选定时刻的风场规划整条航线，支持 A*、LPA* 和 WA-LPA*。跨时刻规划请使用 `main`。

## 1. 配置环境（首次运行）

安装 Git、Python 3.13 和 Node.js 22（含 npm）。以下命令在 Windows PowerShell 中执行。已有新版平台时，请使用独立目录。

```powershell
git clone --branch master --single-branch https://github.com/yuyunhe1/pywrf.git pywrf-static
cd pywrf-static
py -3.13 -m venv .\wind-risk-platform\backend\.venv
.\wind-risk-platform\backend\.venv\Scripts\python.exe -m pip install -r .\wind-risk-platform\backend\requirements.txt
npm ci --prefix .\wind-risk-platform\frontend
```

## 2. 启动后端

在仓库根目录 `pywrf-static` 执行，保持终端打开：

```powershell
cd .\wind-risk-platform\backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

接口文档：<http://127.0.0.1:8000/docs>。

## 3. 启动前端

另开一个 PowerShell，在仓库根目录 `pywrf-static` 执行：

```powershell
cd .\wind-risk-platform\frontend
npm run dev -- --host 127.0.0.1 --port 5173 --strictPort
```

浏览器打开 <http://127.0.0.1:5173>。前端将 `/api` 请求转发到本机 8000 端口。停止时在两个终端分别按 `Ctrl+C`。

## 风场数据

仓库不含气象数据。首次使用 GFS 时，若没有当前可用预报，后端会尝试联网下载。也可将有效的 GRIB2 文件放入仓库根目录下的 `data/gfs_hourly_windcheck/`。使用 WRF 时，把小时版 `index.json` 和对应的 NPZ 文件按索引中的目录结构放入 `data/wrf_platform_cache/`。

## 项目结构

- `wind-risk-platform/backend/`：FastAPI 接口、风场读取、航线规划与风险评估。
- `wind-risk-platform/frontend/`：Vue 地图、规划面板和风场曲线。
- `download_gfs_hourly_70vars_realtime.py`：GFS 下载工具。
- [WRF 运行说明](WRF_USAGE_README.md)：需要自行生成 WRF 数据时参阅。
