<#
.SYNOPSIS
    Khoi chay PDF Document Manager Web UI (FastAPI 127.0.0.1 + React/Vite).
.DESCRIPTION
    Tuong thich Windows PowerShell 5.1. Giu nguyen desktop app (app.py / ui/) lam du phong.
    Mac dinh chay che do san xuat tren http://127.0.0.1:8765 (API + giao dien da build).
    Truyen -Dev de chay song song FastAPI (8765) va Vite HMR dev server (5173).
#>
param(
    [int]$ApiPort = 8765,
    [int]$WebPort = 5173,
    [switch]$Dev,
    [switch]$Rebuild,
    [switch]$NoBrowser
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = $PSScriptRoot
$WebUiSrc = Join-Path $ProjectRoot 'web-ui'
$DistIndex = Join-Path $WebUiSrc 'dist\index.html'
$IsVirtualDrive = $ProjectRoot -like 'G:\*'

# 1. Resolve Python interpreter (.venv first, then PATH)
$VenvPython = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
if (Test-Path -LiteralPath $VenvPython) {
    $PythonExe = $VenvPython
} else {
    $PyCmd = Get-Command python -ErrorAction SilentlyContinue
    if (-not $PyCmd) {
        throw 'Khong tim thay Python. Hay cai Python 3.11+ hoac chay setup_venv.ps1.'
    }
    $PythonExe = $PyCmd.Source
}

Write-Host "[1/3] Kiem tra FastAPI & Uvicorn tren: $PythonExe" -ForegroundColor Cyan
& $PythonExe -c "import fastapi, uvicorn" 2>$null
if ($LASTEXITCODE -ne 0) {
    throw 'Thieu fastapi hoac uvicorn. Hay cai dat: pip install fastapi uvicorn'
}

# 2. Prepare Web UI build or Dev directory (handling G:\ Google Drive virtual FS safely)
$EffectiveWebDir = $WebUiSrc
if ($IsVirtualDrive) {
    $LocalBuildDir = Join-Path $env:LOCALAPPDATA 'PDF_Document_Manager\web-ui-build'
    if ($Dev -or $Rebuild -or -not (Test-Path -LiteralPath $DistIndex)) {
        Write-Host "[2/3] Dang dong bo ma nguon web-ui sang o dia NTFS cuc bo ($LocalBuildDir)..." -ForegroundColor Cyan
        New-Item -ItemType Directory -Force -Path $LocalBuildDir | Out-Null
        robocopy $WebUiSrc $LocalBuildDir /E /XD node_modules dist .vite /NFL /NDL /NJH /NJS | Out-Null
        $EffectiveWebDir = $LocalBuildDir
    }
}

$NeedBuild = (-not $Dev) -and ($Rebuild -or -not (Test-Path -LiteralPath $DistIndex))
if ($NeedBuild) {
    Write-Host '[2/3] Dang cai dat thu vien va build React Web UI...' -ForegroundColor Cyan
    Push-Location -LiteralPath $EffectiveWebDir
    try {
        if (-not (Test-Path -LiteralPath 'node_modules')) {
            & npm.cmd install
            if ($LASTEXITCODE -ne 0) { throw 'npm install that bai.' }
        }
        & npm.cmd run build
        if ($LASTEXITCODE -ne 0) { throw 'npm run build that bai.' }
    } finally {
        Pop-Location
    }
    if ($IsVirtualDrive) {
        robocopy (Join-Path $EffectiveWebDir 'dist') (Join-Path $WebUiSrc 'dist') /MIR /NFL /NDL /NJH /NJS | Out-Null
    }
} else {
    Write-Host '[2/3] Giao dien Web UI da san sang.' -ForegroundColor Green
}

# 3. Launch FastAPI (and Vite dev server if -Dev)
$env:PDM_API_PORT = "$ApiPort"
$ApiUrl = "http://127.0.0.1:$ApiPort"
$UiUrl = if ($Dev) { "http://127.0.0.1:$WebPort" } else { $ApiUrl }

if ($Dev) {
    Push-Location -LiteralPath $EffectiveWebDir
    try {
        if (-not (Test-Path -LiteralPath 'node_modules')) {
            & npm.cmd install
            if ($LASTEXITCODE -ne 0) { throw 'npm install that bai.' }
        }
    } finally {
        Pop-Location
    }
    Write-Host "[3/3] Khoi chay FastAPI ($ApiUrl) va Vite Dev Server ($UiUrl)..." -ForegroundColor Cyan
    $ApiProc = Start-Process -FilePath $PythonExe -ArgumentList @('api_server.py') -WorkingDirectory $ProjectRoot -PassThru -NoNewWindow
    Start-Sleep -Seconds 2
    if (-not $NoBrowser) { Start-Process $UiUrl }
    try {
        Push-Location -LiteralPath $EffectiveWebDir
        & npm.cmd run dev -- --host 127.0.0.1 --port $WebPort
    } finally {
        Pop-Location
        if ($ApiProc -and -not $ApiProc.HasExited) {
            Stop-Process -Id $ApiProc.Id -Force -ErrorAction SilentlyContinue
        }
    }
} else {
    Write-Host "[3/3] Dang khoi chay PDF Document Manager Web UI tai $UiUrl (Nhan Ctrl+C de dung)..." -ForegroundColor Green
    if (-not $NoBrowser) {
        Start-Job -ScriptBlock {
            param($Url)
            Start-Sleep -Seconds 2
            Start-Process $Url
        } -ArgumentList $UiUrl | Out-Null
    }
    Push-Location -LiteralPath $ProjectRoot
    try {
        & $PythonExe api_server.py
    } finally {
        Pop-Location
    }
}
