# Permanently return the local preview to the previous build and port 8001.
# For ordinary VPN outages use automatic failover or -ForceLocal instead.
$ErrorActionPreference='Stop'
$backend=Split-Path $PSScriptRoot
$workspace=(Resolve-Path (Join-Path $backend '../..')).Path
$state=Join-Path $workspace 'data/platform_gateway'
$frontend=Join-Path (Split-Path $backend) 'frontend'
$prior=Get-Content -Encoding utf8 -Raw -LiteralPath (Join-Path $state 'previous-frontend.json')|ConvertFrom-Json
if(!(Test-Path -LiteralPath (Join-Path $frontend ".releases/$($prior.directory)/index.html"))) {throw '原前端构建缺失'}
$gate='http://127.0.0.1:18080/api/platform/status'
$health=Invoke-RestMethod -NoProxy -TimeoutSec 5 'http://127.0.0.1:8001/api/health'
if($health.status -ne 'ok'){throw '本机后端未就绪'}
$gatewayAvailable=$true
try {$status=Invoke-RestMethod -NoProxy -TimeoutSec 5 $gate}
catch {$gatewayAvailable=$false}
if($gatewayAvailable -and $status.active_jobs){throw '仍有规划正在运行，请在结束后执行完整回退'}
[IO.File]::WriteAllText((Join-Path $state 'force-local'),'rollback')
[IO.File]::WriteAllText((Join-Path $state 'freeze-history'),'rollback')
try {
    $ready=!$gatewayAvailable
    for($i=0;!$ready -and $i -lt 20;$i++){
        $s=Invoke-RestMethod -NoProxy -TimeoutSec 5 $gate
        if($s.active -eq 'local' -and !$s.history_busy){$ready=$true;break}
        Start-Sleep -Seconds 1
    }
    if(!$ready){throw '正在等待进行中的历史同步完成'}
    $backup=Join-Path $state ('rollback-'+(Get-Date -Format 'yyyyMMdd-HHmmss'))
    New-Item -ItemType Directory -Path $backup | Out-Null
    $py=Join-Path $workspace 'wind-risk-platform/backend/.venv/Scripts/python.exe'
    if (!(Test-Path -LiteralPath $py)) { $py=Join-Path $backend '.venv/Scripts/python.exe' }
    @'
import sqlite3,sys
from pathlib import Path
from contextlib import closing
db=Path(sys.argv[1]).resolve()
with closing(sqlite3.connect(db.as_uri()+"?mode=ro",uri=True)) as src, closing(sqlite3.connect(sys.argv[2])) as target:
    assert src.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
    src.backup(target)
'@ | & $py - (Join-Path $backend 'routes.sqlite3') (Join-Path $backup 'routes.sqlite3')
    if($LASTEXITCODE){throw '本机航线数据库备份失败'}
    Copy-Item -LiteralPath (Join-Path $backend 'data/exported_routes') -Destination $backup -Recurse
    & (Join-Path $PSScriptRoot 'stop_platform_process.ps1') -RootPid ([int](Get-Content (Join-Path $state 'frontend.pid')))
    & (Join-Path $PSScriptRoot 'stop_platform_process.ps1') -RootPid ([int](Get-Content (Join-Path $state 'gateway.pid')))
    $temp=Join-Path $frontend '.releases/restore-current.tmp'
    Copy-Item -LiteralPath (Join-Path $state 'previous-frontend.json') -Destination $temp
    [IO.File]::Replace($temp,(Join-Path $frontend '.releases/current.json'),(Join-Path $backup 'gateway-current.json'))
    $marker=Join-Path $state 'enabled'
    if(Test-Path $marker){Remove-Item -LiteralPath $marker}
    $headers=@{'X-Platform-Key'=[IO.File]::ReadAllText((Join-Path $state 'node.key')).Trim()}
    Invoke-RestMethod -NoProxy -Method Post -TimeoutSec 10 -Headers $headers 'http://127.0.0.1:8001/internal/platform/restore-local-downloads' | Out-Null
    [IO.File]::WriteAllText((Join-Path $state 'direct-mode'),'Reconcile local history before reenabling replication.')
    $env:BACKEND_PORT='8001'
    $p=Start-Process -FilePath (Get-Command node).Source -ArgumentList 'scripts/serveRelease.mjs' -WorkingDirectory $frontend -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $backup 'preview.log') -RedirectStandardError (Join-Path $backup 'preview.err.log')
    [IO.File]::WriteAllText((Join-Path $state 'frontend.pid'),[string]$p.Id)
    Write-Output "已恢复本机直连，备份位于 $backup"
} finally {
    $flag=Join-Path $state 'freeze-history'
    if(Test-Path $flag){Remove-Item -LiteralPath $flag}
}
