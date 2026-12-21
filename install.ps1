# Installs SimplePDFSearch for the current user.  Started by Install.bat - double-click that instead.
#  - copies the program to %LOCALAPPDATA%\Programs\SimplePDFSearch
#  - installs its Python packages there (in a private .venv)
#  - creates Desktop and Start Menu shortcuts
# Running it again updates the program in place.
# Everything shown is also written to install_log.txt next to this file.

$ErrorActionPreference = 'Continue'
Set-Location -LiteralPath $PSScriptRoot
$LogFile = Join-Path -Path $PSScriptRoot -ChildPath 'install_log.txt'
Set-Content -LiteralPath $LogFile -Value "SimplePDFSearch install log  $(Get-Date)" -Encoding UTF8

$AppName = 'SimplePDFSearch'
$InstallDir = Join-Path -Path $env:LOCALAPPDATA -ChildPath "Programs\$AppName"

function Log([string]$Text, [string]$Color = 'Gray') {
    Write-Host $Text -ForegroundColor $Color
    Add-Content -LiteralPath $LogFile -Value $Text -Encoding UTF8
}

# Runs a program, shows + logs its output, and stops the install if it fails.
function Run([string]$Exe, [string[]]$Arguments, [string]$What) {
    Log "> $Exe $($Arguments -join ' ')" 'DarkGray'
    & $Exe @Arguments 2>&1 | ForEach-Object {
        $line = "$_"
        Write-Host $line
        Add-Content -LiteralPath $LogFile -Value $line -Encoding UTF8
    }
    if ($LASTEXITCODE -ne 0) { throw "$What failed (exit code $LASTEXITCODE)." }
}

function Find-Python {
    $check = 'import sys; sys.exit(0 if sys.version_info[:2] in ((3,11),(3,12)) else 1)'
    $candidates = @(
        @{ Exe = 'py';     Args = @('-3.12') },
        @{ Exe = 'py';     Args = @('-3.11') },
        @{ Exe = 'python'; Args = @() }
    )
    foreach ($c in $candidates) {
        if (-not (Get-Command -Name $c.Exe -ErrorAction SilentlyContinue)) { continue }
        & $c.Exe @($c.Args + @('-c', $check)) *> $null
        if ($LASTEXITCODE -eq 0) { return $c }
    }
    return $null
}

function Refresh-Path {
    $machine = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $user = [Environment]::GetEnvironmentVariable('Path', 'User')
    $env:Path = "$machine;$user"
}

function New-Shortcut([string]$ShortcutPath, [string]$Target, [string]$Arguments, [string]$WorkDir) {
    $shell = New-Object -ComObject WScript.Shell
    $link = $shell.CreateShortcut($ShortcutPath)
    $link.TargetPath = $Target
    $link.Arguments = $Arguments
    $link.WorkingDirectory = $WorkDir
    $link.Description = 'Search PDFs, including scanned ones'
    $link.IconLocation = "$Target,0"
    $link.Save()
}

try {
    Log '=== Step 1 of 4: finding Python 3.12 / 3.11 ===' 'Cyan'
    $python = Find-Python
    if (-not $python) {
        Log 'A suitable Python (3.12 or 3.11) was not found.' 'Yellow'
        $answer = Read-Host 'Install Python 3.12 now with winget? (Y/N)'
        if ($answer -notmatch '^[Yy]') { throw 'Python 3.12 is needed. Nothing was changed.' }
        Run -Exe 'winget' -What 'Installing Python' -Arguments @(
            'install', '--id', 'Python.Python.3.12', '--exact',
            '--accept-package-agreements', '--accept-source-agreements')
        Refresh-Path
        $python = Find-Python
        if (-not $python) {
            throw 'Python was installed, but this window cannot see it yet. Close it and run Install.bat again.'
        }
    }
    Run -Exe $python.Exe -Arguments ($python.Args + @('--version')) -What 'Checking Python'

    Log '' ; Log "=== Step 2 of 4: copying the program to $InstallDir ===" 'Cyan'
    New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
    $appPackage = Join-Path -Path $InstallDir -ChildPath 'simplepdfsearch'
    if (Test-Path -LiteralPath $appPackage) { Remove-Item -LiteralPath $appPackage -Recurse -Force }
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'simplepdfsearch') -Destination $InstallDir -Recurse -Force
    foreach ($file in @('SimplePDFSearch.py', 'requirements.txt', 'README.md')) {
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot $file) -Destination $InstallDir -Force
    }
    Log 'Program files copied.' 'Green'

    Log '' ; Log '=== Step 3 of 4: installing packages (first time takes a few minutes) ===' 'Cyan'
    $venvDir = Join-Path -Path $InstallDir -ChildPath '.venv'
    $venvPython = Join-Path -Path $venvDir -ChildPath 'Scripts\python.exe'
    $venvPythonW = Join-Path -Path $venvDir -ChildPath 'Scripts\pythonw.exe'
    if (-not (Test-Path -LiteralPath $venvPython)) {
        if (Test-Path -LiteralPath $venvDir) { Remove-Item -LiteralPath $venvDir -Recurse -Force }
        Run -Exe $python.Exe -Arguments ($python.Args + @('-m', 'venv', $venvDir)) -What 'Creating the Python environment'
    }
    # pip's download output is sent only to the log file: on some PCs, pip writing
    # download progress to the console makes the whole window close.
    Log 'Downloading and installing - this can take a few minutes with no progress shown...'
    $requirements = Join-Path -Path $InstallDir -ChildPath 'requirements.txt'
    & $venvPython -m pip install --upgrade -r $requirements --progress-bar off --no-color --disable-pip-version-check 2>&1 | ForEach-Object { "$_" } | Out-File -LiteralPath $LogFile -Append -Encoding utf8
    if ($LASTEXITCODE -ne 0) { throw "Installing packages failed (exit code $LASTEXITCODE). Details are in install_log.txt." }
    Log 'Packages installed.' 'Green'
    Run -Exe $venvPython -What 'Checking the installed packages' -Arguments @(
        '-c', 'import pymupdf, rapidocr_onnxruntime, tkinter; print(''Packages OK'')')

    Log '' ; Log '=== Step 4 of 4: creating shortcuts ===' 'Cyan'
    $script = Join-Path -Path $InstallDir -ChildPath 'SimplePDFSearch.py'
    $arguments = "`"$script`""
    $desktop = [Environment]::GetFolderPath('Desktop')
    $startMenu = Join-Path -Path ([Environment]::GetFolderPath('Programs')) -ChildPath "$AppName.lnk"
    New-Shortcut -ShortcutPath (Join-Path $desktop "$AppName.lnk") -Target $venvPythonW -Arguments $arguments -WorkDir $InstallDir
    New-Shortcut -ShortcutPath $startMenu -Target $venvPythonW -Arguments $arguments -WorkDir $InstallDir
    Log 'Shortcuts created on the Desktop and in the Start Menu.' 'Green'

    Log '' ; Log 'Done. Starting SimplePDFSearch...' 'Green'
    Log 'You can delete the folder you unzipped; the program now lives in:'
    Log "  $InstallDir"
    Start-Process -FilePath $venvPythonW -ArgumentList $arguments -WorkingDirectory $InstallDir
}
catch {
    Log '' ; Log "INSTALL FAILED: $($_.Exception.Message)" 'Red'
    Log "The full log is in: $LogFile" 'Yellow'
}
