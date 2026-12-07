param([Parameter(Mandatory)][int]$RootPid)
$ErrorActionPreference='Stop'
$processes=Get-CimInstance Win32_Process
$parent=$processes | Where-Object ProcessId -eq $RootPid
if (!$parent) {return}
if ($parent.CommandLine -notmatch 'start_backend\.bat|gateway\.service:app|scripts[/\\]serveRelease\.mjs|start_frontend\.bat|npm-cli\.js.*serve:release') {throw "进程 $RootPid 并非平台启动器"}
$ids=@($RootPid)
for($depth=0;$depth -lt 10;$depth++) {
    $more=@($processes | Where-Object {$_.ParentProcessId -in $ids -and $_.ProcessId -notin $ids} | Select-Object -ExpandProperty ProcessId)
    if(!$more){break}
    $ids+=$more
}
$base=Split-Path $PSScriptRoot
$py=Join-Path (Resolve-Path (Join-Path $base '../..')).Path 'wind-risk-platform/backend/.venv/Scripts/python.exe'
if (!(Test-Path -LiteralPath $py)) { $py=Join-Path $base '.venv/Scripts/python.exe' }
@'
import ctypes, os, sys, time
from ctypes import wintypes
k=ctypes.WinDLL("kernel32",use_last_error=True)
ids=set(map(int,sys.argv[1:]))
k.FreeConsole()
if not k.AttachConsole(int(sys.argv[1])): raise ctypes.WinError(ctypes.get_last_error())
try:
    rows=(wintypes.DWORD*128)()
    n=k.GetConsoleProcessList(rows,128)
    if not 0<n<=128 or not set(rows[:n])<=ids|{os.getpid()} or int(sys.argv[1]) not in rows[:n]:
        raise RuntimeError("console has unrelated processes")
    if not k.SetConsoleCtrlHandler(None,True) or not k.GenerateConsoleCtrlEvent(0,0):
        raise ctypes.WinError(ctypes.get_last_error())
    time.sleep(.45)
finally:k.FreeConsole()
'@ | & $py - @ids
if($LASTEXITCODE){throw "平台进程未收到退出通知"}
$until=[datetime]::UtcNow.AddSeconds(20)
while([datetime]::UtcNow -lt $until) {
    $alive=@(Get-Process -Id $ids -ErrorAction SilentlyContinue | Where-Object {$_.Id -ne $RootPid -and $_.ProcessName -notin @('cmd','conhost')})
    if(!$alive){break}
    Start-Sleep -Milliseconds 200
}
if(!$alive -and $parent.Name -eq 'cmd.exe') {
    $shell=Get-CimInstance Win32_Process -Filter "ProcessId=$RootPid"
    if($shell -and $shell.CreationDate -eq $parent.CreationDate) {Stop-Process -Id $RootPid}
}
