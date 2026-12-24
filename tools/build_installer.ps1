$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $root
$initText = Get-Content (Join-Path $root 'goldpulse\__init__.py') -Raw -Encoding UTF8
if ($initText -notmatch '__version__\s*=\s*"([^"]+)"') { throw 'Cannot read version' }
$version = $Matches[1]
$source = Join-Path $root "dist-portable-v$version\GoldPulse"
if (-not (Test-Path (Join-Path $source 'GoldPulse.exe'))) { throw "Portable build not found: $source" }
$candidates = @(
    (Get-Command ISCC.exe -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -ErrorAction SilentlyContinue),
    'C:\Program Files (x86)\Inno Setup 6\ISCC.exe',
    'C:\Program Files\Inno Setup 6\ISCC.exe',
    (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe')
) | Where-Object { $_ -and (Test-Path $_) }
if (-not $candidates) { throw 'ISCC.exe (Inno Setup 6) not found' }
$iscc = @($candidates)[0]
$output = Join-Path $root 'dist'
New-Item -ItemType Directory -Force -Path $output | Out-Null
& $iscc /DVersion=$version /DSourceDir=$source /DOutputDir=$output (Join-Path $root 'installer\GoldPulse.iss')
if ($LASTEXITCODE -ne 0) { throw 'Installer build failed' }
Get-Item (Join-Path $output "GoldPulse-Setup-v$version.exe") | Select-Object FullName, Length, LastWriteTime
