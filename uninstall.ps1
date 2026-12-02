# uni uninstaller for Windows. Run in PowerShell:
#
#   irm https://raw.githubusercontent.com/tak0dan/UNI-pkg-manager/main/uninstall.ps1 | iex
#
# Removes %LOCALAPPDATA%\uni (environment, commands, logs, downloads), its PATH entry, and
# uni's caches and state. Stops if Sunshine Store is installed (use the store's uninstaller).
#
# Your settings are kept:      %USERPROFILE%\.config\uni  and  %USERPROFILE%\.config\sunshine-store
#                              (or under XDG_CONFIG_HOME, and the file named by UNI_CONFIG)
# So is what you installed through uni or the store: your programs, wallpapers in
# Pictures\Sunshine Wallpapers with their record in .local\share\sunshine-store, widget
# startup entries, and Python itself. pip's shared cache is not touched.
# Safe to run twice and after a partial installation. No administrator rights are needed.
#
# This file must stay pure ASCII and must never call `exit` (it runs through `irm | iex`).

& {
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'
    $withStore = $false

    foreach ($name in 'LOCALAPPDATA', 'USERPROFILE') {
        $value = [Environment]::GetEnvironmentVariable($name)
        if (-not $value -or -not [IO.Path]::IsPathRooted($value)) { throw "Nothing was removed: the $name environment variable is not set." }
    }

    $lines = New-Object 'System.Collections.Generic.List[string]'
    $state = @{ Step = 'Preparing' }
    $uniRoot = Join-Path $env:LOCALAPPDATA 'uni'
    $storeRoot = Join-Path $env:LOCALAPPDATA 'sunshine-store'
    $app = Join-Path $storeRoot 'app'
    $bin = Join-Path $uniRoot 'bin'
    $id = [guid]::NewGuid().ToString('N').Substring(0, 6)

    function Write-Log([string]$text) { $lines.Add(('{0} {1}' -f (Get-Date -Format 's'), $text)) }
    function Write-Step([string]$text) { $state.Step = $text; Write-Host "==> $text"; Write-Log "==> $text" }
    function Write-Note([string]$text) { Write-Host "    $text"; Write-Log "    $text" }

    # The user's folders as uni sees them: the XDG variable when it is set, and the default.
    function Get-UserBase([string]$variable, [string]$fallback) {
        $bases = @(Join-Path $env:USERPROFILE $fallback)
        $custom = [Environment]::GetEnvironmentVariable($variable)
        if ($custom) {
            if ([IO.Path]::IsPathRooted($custom)) { $bases += $custom } else { Write-Note "$variable is not a full path; folders under it are not touched." }
        }
        $bases | Select-Object -Unique
    }

    function Get-FullName([string]$path) { return [IO.Path]::GetFullPath($path).TrimEnd('\') }

    # The last line of defence: only a folder with one of our names, directly inside one of the
    # known folders, which is not a drive root, can ever be deleted.
    function Assert-Deletable([string]$path, [string[]]$parents, [string]$namePattern) {
        if (-not $path -or -not [IO.Path]::IsPathRooted($path)) { throw "Refusing to delete '$path': not a full path." }
        $full = Get-FullName $path
        $leaf = [IO.Path]::GetFileName($full)
        if ($leaf -notmatch $namePattern) { throw "Refusing to delete '$full': unexpected name." }
        $parent = [IO.Path]::GetDirectoryName($full)
        if (-not $parent) { throw "Refusing to delete '$full': it has no parent folder." }
        $parent = $parent.TrimEnd('\')
        if ($parent -eq ([IO.Path]::GetPathRoot($full)).TrimEnd('\')) { throw "Refusing to delete '$full': it is directly in the root of a drive." }
        foreach ($allowed in $parents) {
            if ($allowed -and [IO.Path]::IsPathRooted($allowed) -and ((Get-FullName $allowed) -eq $parent)) { return }
        }
        throw "Refusing to delete '$full': it is outside the known folders."
    }

    function Test-Inside([string]$path, [string]$folder) {
        return ($path.TrimEnd('\') + '\').StartsWith($folder.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)
    }

    # Deletes without ever following a junction or a symbolic link, and never deletes anything
    # listed in $keep. Returns $true when something had to stay.
    function Remove-Tree([string]$path, [string[]]$keep) {
        foreach ($kept in $keep) { if ($kept -and (Test-Inside $path $kept)) { return $true } }
        $item = Get-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue
        if (-not $item) { return $false }
        $isLink = [bool]($item.Attributes -band [IO.FileAttributes]::ReparsePoint)
        if ($item.PSIsContainer) {
            $stays = $false
            if (-not $isLink) {
                foreach ($child in (New-Object IO.DirectoryInfo $item.FullName).GetFileSystemInfos()) {
                    if (Remove-Tree $child.FullName $keep) { $stays = $true }
                }
            }
            if (-not $stays) {
                if (-not $isLink) { $item.Attributes = [IO.FileAttributes]::Directory }    # clears read-only
                [IO.Directory]::Delete($item.FullName, $false)
            }
            return $stays
        }
        if (-not $isLink) { [IO.File]::SetAttributes($item.FullName, [IO.FileAttributes]::Normal) }
        [IO.File]::Delete($item.FullName)
        return $false
    }

    function Remove-WithRetry([string]$path, [string[]]$keep) {
        for ($try = 1; $try -le 5; $try++) {
            try {
                if (Remove-Tree $path $keep) { Write-Note "kept your files inside $path" }
                return $true
            } catch {
                Write-Log "removing $path, attempt ${try}: $_"
                if ($try -eq 5) { Write-Note "could not remove ${path}: $_" } else { Start-Sleep -Seconds 2 }
            }
        }
        return $false
    }

    function Get-BlockingProcess {
        $inside = @("$uniRoot\venv\", "$uniRoot\v-")
        $mentioned = $inside + @("$app\")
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
            if (-not $hit -and $p.Name -match '^(python|pythonw|py|uni|sunstore)[0-9.]*(\.exe)?$') {
                foreach ($prefix in $mentioned) {
                    if ($line.IndexOf($prefix, [StringComparison]::OrdinalIgnoreCase) -ge 0) { $hit = $true }
                }
            }
            if (-not $hit) { continue }
            $program = 'a Python program that runs from uni'
            if ($line -match 'sunshine-store\\app\\app\.py') { $program = 'Sunshine Store' }
            elseif ($line -match '\\(uni|sunstore)(\.exe)?"?(\s|$)') { $program = 'uni (the terminal tool or terminal store)' }
            "$program [$($p.Name), process $($p.ProcessId)]"
        }
    }

    function Wait-NothingRunning {
        $limit = 60
        if ($env:UNI_CLOSE_WAIT -match '^\d{1,4}$') { $limit = [int]$env:UNI_CLOSE_WAIT }
        $clock = [Diagnostics.Stopwatch]::StartNew()
        $told = $false
        while ($true) {
            $running = @(Get-BlockingProcess)
            if ($running.Count -eq 0) { return }
            if ($clock.Elapsed.TotalSeconds -ge $limit) {
                throw "Close these programs, then run the uninstaller again: $($running -join '; '). Nothing was removed."
            }
            if (-not $told) {
                Write-Note "Please close: $($running -join '; ')"
                Write-Note "Waiting up to $limit seconds..."
                $told = $true
            }
            Start-Sleep -Seconds 2
        }
    }

    function Remove-UserPath([string]$folder) {
        $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment', $true)
        if (-not $key) { return }
        try {
            if (@($key.GetValueNames()) -notcontains 'Path') { return }
            $raw = [string]$key.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
            $kind = $key.GetValueKind('Path')
            $all = @($raw -split ';')
            $rest = @($all | Where-Object { [Environment]::ExpandEnvironmentVariables($_).TrimEnd('\') -ne $folder.TrimEnd('\') })
            if ($rest.Count -eq $all.Count) { return }
            $value = $rest -join ';'
            if ($value) { $key.SetValue('Path', $value, $kind) } else { $key.DeleteValue('Path') }
            Write-Note "removed $folder from your PATH"
        } finally {
            $key.Close()
        }
        [Environment]::SetEnvironmentVariable('UNI_ENV_REFRESH', '1', 'User')
        [Environment]::SetEnvironmentVariable('UNI_ENV_REFRESH', [NullString]::Value, 'User')
    }

    try {
        if (-not $withStore -and (Test-Path -LiteralPath (Join-Path $app 'app.py')) -and $env:UNI_UNINSTALL_ANYWAY -ne '1') {
            throw ("Sunshine Store is installed and cannot work without uni. To remove both, run the Sunshine Store uninstaller. " +
                "To remove only uni anyway, set `$env:UNI_UNINSTALL_ANYWAY = '1' first. Nothing was removed.")
        }

        $configBases = @(Get-UserBase 'XDG_CONFIG_HOME' '.config')
        $cacheBases = @(Get-UserBase 'XDG_CACHE_HOME' '.cache')
        $stateBases = @(Get-UserBase 'XDG_STATE_HOME' '.local\state')
        $dataBases = @(Get-UserBase 'XDG_DATA_HOME' '.local\share')

        # Never deleted: settings, and what you installed through uni or the store.
        $keep = @()
        foreach ($base in $configBases) { $keep += Join-Path $base 'uni'; $keep += Join-Path $base 'sunshine-store' }
        foreach ($base in $dataBases) { $keep += Join-Path $base 'sunshine-store' }
        if ($env:UNI_CONFIG -and [IO.Path]::IsPathRooted($env:UNI_CONFIG)) { $keep += $env:UNI_CONFIG }
        $keep += Join-Path $env:USERPROFILE 'Pictures\Sunshine Wallpapers'
        $keep = @($keep | ForEach-Object { Get-FullName $_ } | Select-Object -Unique)

        Write-Step 'Checking that uni and Sunshine Store are not running'
        Wait-NothingRunning

        # Install folders are renamed first. A rename works completely or not at all, so a file
        # that is in use stops the uninstaller before anything has been deleted.
        Write-Step 'Preparing the program folders'
        $folders = @($uniRoot)
        if ($withStore) { $folders += $storeRoot }
        foreach ($folder in $folders) { Assert-Deletable $folder @($env:LOCALAPPDATA) '^(uni|sunshine-store)$' }
        $targets = @()
        $renamed = @()
        try {
            foreach ($folder in $folders) {
                if (-not (Test-Path -LiteralPath $folder)) { continue }
                if (@($keep | Where-Object { Test-Inside $_ $folder }).Count -gt 0) {
                    $targets += $folder    # your settings are inside: delete around them, in place
                    continue
                }
                $new = "$folder-removing-$id"
                [IO.Directory]::Move($folder, $new)
                $renamed += , @($folder, $new)
                $targets += $new
            }
        } catch {
            $why = "$_"
            foreach ($pair in $renamed) { [IO.Directory]::Move($pair[1], $pair[0]) }
            throw "A program is using the installation. Close uni, Sunshine Store and any terminal opened in those folders, then try again. Nothing was removed. ($why)"
        }

        $failed = @()
        if ($withStore) {
            Write-Step 'Removing the Start menu entry'
            $programs = [Environment]::GetFolderPath('Programs', 'DoNotVerify')
            if (-not $programs -and $env:APPDATA) { $programs = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs' }
            if ($programs) {
                $link = Join-Path $programs 'Sunshine Store.lnk'
                Assert-Deletable $link @($programs) '^Sunshine Store\.lnk$'
                if (-not (Remove-WithRetry $link @())) { $failed += $link }
            }
        }

        Write-Step 'Removing the PATH entry'
        Remove-UserPath $bin
        $env:Path = (($env:Path -split ';') | Where-Object { $_.TrimEnd('\') -ne $bin }) -join ';'

        Write-Step 'Removing program files, logs and downloads'
        # Left behind by an earlier uninstall that could not finish.
        $leftName = '^uni-removing-[0-9a-f]{6}$'
        if ($withStore) { $leftName = '^(uni|sunshine-store)-removing-[0-9a-f]{6}$' }
        $targets += @(Get-ChildItem -LiteralPath $env:LOCALAPPDATA -Directory -Force -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -match $leftName } | ForEach-Object { $_.FullName })
        foreach ($target in @($targets | Select-Object -Unique)) {
            Assert-Deletable $target @($env:LOCALAPPDATA) '^(uni|sunshine-store)(-removing-[0-9a-f]{6})?$'
            if (-not (Remove-WithRetry $target $keep)) { $failed += $target }
        }

        Write-Step 'Removing caches and state'
        # uni's engine, terminal store included, writes all of these.
        $data = @()
        foreach ($base in $cacheBases) { $data += , @($base, 'uni'); $data += , @($base, 'sunshine-store') }
        foreach ($base in $stateBases) { $data += , @($base, 'uni') }
        foreach ($pair in $data) {
            $target = Join-Path $pair[0] $pair[1]
            if (-not (Test-Path -LiteralPath $target)) { continue }
            Assert-Deletable $target @($pair[0]) '^(uni|sunshine-store)$'
            if (-not (Remove-WithRetry $target $keep)) { $failed += $target }
        }

        # Temporary files that earlier versions of the installers could leave behind.
        $temp = [IO.Path]::GetTempPath().TrimEnd('\')
        if ($withStore) {
            foreach ($old in @(Get-ChildItem -LiteralPath $temp -Directory -Force -ErrorAction SilentlyContinue | Where-Object { $_.Name -match '^sunshine-store-[0-9a-f]{32}$' })) {
                Assert-Deletable $old.FullName @($temp) '^sunshine-store-[0-9a-f]{32}$'
                $null = Remove-WithRetry $old.FullName @()
            }
        }
        $oldSetup = Join-Path $temp 'python-setup.exe'
        if (Test-Path -LiteralPath $oldSetup) {
            # A common name: removed only when it really is the Python installer.
            $subject = ''
            try { $subject = "$((Get-AuthenticodeSignature -LiteralPath $oldSetup).SignerCertificate.Subject)" } catch { }
            if ($subject -match 'O=Python Software Foundation') {
                Assert-Deletable $oldSetup @($temp) '^python-setup\.exe$'
                $null = Remove-WithRetry $oldSetup @()
            }
        }

        if ($failed.Count -gt 0) { throw "These could not be removed: $($failed -join '; '). Restart Windows and run the uninstaller again." }

        Write-Host ''
        if ($withStore) { Write-Host 'Sunshine Store and uni are removed.' } else { Write-Host 'uni is removed.' }
        Write-Host 'Kept, if present (your settings, and what you installed through uni or the store):'
        foreach ($kept in $keep) { if (Test-Path -LiteralPath $kept) { Write-Host "    $kept" } }
        Write-Host 'Programs you installed with uni or the store are still installed. So is Python; if you do not'
        Write-Host 'need it for anything else, remove it in Windows Settings > Apps.'
        if ($env:APPDATA) {
            foreach ($entry in @(Get-ChildItem -LiteralPath (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Startup') -Filter 'uni-widget-*.cmd' -ErrorAction SilentlyContinue)) {
                Write-Host "A widget you switched on still starts with Windows: $($entry.FullName)"
            }
        }
        $global:LASTEXITCODE = 0
    } catch {
        $problem = "$($_.Exception.Message)"
        Write-Log "FAILED at step '$($state.Step)': $problem"
        Write-Log "$($_.ScriptStackTrace)"
        # The install folders may be gone already, so this log goes to the temporary folder.
        $log = Join-Path ([IO.Path]::GetTempPath()) 'uni-uninstall.log'
        try { [IO.File]::WriteAllLines($log, $lines.ToArray()) } catch { }
        throw "Uninstalling failed at step '$($state.Step)': $problem`nLog: $log"
    }
}
