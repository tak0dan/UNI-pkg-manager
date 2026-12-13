# uni installer for Windows. Run in PowerShell:
#
#   irm https://raw.githubusercontent.com/tak0dan/UNI-pkg-manager/main/install.ps1 | iex
#
# What it does: installs winget when it is missing (for this user, no administrator rights),
# finds a Python new enough for uni (installs it with winget or from python.org if missing),
# puts uni into its own environment under %LOCALAPPDATA%\uni, adds the `uni` and `sunstore`
# commands to your PATH, then scans the system and ranks winget first.
# No administrator rights are needed. The newest release is installed; set $env:UNI_REF to
# install a particular tag or branch instead.
#
# A new version is built next to the old one and switched in only after it works, so a failed
# installation leaves the previous one untouched. Log: %LOCALAPPDATA%\uni\install.log
# $env:UNI_CLOSE_WAIT: seconds to wait for you to close a running uni (default 60); after that it is
# closed for you, unless $env:UNI_NO_FORCE_CLOSE is 1. $env:UNI_SKIP_WINGET=1: do not install winget.
#
# This file must stay pure ASCII and must never call `exit` (it runs through `irm | iex`).
#
# The next line tells the Sunshine Store installer what this script can do. Keep it.
# uni-installer-features: staged, engine-check

