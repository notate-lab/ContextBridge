# 自動実行タスクの解除。
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$cfg = Get-Content -Raw -Encoding UTF8 (Join-Path $root "config.json") | ConvertFrom-Json
$taskName = "$($cfg.system_name) AutoIngest"

if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
    Write-Host "解除しました: $taskName"
} else {
    Write-Host "登録されていません: $taskName"
}
