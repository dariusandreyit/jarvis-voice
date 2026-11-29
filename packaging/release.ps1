# Publishes a new version. Every installed Jarvis (yours, your friends') picks it up
# by himself within a few hours and installs it when nobody's using him.
#
#   powershell -ExecutionPolicy Bypass -File packaging\release.ps1 -Notes "What changed"
#
# Bumps the last number of the version (1.0.3 -> 1.0.4) unless you pass -Version.
# Builds, commits, tags, pushes, and uploads JarvisSetup.exe as a GitHub release.
# Uses your GitHub login from Git (Git Credential Manager); no extra tools needed.
param(
    [string]$Version = "",
    [string]$Notes = "Improvements and fixes.",
    [switch]$PublishOnly   # the build and tag are done; only create the GitHub release
)
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root
$py = ".venv\Scripts\python.exe"

function Get-GitHubToken {
    # Ask Git's credential manager for the saved GitHub login. The request goes in through
    # a plain file: piping it from PowerShell adds an invisible byte-order mark, and git then
    # misses the first line ("missing protocol field").
    $req = Join-Path $env:TEMP "jarvis-cred-req.txt"
    [IO.File]::WriteAllBytes($req, [Text.Encoding]::ASCII.GetBytes("protocol=https`nhost=github.com`n`n"))
    $out = cmd /c "git credential fill < `"$req`""
    Remove-Item $req
    $line = $out | Where-Object { "$_" -like "password=*" } | Select-Object -First 1
    return ("$line" -replace "^password=", "").Trim()
}

if ($PublishOnly) {
    $Version = (& $py -c "import jarvis; print(jarvis.__version__)").Trim()
} else {
if (git status --porcelain) { throw "Commit or stash your changes first (git status shows uncommitted work)." }
if ((git rev-parse --abbrev-ref HEAD) -ne "main") { throw "Releases are made from the main branch." }
git pull --ff-only --quiet

$current = (& $py -c "import jarvis; print(jarvis.__version__)").Trim()
if (-not $Version) {
    $p = $current.Split(".") | ForEach-Object { [int]$_ }
    $p[-1] += 1
    $Version = $p -join "."
}
Write-Host "Releasing $current -> $Version"

# 1. Version number in the code (the app compares it with GitHub's latest release).
$init = "jarvis\__init__.py"
$initPath = Join-Path $root $init
$code = ([IO.File]::ReadAllText($initPath)) -replace '__version__ = "[^"]*"', "__version__ = `"$Version`""
[IO.File]::WriteAllText($initPath, $code, (New-Object Text.UTF8Encoding $false))

# 2. Tests, then build.
& $py -m pytest -q
if ($LASTEXITCODE) { git checkout -- $init; throw "Tests failed; nothing released." }
& powershell -ExecutionPolicy Bypass -File packaging\build.ps1
if ($LASTEXITCODE) { git checkout -- $init; throw "Build failed; nothing released." }

# 3. Commit, tag, push.
git add $init packaging\version.txt
git commit --quiet -m "Release v$Version"
git tag "v$Version"
git push --quiet origin main "v$Version"
}

# 4. GitHub release with the installer attached.
$repo = ((git remote get-url origin) -replace '^https://github.com/', '' -replace '\.git$', '')
$token = Get-GitHubToken
if (-not $token) { throw "No GitHub login found in Git. Push once with git to sign in, then rerun." }
$headers = @{ Authorization = "Bearer $token"; Accept = "application/vnd.github+json"; "User-Agent" = "jarvis-release" }
$body = @{ tag_name = "v$Version"; name = "Jarvis $Version"; body = $Notes } | ConvertTo-Json
$rel = Invoke-RestMethod -Method Post -Uri "https://api.github.com/repos/$repo/releases" -Headers $headers `
    -Body $body -ContentType "application/json"
$upload = "https://uploads.github.com/repos/$repo/releases/$($rel.id)/assets?name=JarvisSetup.exe"
Write-Host "Uploading JarvisSetup.exe..."
Invoke-RestMethod -Method Post -Uri $upload -Headers $headers -ContentType "application/octet-stream" `
    -InFile packaging\output\JarvisSetup.exe -TimeoutSec 3600 | Out-Null
Write-Host "Released: $($rel.html_url)"
Write-Host "Installed copies will update themselves within a few hours."