& {
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'
    $PSNativeCommandUseErrorActionPreference = $false
    try { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072 } catch { }
    try { [Net.WebRequest]::DefaultWebProxy.Credentials = [Net.CredentialCache]::DefaultNetworkCredentials } catch { }

    if (-not $env:LOCALAPPDATA -or -not [IO.Path]::IsPathRooted($env:LOCALAPPDATA)) {
        throw 'uni installation failed: the LOCALAPPDATA environment variable is not set.'
    }

    $repository = 'tak0dan/UNI-pkg-manager'
    $ref = $env:UNI_REF
    $package = ''
    # Which Python to look for is read from uni's own pyproject.toml; this is used if that fails.
    $pythonNeeds = @{ Minor = 11 }
    # Newer releases are accepted but tried last: ready-made packages can lag behind them.
    $pythonPreferredMinor = 13
    # Not derived on purpose: the Python installed when there is none. It is a tested release
    # whose signed Windows installer is known to exist.
    $pythonSetup = '3.12.10'
    $root = Join-Path $env:LOCALAPPDATA 'uni'
    $venv = Join-Path $root 'venv'
    $bin = Join-Path $root 'bin'
    $downloads = Join-Path $root 'downloads'
    $pipCache = Join-Path $root 'pip-cache'
    $log = Join-Path $root 'install.log'
    $storeApp = Join-Path $env:LOCALAPPDATA 'sunshine-store\app'
    $id = [guid]::NewGuid().ToString('N').Substring(0, 6)
    # Kept short on purpose: PyQt6 has deep folders and Windows limits paths to 260 characters.
    $staged = Join-Path $root "v-$id"
    $state = @{ Step = 'Preparing'; Committed = $false }

    function Write-Log([string]$text) {
        try { Add-Content -LiteralPath $log -Value ('{0} {1}' -f (Get-Date -Format 's'), $text) -Encoding UTF8 } catch { }
    }

    function Write-Step([string]$text) {
        $state.Step = $text
        Write-Host "==> $text"
        Write-Log "==> $text"
    }

    function Write-Note([string]$text) {
        Write-Host "    $text"
        Write-Log "    $text"
    }

    # Runs a console program. Windows PowerShell 5.1 turns anything written to stderr into a
    # terminating error when ErrorActionPreference is Stop, so it is relaxed here and only the
    # exit code decides.
    function Invoke-Native([string]$exe, [string[]]$arguments) {
        $ErrorActionPreference = 'Continue'
        $lines = New-Object 'System.Collections.Generic.List[string]'
        $code = -1
        try {
            $global:LASTEXITCODE = $null
            & $exe @arguments 2>&1 | ForEach-Object { $lines.Add("$_") }
            if ($null -ne $global:LASTEXITCODE) { $code = $global:LASTEXITCODE }
        } catch {
            $lines.Add("$_")
        }
        Write-Log "run: $exe $($arguments -join ' ')  -> exit $code"
        foreach ($line in $lines) { Write-Log "    | $line" }
        return @{ Code = $code; Lines = $lines.ToArray() }
    }

    # For installers: waits with a time limit and returns the exit code.
    function Invoke-Setup([string]$exe, [string[]]$arguments, [int]$minutes) {
        Write-Log "start: $exe $($arguments -join ' ')"
        try {
            $process = Start-Process -FilePath $exe -ArgumentList $arguments -PassThru -NoNewWindow
            $null = $process.Handle    # without this, ExitCode can come back empty
            if (-not $process.WaitForExit($minutes * 60000)) {
                try { $process.Kill() } catch { }
                Write-Note "$exe did not finish within $minutes minutes"
                return -1
            }
            Write-Log "    exit $($process.ExitCode)"
            return $process.ExitCode
        } catch {
            Write-Note "could not run ${exe}: $_"
            return -1
        }
    }

    function Invoke-WithRetry([string]$what, [scriptblock]$action, [int]$attempts = 5) {
        for ($try = 1; $try -le $attempts; $try++) {
            try {
                return (& $action $try)
            } catch {
                $problem = $_
                Write-Log "$what, attempt $try of $attempts failed: $problem"
                $status = 0
                try { $status = [int]$problem.Exception.Response.StatusCode } catch { }
                # "Not found", or "refused" (GitHub's request limit), does not get better by waiting.
                if ($try -ge $attempts -or @(403, 404) -contains $status) { throw "$what failed: $problem" }
                $delay = [Math]::Min(30, [Math]::Pow(2, $try))
                Write-Note "$what failed ($problem). Trying again in $delay s ($try of $attempts)."
                Start-Sleep -Seconds $delay
            }
        }
    }

    # Downloads to a file. $check throws when the file is partial or corrupt, which retries.
    function Save-Url([string]$url, [string]$file, [scriptblock]$check) {
        Invoke-WithRetry "Downloading $url" {
            if (Test-Path -LiteralPath $file) { Remove-Item -LiteralPath $file -Force }
            Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $file -TimeoutSec 120
            & $check $file
        }
    }

    # "v1.2.3" -> 1, 2, 3
    function ConvertTo-Release([string]$text) {
        if ($text -notmatch '^\s*v?(\d+(\.\d+)*)') { return $null }
        return , ([long[]]($Matches[1] -split '\.'))
    }

    function Compare-Release([long[]]$left, [long[]]$right) {
        for ($i = 0; $i -lt [Math]::Max($left.Count, $right.Count); $i++) {
            $a = 0; $b = 0
            if ($i -lt $left.Count) { $a = $left[$i] }
            if ($i -lt $right.Count) { $b = $right[$i] }
            if ($a -ne $b) { return [Math]::Sign($a - $b) }
        }
        return 0
    }

    # The newest released tag: plain numbers only, so pre-releases and development tags are ignored.
    function Select-Release([string[]]$names) {
        $best = $null
        foreach ($name in $names) {
            if ($name -cnotmatch '^v?\d+(\.\d+)+$') { continue }
            if ($null -eq $best -or (Compare-Release (ConvertTo-Release $name) (ConvertTo-Release $best)) -gt 0) { $best = $name }
        }
        return $best
    }

    function Get-ApiTag {
        Invoke-WithRetry 'Reading the list of uni releases' {
            $reply = Invoke-RestMethod -Uri "https://api.github.com/repos/$repository/tags?per_page=100" -UserAgent 'installer' -TimeoutSec 30
            # Windows PowerShell 5.1 returns the list as one object; piping the variable unrolls it.
            $names = @($reply | ForEach-Object { $_.name } | Where-Object { $_ })
            if ($names.Count -eq 0) { throw 'the answer holds no tags' }
            $names
        } 3
    }

    # The same list the way git reads it, which GitHub's API request limit does not apply to.
    function Get-GitTag {
        Invoke-WithRetry 'Reading the uni tags' {
            $content = (Invoke-WebRequest -UseBasicParsing -Uri "https://github.com/$repository.git/info/refs?service=git-upload-pack" -UserAgent 'installer' -TimeoutSec 30).Content
            if ($content -is [byte[]]) { $content = [Text.Encoding]::UTF8.GetString($content) }
            $names = @([regex]::Matches($content, 'refs/tags/([^\s\x00^]+)') | ForEach-Object { $_.Groups[1].Value } | Select-Object -Unique)
            if ($names.Count -eq 0) { throw 'the answer holds no tags' }
            $names
        } 3
    }

    # The newest release; without a list, the release that is installed now.
    function Resolve-DefaultRef {
        foreach ($reader in 'Get-ApiTag', 'Get-GitTag') {
            try {
                $tag = Select-Release @(& $reader)
                if ($tag) { return $tag }
            } catch {
                Write-Log "${reader}: $_"
            }
        }
        $python = Join-Path $venv 'Scripts\python.exe'
        if (Test-Path -LiteralPath $python) {
            $have = Invoke-Native $python @('-I', '-c', 'import uni; print(uni.__version__)')
            if ($have.Code -eq 0 -and "$($have.Lines | Select-Object -Last 1)" -match '^\s*(\d+(\.\d+)+)') {
                Write-Note "The list of releases cannot be read. Reinstalling the installed release, $($Matches[1])."
                return "v$($Matches[1])"
            }
        }
        throw "The newest uni release could not be found out. Check the connection to GitHub, or set `$env:UNI_REF to a release tag and run the installer again."
    }

    # The oldest Python 3 minor version this uni accepts, from "requires-python" in its source.
    function Get-RequiredPython([string]$from) {
        $text = ''
        try {
            if (Test-Path -LiteralPath $from -PathType Container) {
                $text = Get-Content -Raw -LiteralPath (Join-Path $from 'pyproject.toml')
            } elseif ($from -like '*.zip' -and (Test-Path -LiteralPath $from)) {
                Add-Type -AssemblyName System.IO.Compression.FileSystem
                $zip = [IO.Compression.ZipFile]::OpenRead($from)
                try {
                    $entry = $zip.Entries | Where-Object { $_.Name -eq 'pyproject.toml' } | Sort-Object { $_.FullName.Length } | Select-Object -First 1
                    $reader = New-Object IO.StreamReader $entry.Open()
                    try { $text = $reader.ReadToEnd() } finally { $reader.Dispose() }
                } finally {
                    $zip.Dispose()
                }
            }
        } catch {
            Write-Log "could not read requires-python from ${from}: $_"
        }
        if ($text -match '(?m)^\s*requires-python\s*=\s*["''][^"''\r\n]*>=\s*3\.(\d+)') { return [int]$Matches[1] }
        return $pythonNeeds.Minor
    }

    # Sunshine Store says which uni it needs in its enginever.py. UNI_ENGINE_CHECK is set by its
    # installer; otherwise the installed store's file is used, so that installing uni alone
    # cannot leave the store with a uni that is too old for it.
    function Test-EngineVersion([string]$python) {
        $checker = $env:UNI_ENGINE_CHECK
        if (-not $checker) { $checker = Join-Path $storeApp 'enginever.py' }
        if (-not (Test-Path -LiteralPath $checker)) { return }
        $have = Invoke-Native $python @('-I', '-c', 'import uni; print(uni.__version__)')
        if ($have.Code -ne 0) { throw "The version of the new uni could not be read: $($have.Lines -join ' ')" }
        $version = "$($have.Lines | Select-Object -Last 1)".Trim()
        $check = Invoke-Native $python @('-I', '-B', $checker, 'check', $version)
        if ($check.Code -ne 0) {
            $need = "$((Invoke-Native $python @('-I', '-B', $checker, 'minimum')).Lines | Select-Object -Last 1)"
            throw "uni $version is too old for Sunshine Store, which needs $need or newer. $($check.Lines -join ' ')"
        }
        Write-Note "uni $version is new enough for Sunshine Store"
    }

    function Test-ZipHas([string]$file, [string]$name) {
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $zip = [IO.Compression.ZipFile]::OpenRead($file)
        try {
            $found = $false
            foreach ($entry in $zip.Entries) {
                # Reading every entry finds damage that the table of contents does not show.
                $stream = $entry.Open()
                try { $stream.CopyTo([IO.Stream]::Null) } finally { $stream.Dispose() }
                $path = $entry.FullName.Replace('\', '/')
                if ($path -like "*/$name" -or $path -eq $name) { $found = $true }
            }
            if (-not $found) { throw "the downloaded archive has no $name" }
        } finally {
            $zip.Dispose()
        }
    }

    # Deletes a folder without ever following a junction or a symbolic link.
    function Remove-Tree([string]$path) {
        $item = Get-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue
        if (-not $item) { return }
        $isLink = [bool]($item.Attributes -band [IO.FileAttributes]::ReparsePoint)
        if ($item.PSIsContainer) {
            if (-not $isLink) {
                foreach ($child in (New-Object IO.DirectoryInfo $item.FullName).GetFileSystemInfos()) { Remove-Tree $child.FullName }
            }
            if (-not $isLink) { $item.Attributes = [IO.FileAttributes]::Directory }    # clears read-only
            [IO.Directory]::Delete($item.FullName, $false)
        } else {
            if (-not $isLink) { [IO.File]::SetAttributes($item.FullName, [IO.FileAttributes]::Normal) }
            [IO.File]::Delete($item.FullName)
        }
    }

    function Remove-Quietly([string]$path) {
        for ($try = 1; $try -le 3; $try++) {
            try { Remove-Tree $path; return } catch { Write-Log "could not remove $path (attempt $try): $_"; Start-Sleep -Seconds 1 }
        }
    }

    # Antivirus programs briefly lock new files, so a rename is tried more than once.
    function Move-Folder([string]$from, [string]$to) {
        for ($try = 1; $try -le 5; $try++) {
            try { [IO.Directory]::Move($from, $to); return } catch {
                if ($try -eq 5) { throw "Could not rename $from. A program is using it: close uni, Sunshine Store and any terminal opened in that folder, then run the installer again. ($_)" }
                Start-Sleep -Seconds 2
            }
        }
    }

    function Get-BlockingProcess {
        $inside = @("$root\venv\", "$root\v-")
        $mentioned = $inside + @("$storeApp\")
        try {
            $all = @(Get-CimInstance -ClassName Win32_Process -ErrorAction Stop)
        } catch {
            Write-Log "Get-CimInstance failed, using Get-Process: $_"
            $all = @(Get-Process | ForEach-Object { New-Object PSObject -Property @{ ProcessId = $_.Id; Name = "$($_.ProcessName).exe"; ExecutablePath = $_.Path; CommandLine = '' } })
        }
        foreach ($p in $all) {
            if ($p.ProcessId -eq $PID) { continue }
            $path = "$($p.ExecutablePath)"
            $line = "$($p.CommandLine)".Replace('\bin\..\', '\')
            $hit = $false
            foreach ($prefix in $inside) {
                if ($path.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) { $hit = $true }
            }
            # The venv's python.exe starts the real Python as a child; only its command line shows uni.
            if (-not $hit -and $p.Name -match '^(python|pythonw|py|uni|uni-cli|sunstore)[0-9.]*(\.exe)?$') {
                foreach ($prefix in $mentioned) {
                    if ($line.IndexOf($prefix, [StringComparison]::OrdinalIgnoreCase) -ge 0) { $hit = $true }
                }
            }
            if (-not $hit) { continue }
            $program = 'a Python program that runs from uni'
            if ($line -match 'sunshine-store\\app\\app\.py') { $program = 'Sunshine Store' }
            elseif ($line -match '\\(uni|uni-cli|sunstore)(\.exe)?"?(\s|$)') { $program = 'uni (the terminal tool)' }
            "$program [$($p.Name), process $($p.ProcessId)]"
        }
    }

    function Wait-NothingRunning {
        $limit = 60
        if ($env:UNI_CLOSE_WAIT -match '^\d{1,4}$') { $limit = [int]$env:UNI_CLOSE_WAIT }
        $clock = [Diagnostics.Stopwatch]::StartNew()
        $told = $false
        $forced = $false
        while ($true) {
            $running = @(Get-BlockingProcess)
            if ($running.Count -eq 0) { return }
            if ($clock.Elapsed.TotalSeconds -ge $limit) {
                # Our own programs: closing them is what the person was asked to do. A window gets the
                # chance to close by itself first; what is left after that is stopped.
                if ($env:UNI_NO_FORCE_CLOSE -ne '1' -and -not $forced) {
                    $forced = $true
                    $ids = @($running | ForEach-Object { if ($_ -match 'process (\d+)\]$') { [int]$Matches[1] } })
                    Write-Note "Still running after $limit seconds. Closing: $($running -join '; ')"
                    foreach ($id in $ids) { try { [void](Get-Process -Id $id -ErrorAction Stop).CloseMainWindow() } catch { } }
                    Start-Sleep -Seconds 5
                    foreach ($id in $ids) { try { Stop-Process -Id $id -Force -ErrorAction Stop; Write-Log "stopped process $id" } catch { } }
                    Start-Sleep -Seconds 2
                    continue
                }
                throw "Close these programs, then run the installer again: $($running -join '; '). Nothing was changed."
            }
            if (-not $told) {
                Write-Note "Please close: $($running -join '; ')"
                Write-Note "Waiting up to $limit seconds..."
                $told = $true
            }
            Start-Sleep -Seconds 2
        }
    }

    # Returns the real python.exe path when the candidate is usable, otherwise nothing.
    function Test-Python([string]$exe, [string[]]$extra) {
        # The path comes back as base64: console code pages differ and would damage non-ASCII user names.
        # No double quotes in this code: Windows PowerShell 5.1 loses them.
        $probe = 'import sys, sysconfig, struct, base64, venv, ensurepip, ssl; ' +
            'v = sys.version_info; ' +
            'ok = v >= (3, ' + $pythonNeeds.Minor + ') and sysconfig.get_platform().startswith(''win'') and not sysconfig.get_config_var(''Py_GIL_DISABLED''); ' +
            'exe = getattr(sys, ''_base_executable'', sys.executable) if sys.prefix != sys.base_prefix else sys.executable; ' +
            'print(''UNIPY:'' + '':''.join([str(v[0]), str(v[1]), str(struct.calcsize(''P'') * 8), base64.b64encode(exe.encode(''utf-8'')).decode()]) if ok else ''UNIPY-NO'')'
        $result = Invoke-Native $exe (@($extra) + @('-c', $probe) | Where-Object { $_ })
        if ($result.Code -ne 0) { return }
        foreach ($line in $result.Lines) {
            if ($line -match '^UNIPY:(\d+):(\d+):(\d+):([A-Za-z0-9+/=]+)\s*$') {
                $minor = [int]$Matches[2]
                $bits = [int]$Matches[3]
                $path = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($Matches[4]))
                # PyQt6 and other binary packages exist only for 64-bit Python on 64-bit Windows.
                if ([Environment]::Is64BitOperatingSystem -and $bits -ne 64) { return }
                if ($path -like '*\WindowsApps\*') { return }
                if (-not (Test-Path -LiteralPath $path)) { return }
                return New-Object PSObject -Property @{ Path = $path; Minor = $minor }
            }
        }
    }

    function Get-PythonCandidate {
        # The Microsoft Store entries in WindowsApps are skipped: the stub runs nothing, and the
        # Store Python silently redirects files it creates under LOCALAPPDATA to a private folder.
        $launchers = @()
        $launchers += @(Get-Command py -CommandType Application -All -ErrorAction SilentlyContinue | ForEach-Object { $_.Source })
        if ($env:SystemRoot) { $launchers += Join-Path $env:SystemRoot 'py.exe' }
        $launchers += Join-Path $env:LOCALAPPDATA 'Programs\Python\Launcher\py.exe'
        foreach ($launcher in $launchers) {
            if ($launcher -notlike '*\WindowsApps\*' -and (Test-Path -LiteralPath $launcher)) { , @($launcher, '-3') }
        }
        foreach ($name in 'python', 'python3') {
            foreach ($command in @(Get-Command $name -CommandType Application -All -ErrorAction SilentlyContinue)) {
                if ($command.Source -notlike '*\WindowsApps\*') { , @($command.Source) }
            }
        }
        # Registry entries work even before PATH has been refreshed.
        foreach ($key in 'HKCU:\Software\Python\PythonCore', 'HKLM:\SOFTWARE\Python\PythonCore', 'HKLM:\SOFTWARE\WOW6432Node\Python\PythonCore') {
            foreach ($tag in @(Get-ChildItem -LiteralPath $key -ErrorAction SilentlyContinue)) {
                try {
                    $install = Get-Item -LiteralPath (Join-Path $tag.PSPath 'InstallPath') -ErrorAction Stop
                    $exe = $install.GetValue('ExecutablePath')
                    if (-not $exe -and $install.GetValue('')) { $exe = Join-Path $install.GetValue('') 'python.exe' }
                    if ($exe -and (Test-Path -LiteralPath $exe)) { , @($exe) }
                } catch { }
            }
        }
        $patterns = @()
        $patterns += Join-Path $env:LOCALAPPDATA 'Programs\Python\Python3*'
        $patterns += Join-Path $env:LOCALAPPDATA 'Python\pythoncore-3*'
        if ($env:ProgramFiles) { $patterns += Join-Path $env:ProgramFiles 'Python3*' }
        if ($env:SystemDrive) { $patterns += "$env:SystemDrive\Python3*" }
        foreach ($pattern in $patterns) {
            foreach ($dir in @(Get-Item -Path $pattern -ErrorAction SilentlyContinue | Sort-Object Name -Descending)) {
                $exe = Join-Path $dir.FullName 'python.exe'
                if (Test-Path -LiteralPath $exe) { , @($exe) }
            }
        }
    }

    # All usable Pythons, best first: up to the preferred version, then newer ones.
    function Find-Python {
        $seen = @{}
        $good = @()
        $newer = @()
        foreach ($candidate in @(Get-PythonCandidate)) {
            $key = $candidate -join ' '
            if ($seen.ContainsKey($key)) { continue }
            $seen[$key] = $true
            $found = Test-Python $candidate[0] @($candidate | Select-Object -Skip 1)
            if (-not $found) { continue }
            if ($found.Minor -le $pythonPreferredMinor) { $good += $found.Path } else { $newer += $found.Path }
        }
        @($good) + @($newer) | Where-Object { $_ } | Select-Object -Unique
    }

    function Update-SessionPath {
        $parts = @($env:Path, [Environment]::GetEnvironmentVariable('Path', 'Machine'), [Environment]::GetEnvironmentVariable('Path', 'User'))
        $env:Path = (($parts -join ';') -split ';' | Where-Object { $_ } | Select-Object -Unique) -join ';'
    }

    # winget is how uni installs Windows programs and reaches the Microsoft Store. Some Windows 10
    # installations lack it (or its App Installer was removed). Microsoft's Repair-WinGetPackageManager
    # installs it for this user with its dependencies; the bare bundle from aka.ms is the fallback.
    # Never fatal: uni works without winget, only with fewer sources.
    function Install-Winget {
        if (Get-Command winget -CommandType Application -ErrorAction SilentlyContinue) { return }
        if ($env:UNI_SKIP_WINGET -eq '1') { Write-Note 'winget is missing (UNI_SKIP_WINGET=1: not installing it)'; return }
        Write-Step 'Installing winget (Windows Package Manager)'
        # Windows PowerShell 5.1 by name: Repair-WinGetPackageManager and Add-AppxPackage need it, also under pwsh
        $powershell = (Get-Command powershell.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1).Source
        if (-not $powershell) { Write-Note 'Windows PowerShell was not found, so winget cannot be installed'; return }
        $repair = "`$ErrorActionPreference = 'Stop'; `$ProgressPreference = 'SilentlyContinue'; " +
            "[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; " +
            "Install-PackageProvider -Name NuGet -MinimumVersion 2.8.5.201 -Force -Scope CurrentUser | Out-Null; " +
            "Install-Module Microsoft.WinGet.Client -Force -Scope CurrentUser -Repository PSGallery -AllowClobber; " +
            "Import-Module Microsoft.WinGet.Client; Repair-WinGetPackageManager -Latest -Force"
        $bundle = "`$ErrorActionPreference = 'Stop'; `$ProgressPreference = 'SilentlyContinue'; " +
            "Invoke-WebRequest -UseBasicParsing -Uri https://aka.ms/getwinget -OutFile `$env:TEMP\winget.msixbundle; " +
            "Add-AppxPackage `$env:TEMP\winget.msixbundle"
        foreach ($script in $repair, $bundle) {
            $code = Invoke-Setup $powershell @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', "& { $script }") 15
            Update-SessionPath
            $links = Join-Path $env:LOCALAPPDATA 'Microsoft\WindowsApps'
            if (Test-Path -LiteralPath (Join-Path $links 'winget.exe')) {
                if (($env:Path -split ';') -notcontains $links) { $env:Path = "$env:Path;$links" }
                Write-Note 'winget is installed'
                return
            }
            Write-Log "winget installation attempt ended with exit code $code"
        }
        Write-Note 'winget could not be installed. uni works without it; the Sunshine Store can try again (Settings > Sources).'
    }

    function Install-PythonWithWinget {
        $winget = Get-Command winget -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $winget) { Write-Note 'winget is not available'; return }
        Write-Step 'Installing Python with winget'
        $series = $pythonSetup -replace '\.\d+$', ''
        $wanted = @('install', '--id', "Python.Python.$series", '--exact', '--source', 'winget', '--scope', 'user', '--silent',
            '--accept-package-agreements', '--accept-source-agreements')
        $code = Invoke-Setup $winget.Source $wanted 15
        if ($code -eq 0) { return }
        Update-SessionPath
        if (@(Find-Python).Count -gt 0) { return }    # for example "already installed"
        Write-Note "winget failed (exit code $code). Updating its sources and trying once more."
        $null = Invoke-Setup $winget.Source @('source', 'update', '--name', 'winget') 3
        $code = Invoke-Setup $winget.Source $wanted 15
        if ($code -ne 0) { Write-Note "winget failed again (exit code $code)" }
    }

    function Install-PythonFromPythonOrg {
        Write-Step 'Installing Python from python.org'
        [void][IO.Directory]::CreateDirectory($downloads)
        $setup = Join-Path $downloads "python-$pythonSetup-amd64.exe"
        # Windows PowerShell started from PowerShell 7 can fail to load this module by itself.
        try { Import-Module (Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Security') -ErrorAction Stop } catch { Write-Log "Import-Module: $_" }
        Save-Url "https://www.python.org/ftp/python/$pythonSetup/python-$pythonSetup-amd64.exe" $setup {
            param($file)
            $signature = Get-AuthenticodeSignature -LiteralPath $file
            if ($signature.Status -ne 'Valid') { throw "the Python installer is not correctly signed (status $($signature.Status)); the download may be incomplete" }
            if ($signature.SignerCertificate.Subject -notmatch 'O=Python Software Foundation') { throw "the Python installer is signed by someone else: $($signature.SignerCertificate.Subject)" }
        }
        $setupLog = Join-Path $root 'python-setup.log'
        # InstallLauncherAllUsers=0: the all-users launcher would need administrator rights.
        $options = @('/quiet', 'InstallAllUsers=0', 'PrependPath=1', 'InstallLauncherAllUsers=0', '/log', "`"$setupLog`"")
        for ($try = 1; $try -le 4; $try++) {
            $code = Invoke-Setup $setup $options 20
            if ($code -ne 1618) { break }    # 1618: another installation is running
            Write-Note 'Another installation is running on this computer. Waiting 30 seconds.'
            Start-Sleep -Seconds 30
        }
        if ($code -ne 0 -and $code -ne 3010) { throw "The Python installer failed with exit code $code. Its log: $setupLog" }
        Update-SessionPath
        if (@(Find-Python).Count -eq 0) {
            # When this version is registered but its files are damaged, a plain install changes nothing.
            Write-Note 'Python is still not usable. Repairing the installation.'
            $code = Invoke-Setup $setup @('/repair', '/quiet') 20
            if ($code -ne 0 -and $code -ne 3010) { throw "Repairing Python failed with exit code $code. Its log: $setupLog" }
        }
    }

    # Builds a complete new environment in $staged. The installed one is not touched.
    function New-Environment([string[]]$pythons, [string]$source, [string[]]$extras) {
        $python = Join-Path $staged 'Scripts\python.exe'
        $problem = ''
        $attempts = [Math]::Max(3, [Math]::Min(5, $pythons.Count))
        for ($try = 1; $try -le $attempts; $try++) {
            Remove-Quietly $staged
            $base = $pythons[($try - 1) % $pythons.Count]
            $made = Invoke-Native $base @('-m', 'venv', $staged)
            if ($made.Code -ne 0 -or -not (Test-Path -LiteralPath $python)) {
                $problem = "Could not create the Python environment with $base (exit code $($made.Code)). $(@($made.Lines | Select-Object -Last 5) -join ' ')"
            } else {
                $options = @('-m', 'pip', 'install', '--quiet', '--disable-pip-version-check', '--no-input', '--retries', '10', '--timeout', '60', '--prefer-binary')
                if ($try -eq $attempts) { $options += '--no-cache-dir' } else { $options += @('--cache-dir', $pipCache) }
                if ($extras -match '^PyQt6') { $options += @('--only-binary', 'PyQt6,PyQt6-Qt6,PyQt6-sip') }
                $pip = Invoke-Native $python ($options + @($source) + $extras)
                if ($pip.Code -eq 0) { return }
                $problem = "pip could not install uni from $package (exit code $($pip.Code)): $(@($pip.Lines | Select-Object -Last 8) -join [Environment]::NewLine)"
            }
            Write-Log $problem
            if ($try -lt $attempts) {
                Write-Note "That did not work. Trying again ($try of $attempts)."
                Start-Sleep -Seconds (3 * $try)
            }
        }
        throw $problem
    }

    function Test-Environment([string[]]$extras) {
        $python = Join-Path $staged 'Scripts\python.exe'
        $check = Invoke-Native $python @('-I', '-c', 'import uni.cli, rapidfuzz, rich')
        if ($check.Code -ne 0) { throw "The new environment does not work: $($check.Lines -join [Environment]::NewLine)" }
        if ($extras -match '^PyQt6') {
            $check = Invoke-Native $python @('-I', '-c', 'from PyQt6.QtWidgets import QApplication')
            if ($check.Code -ne 0) { throw "PyQt6 was installed but cannot be loaded. Installing the Microsoft Visual C++ Redistributable may help. $($check.Lines -join [Environment]::NewLine)" }
        }
        $check = Invoke-Native (Join-Path $staged 'Scripts\uni.exe') @('--version')
        if ($check.Code -ne 0) { throw "The new uni command does not start: $($check.Lines -join [Environment]::NewLine)" }
        Test-EngineVersion $python
    }

    function New-Junction([string]$link, [string]$target) {
        $null = New-Item -ItemType Junction -Path $link -Value $target
    }

    # Points %LOCALAPPDATA%\uni\venv at the new environment. The environment cannot simply be
    # renamed: the .exe commands inside it remember the folder they were created in.
    # Returns what is needed to undo the switch.
    function Switch-Environment {
        $undo = @{ Target = $null; Moved = $null }
        $current = Get-Item -LiteralPath $venv -Force -ErrorAction SilentlyContinue
        if ($current) {
            if ($current.Attributes -band [IO.FileAttributes]::ReparsePoint) {
                $undo.Target = "$($current.Target | Select-Object -First 1)" -replace '^\\\?\?\\', ''
                [IO.Directory]::Delete($venv, $false)    # removes the link only
            } else {
                # An environment made by an earlier installer. A rename works completely or not at all.
                $undo.Moved = Join-Path $root "v-old-$id"
                Move-Folder $venv $undo.Moved
            }
        }
        try {
            New-Junction $venv $staged
        } catch {
            Restore-Environment $undo
            throw
        }
        return $undo
    }

    function Restore-Environment($undo) {
        try {
            $current = Get-Item -LiteralPath $venv -Force -ErrorAction SilentlyContinue
            if ($current -and ($current.Attributes -band [IO.FileAttributes]::ReparsePoint)) { [IO.Directory]::Delete($venv, $false) }
            if ($undo.Moved) { Move-Folder $undo.Moved $venv }
            elseif ($undo.Target -and (Test-Path -LiteralPath $undo.Target)) { New-Junction $venv $undo.Target }
            Write-Log 'restored the previous environment'
        } catch {
            Write-Note "Could not restore the previous environment: $_"
        }
    }

    function Write-Shim([string]$file, [string]$text) {
        Invoke-WithRetry "Writing $file" { [IO.File]::WriteAllText($file, $text, [Text.Encoding]::ASCII) } 3
    }

    function Add-UserPath([string]$folder) {
        # Read and written without expanding %VARIABLES%, so other PATH entries stay as they are.
        $key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment')
        try {
            $raw = [string]$key.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
            $kind = [Microsoft.Win32.RegistryValueKind]::ExpandString
            if (@($key.GetValueNames()) -contains 'Path') { $kind = $key.GetValueKind('Path') }
            $present = @($raw -split ';' | Where-Object { [Environment]::ExpandEnvironmentVariables($_).TrimEnd('\') -eq $folder.TrimEnd('\') })
            if ($present.Count -gt 0) { return }
            $value = (@($raw.TrimEnd(';'), $folder) | Where-Object { $_ }) -join ';'
            $key.SetValue('Path', $value, $kind)
        } finally {
            $key.Close()
        }
        # Setting any user variable this way tells running programs that the environment changed.
        [Environment]::SetEnvironmentVariable('UNI_ENV_REFRESH', '1', 'User')
        [Environment]::SetEnvironmentVariable('UNI_ENV_REFRESH', [NullString]::Value, 'User')
        Write-Step "Added $folder to your PATH"
    }

    $saved = @{}
    $oldEncoding = $null
    try {
        [void][IO.Directory]::CreateDirectory($root)
        if ((Test-Path -LiteralPath $log) -and (Get-Item -LiteralPath $log).Length -gt 1MB) { Move-Item -LiteralPath $log -Destination "$log.old" -Force }
        Write-Log "---- uni installer, PowerShell $($PSVersionTable.PSVersion), $([Environment]::OSVersion.VersionString), UNI_REF '$ref'"

        # Settings from other Python projects must not leak into this installation.
        foreach ($name in 'PYTHONHOME', 'PYTHONPATH', 'PYTHONUTF8', 'PYTHONIOENCODING', 'PIP_TARGET', 'PIP_PREFIX', 'PIP_USER') {
            $saved[$name] = [Environment]::GetEnvironmentVariable($name)
            Remove-Item -LiteralPath "env:$name" -ErrorAction SilentlyContinue
        }
        $env:PYTHONUTF8 = '1'
        $env:PYTHONIOENCODING = 'utf-8'
        $env:PIP_USER = '0'
        try { $oldEncoding = [Console]::OutputEncoding; [Console]::OutputEncoding = New-Object Text.UTF8Encoding $false } catch { }

        Write-Step 'Checking that uni is not running'
        Wait-NothingRunning

        $source = $env:UNI_SOURCE
        if ($source) {
            # A trailing backslash breaks the quoting of a path with spaces in Windows PowerShell 5.1.
            if ($source.Length -gt 3) { $source = $source.TrimEnd('\') }
            $package = $source
        } else {
            if (-not $ref) {
                Write-Step 'Looking for the newest uni release'
                $ref = Resolve-DefaultRef
            }
            $package = "https://github.com/$repository/archive/$ref.zip"
            Write-Step "Downloading uni $ref"
            [void][IO.Directory]::CreateDirectory($downloads)
            $source = Join-Path $downloads "uni-$id.zip"
            Save-Url $package $source { param($file) Test-ZipHas $file 'pyproject.toml' }
        }

        $pythonNeeds.Minor = Get-RequiredPython $source

        Install-Winget

        Write-Step "Looking for Python 3.$($pythonNeeds.Minor) or newer"
        $pythons = @(Find-Python)
        if ($pythons.Count -eq 0) {
            if ($pythonNeeds.Minor -gt [int]($pythonSetup -split '\.')[1]) {
                throw "This uni needs Python 3.$($pythonNeeds.Minor) or newer, which this installer cannot install. Install it from python.org and run the installer again."
            }
            Install-PythonWithWinget
            Update-SessionPath
            $pythons = @(Find-Python)
            if ($pythons.Count -eq 0) {
                Install-PythonFromPythonOrg
                Update-SessionPath
                $pythons = @(Find-Python)
            }
            if ($pythons.Count -eq 0) { throw 'Python was not found after installing it. Restart Windows and run the installer again.' }
            try { [IO.File]::WriteAllText((Join-Path $root 'python-installed-by-uni.txt'), $pythons[0]) } catch { }
        }
        Write-Note "using $($pythons[0])"

        # Packages another program added to this environment must be in the new one too.
        $extras = @("$env:UNI_EXTRA_PACKAGES" -split '[\s;]+' | Where-Object { $_ })
        $hadQt = (Test-Path -LiteralPath (Join-Path $storeApp 'app.py')) -or (Test-Path -LiteralPath (Join-Path $venv 'Lib\site-packages\PyQt6'))
        if ($hadQt -and -not ($extras -match '^PyQt6')) { $extras += 'PyQt6' }
        # The store's terminal interface needs textual, which UNI itself does not.
        if ((Test-Path -LiteralPath (Join-Path $storeApp 'tui.py')) -and -not ($extras -match '^textual')) { $extras += 'textual' }

        Write-Step "Installing uni into $venv"
        New-Environment $pythons $source $extras
        Write-Step 'Checking the new installation'
        Test-Environment $extras

        Write-Step 'Switching to the new installation'
        Wait-NothingRunning
        $undo = Switch-Environment
        try {
            [void][IO.Directory]::CreateDirectory($bin)
            foreach ($name in 'uni', 'uni-cli') {
                if (-not (Test-Path -LiteralPath (Join-Path $venv "Scripts\$name.exe"))) { continue }    # releases up to 0.5 have no uni-cli
                Write-Shim (Join-Path $bin "$name.cmd") "@echo off`r`n`"%~dp0..\venv\Scripts\$name.exe`" %*`r`n"
            }
            Write-Shim (Join-Path $bin 'sunstore.cmd') "@call `"%~dp0uni.cmd`" %*`r`n"
            $check = Invoke-Native (Join-Path $venv 'Scripts\python.exe') @('-I', '-c', 'import uni.cli')
            if ($check.Code -ne 0) { throw "The installation does not work from ${venv}: $($check.Lines -join [Environment]::NewLine)" }
        } catch {
            Restore-Environment $undo
            throw
        }
        $state.Committed = $true

        foreach ($old in @(Get-ChildItem -LiteralPath $root -Directory -Force | Where-Object { $_.Name -match '^v-(old-)?[0-9a-f]{6}$' -and $_.Name -ne "v-$id" })) {
            Remove-Quietly $old.FullName
        }

        try {
            Add-UserPath $bin
        } catch {
            Write-Warning "Could not add $bin to your PATH ($_). Add it yourself in Windows settings."
        }
        if (($env:Path -split ';') -notcontains $bin) { $env:Path = "$env:Path;$bin" }

        Write-Step 'Scanning this system'
        $scan = Invoke-Native (Join-Path $venv 'Scripts\uni.exe') @('scan', '--write')
        foreach ($line in $scan.Lines) { Write-Host $line }
        if ($scan.Code -ne 0) {
            Write-Warning "uni is installed, but the system scan failed (exit code $($scan.Code)). Run 'uni scan --write' later. Log: $log"
            Write-Log 'WARNING: the system scan failed'
        }

        Write-Host ''
        Write-Host 'uni is installed. Try:  uni options    (or: sunstore options)'
        Write-Log 'finished successfully'
        $global:LASTEXITCODE = 0
    } catch {
        $problem = "$($_.Exception.Message)"
        Write-Log "FAILED at step '$($state.Step)': $problem"
        Write-Log "$($_.ScriptStackTrace)"
        $outcome = 'The previous installation, if there was one, was left as it was.'
        if ($state.Committed) { $outcome = 'The new version is installed, but setup did not finish.' }
        throw "uni installation failed at step '$($state.Step)': $problem`n$outcome`nLog: $log"
    } finally {
        if (-not $state.Committed -and (Test-Path -LiteralPath $staged)) {
            $link = Get-Item -LiteralPath $venv -Force -ErrorAction SilentlyContinue
            if (-not ($link -and "$($link.Target)" -like "*v-$id*")) { Remove-Quietly $staged }
        }
        if (Test-Path -LiteralPath $downloads) { Remove-Quietly $downloads }
        foreach ($name in @($saved.Keys)) { Set-Item -LiteralPath "env:$name" -Value $saved[$name] }
        if ($oldEncoding) { try { [Console]::OutputEncoding = $oldEncoding } catch { } }
    }
}
