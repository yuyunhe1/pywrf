param([switch]$Trial, [switch]$StartLocal, [switch]$ForceLocal, [switch]$Auto, [switch]$StartFrontend)
$ErrorActionPreference = 'Stop'
$backend = Split-Path $PSScriptRoot
$workspace = (Resolve-Path (Join-Path $backend '../..')).Path
$state = Join-Path $workspace 'data/platform_gateway'
if ($Trial) { $state = Join-Path $state 'acceptance' }
if (!(Test-Path (Join-Path $state 'node.key'))) { throw '请先部署相应服务器节点并登记密钥' }
$env:PLATFORM_STATE_DIR = $state
$env:PLATFORM_NODE_TOKEN = [IO.File]::ReadAllText((Join-Path $state 'node.key')).Trim()
$env:PLATFORM_CLUSTER = if ($Trial) {'acceptance'} else {'primary'}
$localPort = if ($Trial) {18082} else {8001}
$gatewayPort = if ($Trial) {18084} else {18080}
$env:PLATFORM_REMOTE_PORT = if ($Trial) {'18083'} else {'18081'}
$env:PLATFORM_FORWARD_PORT = if ($Trial) {'18085'} else {'18081'}
$env:PLATFORM_SERVER_URL = "http://127.0.0.1:$env:PLATFORM_FORWARD_PORT"
$env:PLATFORM_LOCAL_URL = "http://127.0.0.1:$localPort"
$env:PLATFORM_MANAGE_SSH = '1'
if (!$Trial -and !$env:FORECAST_CACHE_CLEANUP) { $env:FORECAST_CACHE_CLEANUP='1' }
if (!$Trial -and !$env:FORECAST_DISK_RESERVE_GIB) { $env:FORECAST_DISK_RESERVE_GIB='10' }
if (!$Trial) {$env:PLATFORM_GFS_MIRROR=Join-Path $state 'gfs-hourly-mirror'}
elseif (Test-Path Env:PLATFORM_GFS_MIRROR) {Remove-Item Env:PLATFORM_GFS_MIRROR}
$flag = Join-Path $state 'force-local'
if ($ForceLocal) { [IO.File]::WriteAllText($flag,'local'); return }
if ($Auto) { if (Test-Path $flag) { Remove-Item -LiteralPath $flag }; return }
if (Test-Path (Join-Path $state 'direct-mode')) {throw '当前为本机直连模式，请先核对两端历史记录后再恢复主算入口'}
if(!$Trial -and !$StartFrontend -and !$StartLocal) { $StartFrontend=$true; $StartLocal=$true }
$python = Join-Path $backend '.venv/Scripts/python.exe'
if (!(Test-Path -LiteralPath $python -PathType Leaf)) { throw '缺少 V3 后端 Python 环境，请先按 PLATFORM_GUIDE.md 安装依赖。' }
$env:OPENBLAS_NUM_THREADS = '1'
$env:OMP_NUM_THREADS = '1'
$env:MKL_NUM_THREADS = '1'
$env:PYTHONIOENCODING='utf-8'
$env:PYTHONPATH = Join-Path $workspace 'data/route_gpu_env'
$session = Get-Date -Format 'yyyyMMdd-HHmmss'
function Listening($port) {
    $connection = [Net.Sockets.TcpClient]::new()
    try { $connection.Connect('127.0.0.1',[int]$port); return $true } catch {return $false} finally {$connection.Dispose()}
}
function Launch($name,$exe,$arguments,$cwd) {
    $proc=Start-Process -FilePath $exe -ArgumentList $arguments -WorkingDirectory $cwd -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $state "$name-$session.log") -RedirectStandardError (Join-Path $state "$name-$session.err.log")
    Write-Output "$name PID $($proc.Id)"
    [IO.File]::WriteAllText((Join-Path $state "$name.pid"),[string]$proc.Id)
}
if ($StartLocal -and !(Listening $localPort)) {
    $env:PLATFORM_NODE_ROLE='local'
    $env:GFS_AUTO_DOWNLOAD='0'
    $env:BACKEND_RELOAD='0'
    $env:BACKEND_PORT=[string]$localPort
    $env:BACKEND_PYTHON_OVERRIDE=$python
    $env:WRF_CACHE_DIR=Join-Path $workspace 'wind-risk-platform-flight-replay/data/wrf_platform_cache_10min'
    if ($Trial) {
        $env:ROUTE_DB_PATH=Join-Path $state 'routes.sqlite3'
        $env:ROUTE_EXPORT_DIR=Join-Path $state 'exports'
        $env:WRF_CACHE_SYNC_ON_STARTUP='0'
        $env:WRF_CACHE_AUTO_SYNC_INDEX='0'
        $env:GFS_AUTO_DOWNLOAD='0'
    } else {
        $env:ROUTE_DB_PATH=Join-Path $backend 'routes.sqlite3'
        $env:ROUTE_EXPORT_DIR=Join-Path $backend 'data/exported_routes'
        $env:WRF_CACHE_SYNC_ON_STARTUP='1'
        $env:WRF_CACHE_AUTO_SYNC_INDEX='1'
    }
    Launch 'backend' 'cmd.exe' @('/d','/c',('"' + (Join-Path $backend 'start_backend.bat') + '"')) $backend
}
if (!(Listening $gatewayPort)) {
    Launch 'gateway' $python @('-m','uvicorn','gateway.service:app','--host','127.0.0.1','--port',$gatewayPort) $backend
}
if (!$Trial -and ($StartLocal -or $StartFrontend) -and !(Listening 18088)) {
    $env:WRF_CACHE_DIR=Join-Path $workspace 'wind-risk-platform-flight-replay/data/wrf_platform_cache_10min'
    $env:GFS_AUTO_DOWNLOAD='0'
    $env:WRF_CACHE_SYNC_ON_STARTUP='0'
    $env:WRF_CACHE_AUTO_SYNC_INDEX='0'
    $env:FORECAST_CACHE_CLEANUP='0'
    Launch 'frame-planner' $python @('-m','uvicorn','app.frame_planning:app','--host','127.0.0.1','--port','18088','--no-access-log') $backend
}
if ($StartFrontend -and !$Trial -and !(Listening 5174)) {
    $front=Join-Path (Split-Path $backend) 'frontend'
    $env:FRAME_PLANNER_PORT='18088'
    $env:BACKEND_PORT=[string]$gatewayPort
    Launch 'frontend' (Get-Command node).Source @('scripts/serveRelease.mjs') $front
}
