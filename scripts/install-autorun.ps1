# 自動実行タスクの登録。管理者権限は不要。
# 使い方: powershell -ExecutionPolicy Bypass -File scripts\install-autorun.ps1 [-IntervalMinutes 30]
param([int]$IntervalMinutes = 30)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$cfg = Get-Content -Raw -Encoding UTF8 (Join-Path $root "config.json") | ConvertFrom-Json
$taskName = "$($cfg.system_name) AutoIngest"

$py = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not $py) {
    $p = (Get-Command python.exe -ErrorAction Stop).Source
    $cand = Join-Path (Split-Path -Parent $p) "pythonw.exe"
    if (Test-Path $cand) { $py = $cand } else { $py = $p }
}

$bridge = Join-Path $root "bridgectl.py"
$action = New-ScheduledTaskAction -Execute $py -Argument "`"$bridge`" auto" -WorkingDirectory $root
$t1 = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$t2 = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes $IntervalMinutes)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -Hidden -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 1)
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $taskName -Action $action -Trigger @($t1, $t2) `
    -Settings $settings -Principal $principal -Force | Out-Null

Write-Host "登録しました: $taskName（$IntervalMinutes 分ごと + ログオン時）"
Write-Host "実行: $py"
Write-Host "状態: Get-ScheduledTaskInfo -TaskName `"$taskName`""
