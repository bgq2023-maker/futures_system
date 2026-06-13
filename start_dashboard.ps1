# 启动期货量化策略看板（请用此脚本，避免旧进程未退出）
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

$port = 8766
$conn = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if ($conn) {
    $pid = $conn.OwningProcess
    Write-Host "端口 $port 已被 PID $pid 占用，正在结束旧进程..."
    Stop-Process -Id $pid -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 1
}

Write-Host "启动看板: http://127.0.0.1:$port/"
python dashboard\server.py --host 127.0.0.1 --port $port
