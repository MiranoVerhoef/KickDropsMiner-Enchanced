<#
.SYNOPSIS
  Builds the Kick Drop Miner installer: Python backend (PyInstaller), WinUI app and Inno Setup package.

.EXAMPLE
  ./scripts/build-release.ps1 -Version 2.2.0
  Output: build/release/KickDropsMiner_v2.2.0_Setup.exe
#>
param(
    [Parameter(Mandatory = $true)][string]$Version,
    [string]$Python = "python",
    [string]$Iscc = ""
)

$ErrorActionPreference = "Stop"
$root = Resolve-Path (Join-Path $PSScriptRoot "..")
Set-Location $root

$build = Join-Path $root "build"
$stage = Join-Path $build "release/KickDropsMiner_v$Version"
if (Test-Path $stage) { Remove-Item $stage -Recurse -Force }
New-Item -ItemType Directory -Force -Path $stage | Out-Null

Write-Host "== Backend (PyInstaller)"
& $Python -m PyInstaller --noconfirm --clean --onedir --console `
    --name kdm-backend `
    --distpath (Join-Path $build "backend") `
    --workpath (Join-Path $build "pyi") `
    --specpath (Join-Path $build "pyi") `
    --hidden-import browser_cookie3 `
    winui_bridge.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

Write-Host "== WinUI app"
dotnet publish winui/KickDropsMiner.WinUI/KickDropsMiner.WinUI.csproj `
    -c Release -r win-x64 -p:Platform=x64 --self-contained true `
    -p:Version=$Version -o (Join-Path $build "app")
if ($LASTEXITCODE -ne 0) { throw "dotnet publish failed" }

Write-Host "== Stage"
Copy-Item -Path (Join-Path $build "app/*") -Destination $stage -Recurse -Force
Copy-Item -Path (Join-Path $build "backend/kdm-backend") -Destination (Join-Path $stage "backend") -Recurse -Force

if (-not (Test-Path (Join-Path $stage "KickDropsMiner.WinUI.exe"))) { throw "WinUI exe missing from stage" }
if (-not (Test-Path (Join-Path $stage "backend/kdm-backend.exe"))) { throw "Backend exe missing from stage" }

Write-Host "== Installer"
if (-not $Iscc) {
    $candidates = @(
        (Get-Command iscc -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -First 1),
        "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "$env:ProgramFiles\Inno Setup 6\ISCC.exe"
    ) | Where-Object { $_ -and (Test-Path $_) }
    $Iscc = $candidates | Select-Object -First 1
}
if (-not $Iscc) { throw "Inno Setup (ISCC.exe) not found" }

& $Iscc "/DMyAppVersion=$Version" "/DSourceDir=$stage" (Join-Path $root "installer/KickDropsMiner.iss")
if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed" }

$setup = Join-Path $build "release/KickDropsMiner_v${Version}_Setup.exe"
if (-not (Test-Path $setup)) { throw "Installer not produced" }
Write-Host "Built $setup"
