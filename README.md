# 御风智航 · 低空通航决策平台

平台使用 GFS 和 WRF 风场规划低空航线，评估沿途风速和水平风切变，推荐可用起飞时间，并支持飞行回放。

以下为 Windows 本机直连启动方式。从**仓库根目录**分别打开三个 PowerShell 窗口。首次安装依赖或使用已配置的服务器主算网关时，见[平台使用与运维指南](wind-risk-platform-flight-replay/PLATFORM_GUIDE.md)。

## 启动后端

```powershell
$env:BACKEND_PORT = "8001"
$env:BACKEND_RELOAD = "0"
.\wind-risk-platform-flight-replay\backend\start_backend.bat
```

## 启动前端

```powershell
$env:BACKEND_PORT = "8001"
.\wind-risk-platform-flight-replay\frontend\start_frontend.bat
```

浏览器打开 <http://127.0.0.1:5174/>。

## 启动临时公网访问

```powershell
$tunnel = if (Test-Path .\cloudflared\cloudflared-windows-amd64.exe) { '.\cloudflared\cloudflared-windows-amd64.exe' } else { 'cloudflared' }
& $tunnel tunnel --url http://127.0.0.1:5174 --http-host-header localhost:5174 --protocol http2 --no-autoupdate
```

打开终端打印的 `https://…trycloudflare.com` 地址。保持三个窗口运行，在隧道窗口按 `Ctrl+C` 可结束公网展示。
