param(
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$AppName = "MerlinDesk"
$RunKeyPath = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"

if ($DryRun) {
    Write-Host "[DRY-RUN] Remove-ItemProperty '$RunKeyPath' '$AppName' (if exists)"
    Write-Host "[DRY-RUN] Unregister-ScheduledTask '$AppName' (if exists)"
    exit 0
}

if (Get-ItemProperty -Path $RunKeyPath -Name $AppName -ErrorAction SilentlyContinue) {
    Remove-ItemProperty -Path $RunKeyPath -Name $AppName
    Write-Host "OK: Entry Registry '$AppName' dihapus."
} else {
    Write-Host "Info: Entry Registry '$AppName' tidak ditemukan."
}

if (Get-ScheduledTask -TaskName $AppName -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $AppName -Confirm:$false
    Write-Host "OK: Task Scheduler '$AppName' dihapus."
} else {
    Write-Host "Info: Task Scheduler '$AppName' tidak ditemukan."
}
