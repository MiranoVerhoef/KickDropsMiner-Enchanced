# Starts the built WinUI app on throwaway data for a while and fails if it exits
# or writes crash.log. The data has an account that was never checked with Kick
# (streak and level are null), the case that crashed 2.5.0 before release.
param(
    [string]$Exe = "winui/KickDropsMiner.WinUI/bin/x64/Release/net8.0-windows10.0.26100.0/win-x64/KickDropsMiner.WinUI.exe",
    [int]$Seconds = 45
)
$ErrorActionPreference = "Stop"
$temp = if ($env:RUNNER_TEMP) { $env:RUNNER_TEMP } else { [IO.Path]::GetTempPath() }
$data = Join-Path $temp "kdm-smoke"
Remove-Item $data -Recurse -Force -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force (Join-Path $data "cookies/accounts/ci") | Out-Null
@{
    accounts = @(@{ id = "ci"; name = "CI account" })
    items = @()
    auto_start = $false
    auto_claim_rewards = $false
    farm_reward_cases = $false
} | ConvertTo-Json -Depth 5 | ForEach-Object {
    # Without a byte-order mark: Python's json module refuses one.
    [IO.File]::WriteAllText((Join-Path $data "config.json"), $_, (New-Object Text.UTF8Encoding($false)))
}

$env:KDM_DATA_DIR = $data
$process = Start-Process -FilePath (Resolve-Path $Exe) -PassThru
Start-Sleep -Seconds $Seconds
$crashLog = Join-Path $data "crash.log"
$alive = -not $process.HasExited
# Stop the app and the backend it started (its child processes), nothing else.
Get-CimInstance Win32_Process -Filter "ParentProcessId=$($process.Id)" -ErrorAction SilentlyContinue |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
if ($alive) { Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue }
if (Test-Path $crashLog) { Get-Content $crashLog; throw "The app wrote crash.log" }
if (-not $alive) { throw "The app exited within $Seconds seconds (exit code $($process.ExitCode))" }
"App ran $Seconds seconds without crashing."
