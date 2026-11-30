# uni installer for Windows. Run in PowerShell:
#
#   irm https://raw.githubusercontent.com/tak0dan/UNI-pkg-manager/main/install.ps1 | iex
#
# What it does: finds Python 3.11+ (installs it with winget or from python.org if missing),
# puts uni into its own environment under %LOCALAPPDATA%\uni, adds the `uni` and `sunstore`
# commands to your PATH, then scans the system and ranks winget first.
# No administrator rights are needed. Set $env:UNI_REF to install another branch or tag.

& {
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072

    $ref = if ($env:UNI_REF) { $env:UNI_REF } else { 'v0.3.0' }
    $package = "https://github.com/tak0dan/UNI-pkg-manager/archive/$ref.zip"
    if ($env:UNI_SOURCE) { $package = $env:UNI_SOURCE }
    $root = Join-Path $env:LOCALAPPDATA 'uni'
    $venv = Join-Path $root 'venv'
    $bin = Join-Path $root 'bin'

    function Test-Python([string]$exe, [string[]]$extra) {
        # The Microsoft Store stub answers to "python" but runs nothing, so every candidate is executed.
        try {
            $out = & $exe @extra -c "import sys; print(sys.executable if sys.version_info >= (3, 11) else '')" 2>$null
            if ($LASTEXITCODE -eq 0 -and $out) { return "$out".Trim() }
        } catch { }
        return $null
    }

    function Find-Python {
        foreach ($candidate in @(@('py', '-3'), @('python'), @('python3'))) {
            if (Get-Command $candidate[0] -ErrorAction SilentlyContinue) {
                $found = Test-Python $candidate[0] @($candidate | Select-Object -Skip 1)
                if ($found) { return $found }
            }
        }
        foreach ($dir in Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python3*" -ErrorAction SilentlyContinue) {
            $found = Test-Python (Join-Path $dir.FullName 'python.exe') @()
            if ($found) { return $found }
        }
        return $null
    }

    Write-Host '==> Looking for Python 3.11 or newer'
    $python = Find-Python
    if (-not $python) {
        if (Get-Command winget -ErrorAction SilentlyContinue) {
            Write-Host '==> Installing Python with winget'
            winget install --id Python.Python.3.12 --exact --source winget --scope user --silent `
                --accept-package-agreements --accept-source-agreements
        } else {
            Write-Host '==> Installing Python from python.org'
            $setup = Join-Path $env:TEMP 'python-setup.exe'
            Invoke-WebRequest -UseBasicParsing -Uri 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe' -OutFile $setup
            if ((Get-AuthenticodeSignature $setup).Status -ne 'Valid') { throw 'The Python installer is not correctly signed.' }
            Start-Process -Wait -FilePath $setup -ArgumentList '/quiet', 'InstallAllUsers=0', 'PrependPath=1'
        }
        $python = Find-Python
        if (-not $python) { throw 'Python was not found after installing it. Open a new PowerShell window and run the installer again.' }
    }
    Write-Host "    using $python"

    Write-Host "==> Installing uni into $venv"
    if (-not (Test-Path (Join-Path $venv 'Scripts\python.exe'))) {
        & $python -m venv $venv
        if ($LASTEXITCODE -ne 0) { throw 'Could not create the Python environment.' }
    }
    $venvPython = Join-Path $venv 'Scripts\python.exe'
    & $venvPython -m pip install --quiet --disable-pip-version-check --upgrade --force-reinstall $package
    if ($LASTEXITCODE -ne 0) { throw "pip could not install uni from $package" }

    New-Item -ItemType Directory -Force -Path $bin | Out-Null
    foreach ($name in 'uni', 'sunstore') {
        $shim = "@echo off`r`n`"%~dp0..\venv\Scripts\$name.exe`" %*`r`n"
        [IO.File]::WriteAllText((Join-Path $bin "$name.cmd"), $shim, [Text.Encoding]::ASCII)
    }
    $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
    if (($userPath -split ';') -notcontains $bin) {
        [Environment]::SetEnvironmentVariable('Path', (($userPath.TrimEnd(';'), $bin) -join ';').TrimStart(';'), 'User')
        Write-Host "==> Added $bin to your PATH"
    }
    if (($env:Path -split ';') -notcontains $bin) { $env:Path = "$env:Path;$bin" }

    Write-Host '==> Scanning this system'
    & (Join-Path $bin 'uni.cmd') scan --write
    if ($LASTEXITCODE -ne 0) { throw 'uni was installed, but the system scan failed.' }

    Write-Host ''
    Write-Host 'uni is installed. Try:  uni options    (or: sunstore options)'
}
