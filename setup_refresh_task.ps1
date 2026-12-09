param(
    [string]$TaskName = "CTSV_HUST_Token_Refresh",
    [int]$IntervalHours = 8,
    [switch]$Remove
)

$ErrorActionPreference = "Stop"

if ($Remove) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Da go bo lich tu dong '$TaskName'." -ForegroundColor Yellow
    exit 0
}

$BotDir = $PSScriptRoot
$ScriptPath = Join-Path $BotDir "refresh_token.py"
if (-not (Test-Path $ScriptPath)) {
    throw "Khong tim thay $ScriptPath"
}

$Candidates = @(
    (Join-Path $BotDir ".venv\Scripts\pythonw.exe"),
    (Join-Path $BotDir "..\.venv\Scripts\pythonw.exe"),
    (Join-Path $BotDir ".venv\Scripts\python.exe"),
    (Join-Path $BotDir "..\.venv\Scripts\python.exe")
)

$PythonExe = $null
foreach ($c in $Candidates) {
    if (Test-Path $c) {
        $PythonExe = (Resolve-Path $c).Path
        break
    }
}
if (-not $PythonExe) {
    $cmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue
    if (-not $cmd) { $cmd = Get-Command python.exe -ErrorAction SilentlyContinue }
    if ($cmd) { $PythonExe = $cmd.Source }
}
if (-not $PythonExe) {
    throw "Khong tim thay Python (.venv hoac PATH)."
}

$Action = New-ScheduledTaskAction `
    -Execute $PythonExe `
    -Argument "`"$ScriptPath`"" `
    -WorkingDirectory $BotDir

$TriggerLogon = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$TriggerRepeat = New-ScheduledTaskTrigger `
    -Once `
    -At (Get-Date).AddMinutes(2) `
    -RepetitionInterval (New-TimeSpan -Hours $IntervalHours) `
    -RepetitionDuration (New-TimeSpan -Days 3650)

$Settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 5)

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger @($TriggerLogon, $TriggerRepeat) `
    -Settings $Settings `
    -Description "Tu dong gia han TokenBKNexus cua CTSV HUST (/dat-ve) va cap nhat len GitHub Secrets." `
    -Force | Out-Null

Write-Host "Da dang ky lich tu dong '$TaskName' thanh cong!" -ForegroundColor Green
Write-Host "  Python: $PythonExe"
Write-Host "  Lich chay: Khi dang nhap Windows + lap lai moi $IntervalHours gio."
Write-Host "  De go bo sau nay: .\setup_refresh_task.ps1 -Remove"
