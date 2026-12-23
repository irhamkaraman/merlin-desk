param(
    [switch]$UseTaskScheduler,
    [switch]$DirectPythonw,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$VbsPath = Join-Path $PSScriptRoot "launch_merlin.vbs"
$PythonwPath = Join-Path $RepoRoot ".venv\Scripts\pythonw.exe"
$AppName = "MerlinDesk"
$RunKeyPath = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"

if (-not (Test-Path $PythonwPath)) {
    Write-Error "pythonw.exe tidak ditemukan di $PythonwPath. Pastikan .venv sudah dibuat."
}

if ($UseTaskScheduler) {
    $Action = New-ScheduledTaskAction -Execute $PythonwPath -Argument "-m src.main" -WorkingDirectory $RepoRoot
    $Trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
    $Settings = New-ScheduledTaskSettingsSet `
        -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries `
        -StartWhenAvailable `
        -RestartCount 3 `
        -RestartInterval (New-TimeSpan -Minutes 1) `
        -ExecutionTimeLimit (New-TimeSpan -Hours 0)

    if ($DryRun) {
        Write-Host "[DRY-RUN] Register-ScheduledTask -TaskName '$AppName' -> $PythonwPath -m src.main (cwd=$RepoRoot)"
        exit 0
    }

    Register-ScheduledTask -TaskName $AppName -Action $Action -Trigger $Trigger -Settings $Settings -Force | Out-Null
    Write-Host "OK: Task Scheduler '$AppName' terdaftar (AtLogOn + auto-restart on failure)."
    Write-Host "WorkingDirectory: $RepoRoot"
    exit 0
}

$Command = if ($DirectPythonw) { "`"$PythonwPath`" -m src.main" } else { "wscript.exe `"$VbsPath`"" }

if ($DryRun) {
    Write-Host "[DRY-RUN] Set-ItemProperty -Path '$RunKeyPath' -Name '$AppName' -Value '$Command'"
    exit 0
}

Set-ItemProperty -Path $RunKeyPath -Name $AppName -Value $Command
Write-Host "OK: Auto-Start terdaftar di HKCU\Software\Microsoft\Windows\CurrentVersion\Run"
Write-Host "  Name : $AppName"
Write-Host "  Value: $Command"
Write-Host "Cek di Task Manager -> Startup apps."
