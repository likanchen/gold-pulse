# Run tests and build the verified portable GoldPulse folder + zip.
# Usage: powershell -ExecutionPolicy Bypass -File build.ps1
param([switch]$UseCurrentPython)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root
$env:PYTHONIOENCODING = 'utf-8'

$initText = Get-Content (Join-Path $root 'goldpulse\__init__.py') -Raw -Encoding UTF8
if ($initText -notmatch '__version__\s*=\s*"([^"]+)"') { throw 'Cannot read version from goldpulse\__init__.py' }
$version = $Matches[1]
$portableRoot = Join-Path $root "dist-portable-v$version"
$portableApp = Join-Path $portableRoot 'GoldPulse'

if ($UseCurrentPython) {
    $python = (Get-Command python -ErrorAction SilentlyContinue).Source
    if (-not $python) { throw 'UseCurrentPython 需要 PATH 中的 python' }
} else {
    $venvPy = Join-Path $root '.venv\Scripts\python.exe'
    if (-not (Test-Path $venvPy)) {
        py -3 -m venv --system-site-packages .venv
    }
    & $venvPy -m pip install --disable-pip-version-check -r requirements-dev.txt
    if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed' }
    $python = $venvPy
}

& $python (Join-Path $root 'tools\sync_version.py')
if ($LASTEXITCODE -ne 0) { throw 'Version sync failed' }

$env:QT_QPA_PLATFORM = 'offscreen'
& $python -m unittest discover -s tests
if ($LASTEXITCODE -ne 0) { throw 'Unit tests failed; build stopped.' }
Remove-Item Env:QT_QPA_PLATFORM

$common = @(
    '--noconfirm', '--clean', '--log-level', 'WARN', '--windowed',
    '--name', 'GoldPulse', '--icon', (Join-Path $root 'assets\goldpulse.ico'),
    '--version-file', (Join-Path $root 'version_info.txt'), '--specpath', 'build_specs',
    '--add-data', ((Join-Path $root 'goldpulse\holidays.json') + ';goldpulse'),
    '--add-data', ((Join-Path $root 'goldpulse\market_calendars') + ';goldpulse\market_calendars'),
    '--add-data', ((Join-Path $root 'goldpulse\update_public_key.json') + ';goldpulse'),
    '--exclude-module', 'tkinter', '--exclude-module', 'unittest',
    '--exclude-module', 'pydoc', '--exclude-module', 'idlelib',
    '--exclude-module', 'test', '--exclude-module', 'lib2to3',
    '--exclude-module', 'PySide6.QtQml', '--exclude-module', 'PySide6.QtQuick',
    '--exclude-module', 'PySide6.QtPdf', '--exclude-module', 'PySide6.QtVirtualKeyboard'
)

Write-Host '==> Building portable folder ...'
& $python -m PyInstaller @common --onedir --distpath $portableRoot --workpath build_onedir main.py
if ($LASTEXITCODE -ne 0) { throw 'Portable build failed' }
Copy-Item -LiteralPath (Join-Path $root 'README.md') -Destination (Join-Path $portableApp 'README.md') -Force

Write-Host '==> Trimming unused Qt modules/translations ...'
$pysideDir = Join-Path $portableApp '_internal\PySide6'
if (Test-Path $pysideDir) {
    $trim = @('Qt6Pdf.dll', 'Qt6Quick.dll', 'Qt6Qml.dll', 'Qt6QmlModels.dll', 'Qt6VirtualKeyboard.dll')
    Get-ChildItem -LiteralPath $pysideDir -Recurse -File -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -in $trim } | Remove-Item -Force
    $translations = Join-Path $pysideDir 'translations'
    if (Test-Path $translations) {
        Get-ChildItem -LiteralPath $translations -File -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -notin @('qtbase_zh_CN.qm', 'qt_zh_CN.qm') } | Remove-Item -Force
    }
}

Write-Host '==> Building update helper ...'
$cscCandidates = @(
    (Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'),
    (Join-Path $env:WINDIR 'Microsoft.NET\Framework\v4.0.30319\csc.exe')
)
$csc = $cscCandidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if (-not $csc) { throw 'Cannot find csc.exe from .NET Framework to build update_helper.exe' }
$helperExe = Join-Path $portableApp 'update_helper.exe'
& $csc /nologo /target:winexe /optimize+ "/out:$helperExe" (Join-Path $root 'tools\UpdateHelper.cs')
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $helperExe)) {
    throw 'Update helper build failed'
}

Write-Host '==> Running packaged self-test ...'
$selftestHome = Join-Path $root '.selftest-build'
$selftestReport = Join-Path $root 'selftest_build.txt'
Remove-Item -LiteralPath $selftestHome -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath $selftestReport -Force -ErrorAction SilentlyContinue
$env:GOLDPULSE_HOME = $selftestHome
$env:GOLDPULSE_SELFTEST_LOG = $selftestReport
$env:QT_QPA_PLATFORM = 'offscreen'
& $python (Join-Path $root 'tools\run_selftest.py') (Join-Path $portableApp 'GoldPulse.exe') $selftestReport
$selftestExit = $LASTEXITCODE
Remove-Item Env:GOLDPULSE_HOME -ErrorAction SilentlyContinue
Remove-Item Env:GOLDPULSE_SELFTEST_LOG -ErrorAction SilentlyContinue
Remove-Item Env:QT_QPA_PLATFORM -ErrorAction SilentlyContinue
if ($selftestExit -ne 0 -or -not (Test-Path $selftestReport) -or -not ((Get-Content -LiteralPath $selftestReport -Raw -Encoding UTF8) -match 'SELFTEST OK')) {
    throw 'Packaged self-test failed'
}
Remove-Item -LiteralPath $selftestHome -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath $selftestReport -Force -ErrorAction SilentlyContinue

Write-Host '==> Packing portable zip ...'
New-Item -ItemType Directory -Force -Path (Join-Path $root 'dist') | Out-Null
$zip = Join-Path $root "dist\GoldPulse-portable-v$version.zip"
if (Test-Path $zip) { Remove-Item $zip -Force }
Compress-Archive -Path $portableApp -DestinationPath $zip -CompressionLevel Optimal
$zipHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $zip).Hash.ToLowerInvariant()
$sums = Join-Path $root 'dist\SHA256SUMS.txt'
Set-Content -LiteralPath $sums -Value ("$zipHash  " + (Split-Path -Leaf $zip)) -Encoding ASCII

Write-Host 'Build complete:'
Get-Item (Join-Path $portableApp 'GoldPulse.exe'), $zip, $sums |
    Select-Object FullName, Length, LastWriteTime | Format-Table -AutoSize
