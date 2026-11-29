# Puts a "Jarvis" button on the desktop and starts Jarvis when you log in to Windows.
# Run again any time; it overwrites the old shortcuts. Add -Remove to take both away.
param([switch]$Remove)
$root = $PSScriptRoot
$desktop = [Environment]::GetFolderPath("Desktop")
$startup = [Environment]::GetFolderPath("Startup")
$paths = @((Join-Path $desktop "Jarvis.lnk"), (Join-Path $startup "Jarvis.lnk"))

if ($Remove) {
    $paths | Where-Object { Test-Path $_ } | Remove-Item
    Write-Host "Removed the Jarvis shortcuts."
    return
}

$shell = New-Object -ComObject WScript.Shell
foreach ($p in $paths) {
    $s = $shell.CreateShortcut($p)
    $s.TargetPath = Join-Path $root ".venv\Scripts\pythonw.exe"   # no console window
    $s.Arguments = "-m jarvis"
    $s.WorkingDirectory = $root
    $s.IconLocation = (Join-Path $root "jarvis.ico") + ",0"
    $s.Description = "Jarvis voice assistant"
    $s.Save()
    Write-Host "Created $p"
}
