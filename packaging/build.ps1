# Builds the Jarvis app and its installer.
#   powershell -ExecutionPolicy Bypass -File packaging\build.ps1
# Result: packaging\output\JarvisSetup.exe  (give this one file to anyone)
# To publish an update everyone gets automatically, use packaging\release.ps1 instead.
# Needs: the project's .venv (setup.ps1) and Inno Setup 6 (winget install JRSoftware.InnoSetup).
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root

$py = ".venv\Scripts\python.exe"
$version = (& $py -c "import jarvis; print(jarvis.__version__)").Trim()
$parts = ($version.Split(".") + @("0", "0", "0", "0"))[0..3] -join ", "

# Stamp the version into Jarvis.exe's file properties.
$vt = Join-Path $root "packaging\version.txt"
$stamped = ([IO.File]::ReadAllText($vt)) `
    -replace "filevers=\([^)]*\)", "filevers=($parts)" `
    -replace "prodvers=\([^)]*\)", "prodvers=($parts)" `
    -replace "'(FileVersion|ProductVersion)', '[^']*'", "'`$1', '$version'"
[IO.File]::WriteAllText($vt, $stamped, (New-Object Text.UTF8Encoding $false))

& $py -m pip install "pyinstaller>=6.22" --quiet

Write-Host "Building Jarvis.exe $version..."
& ".venv\Scripts\pyinstaller.exe" packaging\jarvis.spec --noconfirm `
    --distpath packaging\dist --workpath packaging\build
if ($LASTEXITCODE) { throw "PyInstaller failed" }

$iscc = @("$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
          "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw "Inno Setup 6 not found. Install it: winget install JRSoftware.InnoSetup" }

Write-Host "Building the installer..."
& $iscc /Q "/DAppVersion=$version" packaging\installer.iss
if ($LASTEXITCODE) { throw "Inno Setup failed" }
$out = Get-Item packaging\output\JarvisSetup.exe
Write-Host ("Done: {0} ({1:N0} MB), version {2}" -f $out.FullName, ($out.Length / 1MB), $version)
