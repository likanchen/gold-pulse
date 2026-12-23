# Run tests and build the verified portable GoldPulse folder + zip.
# Usage: powershell -ExecutionPolicy Bypass -File build.ps1
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root
$env:PYTHONIOENCODING = 'utf-8'

$initText = Get-Content (Join-Path $root 'goldpulse\__init__.py') -Raw -Encoding UTF8
if ($initText -notmatch '__version__\s*=\s*"([^"]+)"') { throw 'Cannot read version from goldpulse\__init__.py' }
$version = $Matches[1]
$portableRoot = Join-Path $root "dist-portable-v$version"
$portableApp = Join-Path $portableRoot 'GoldPulse'

$venvPy = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $venvPy)) {
    py -3 -m venv --system-site-packages .venv
    & $venvPy -m pip install --disable-pip-version-check -i https://pypi.tuna.tsinghua.edu.cn/simple pyinstaller
}

$env:QT_QPA_PLATFORM = 'offscreen'
& $venvPy -m unittest discover -s tests
if ($LASTEXITCODE -ne 0) { throw 'Unit tests failed; build stopped.' }
Remove-Item Env:QT_QPA_PLATFORM

$common = @(
    '--noconfirm', '--clean', '--log-level', 'WARN', '--windowed',
    '--name', 'GoldPulse', '--icon', (Join-Path $root 'assets\goldpulse.ico'),
    '--version-file', (Join-Path $root 'version_info.txt'), '--specpath', 'build_specs',
    '--add-data', ((Join-Path $root 'goldpulse\holidays.json') + ';goldpulse')
    '--exclude-module', 'tkinter', '--exclude-module', 'unittest',
    '--exclude-module', 'pydoc', '--exclude-module', 'idlelib',
    '--exclude-module', 'test', '--exclude-module', 'lib2to3'
)

Write-Host '==> Building portable folder ...'
& $venvPy -m PyInstaller @common --onedir --distpath $portableRoot --workpath build_onedir main.py
if ($LASTEXITCODE -ne 0) { throw 'Portable build failed' }
Copy-Item -LiteralPath (Join-Path $root 'README.md') -Destination (Join-Path $portableApp 'README.md') -Force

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
