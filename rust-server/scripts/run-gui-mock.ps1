#requires -Version 5.1
<#
.SYNOPSIS
    Launches the ORIGINAL WPF GUI (SdrScanServerGui.exe) from an isolated test kit
    and verifies that the GUI starts the RUST sdrscan-server.exe in mock mode.

.DESCRIPTION
    Test kit layout (same as installer/windows/server.iss):
        <KitDir>\SdrScanServerGui.exe     original WPF GUI (single-file publish)
        <KitDir>\sdrscan-server.exe      Rust server (refreshed from target\release at start)
        <KitDir>\rtl_tcp.exe, librtlsdr.dll, libusb-1.0.dll, libwinpthread-1.dll,
                libhackrf.dll, sdr_dsp.dll, zadig.exe, README*.txt, LICENSE, THIRD-PARTY-NOTICES.md
        <KitDir>\dsd-fme\*               DSD-FME runtime (same subfolder as the installer)
        <KitDir>\home\config.json        isolated server config (backend "mock", port 47493)
        <KitDir>\home\server-gui.json    isolated GUI settings (auto_start, close_action "exit")
        <KitDir>\home\state.json         written every second by the Rust server
        <KitDir>\home\data\...           sqlite DB, profile.json, audio, etc.
        <KitDir>\run\gui.pid.json        PIDs of the instance this script started
        <KitDir>\run\logs\run-*.log      log of THIS script (the WPF GUI writes no log file)

    The GUI resolves its home from SDRSCAN_GUI_HOME (Models.cs AppPaths.ResolveDir).
    This script sets SDRSCAN_GUI_HOME and SDRSCAN_HOME to <KitDir>\home for the GUI
    process only, so the real %LOCALAPPDATA%\SdrScan settings are never touched.
    The GUI then launches <its own dir>\sdrscan-server.exe with:
        SDRSCAN_CONFIG=<home>\config.json
        SDRSCAN_STATE=<home>\state.json
        SDRSCAN_BACKEND=mock (from the "Demo mode" checkbox, driven by config.json backend)
        SDRSCAN_RTL_TCP_PORT=1234
        SDRSCAN_AUTO_RTL=1
        WorkingDirectory = GUI directory, CreateNoWindow = true, stdout/stderr redirected
    and displays the child's stdout/stderr in its in-window LogBox (AppendLog).

    STOPPING: this script only terminates processes whose executable path is inside
    <KitDir> (the kit's own GUI / server copies). It never kills other SdrScanServerGui
    or sdrscan-server processes (e.g. the original install in D:\sdrscan or a user's).

    NOTE: other agents may be rebuilding D:\sdrscan-rust\rust-server\target\release at
    the same time. At start the script copies target\release\sdrscan-server.exe into
    the kit (via temp file + hash check). If the source is locked/being written, the
    existing kit copy is used and a warning is printed. A locked target file never
    blocks the test because the kit copy is the one that runs.

.PARAMETER Stop
    Stop the kit GUI and server started by a previous run of this script, then exit.

.PARAMETER Port
    Loopback port for the isolated server (default 47493; written into config.json).

.PARAMETER WaitSeconds
    How long to wait for the GUI -> server -> health/state startup (default 20).

.PARAMETER SkipExeRefresh
    Do not refresh <KitDir>\sdrscan-server.exe from target\release; use the kit copy.

.PARAMETER StopAfterCheck
    Stop the kit GUI/server after the checks (default leaves them running).

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File D:\sdrscan-rust\rust-server\scripts\run-gui-mock.ps1
    powershell -NoProfile -ExecutionPolicy Bypass -File D:\sdrscan-rust\rust-server\scripts\run-gui-mock.ps1 -Stop
#>
[CmdletBinding()]
param(
    [string]$KitDir = 'D:\sdrscan-rust\rust-gui-test',
    [int]$Port = 47493,
    [int]$WaitSeconds = 20,
    [switch]$Stop,
    [switch]$SkipExeRefresh,
    [switch]$StopAfterCheck
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

# ---------------------------------------------------------------------------
# paths
# ---------------------------------------------------------------------------
$script:Root       = Split-Path -Parent $PSScriptRoot                     # ...\rust-server
$script:RustExe    = Join-Path $script:Root 'target\release\sdrscan-server.exe'
$script:VendorDir  = Join-Path (Split-Path -Parent $script:Root) 'vendor' # D:\sdrscan-rust\vendor
$script:OrigDist   = 'D:\sdrscan'
$script:GuiSource  = Join-Path $script:OrigDist 'dist\windows\server-gui-build\SdrScanServerGui.exe'
$script:KitGui     = Join-Path $KitDir 'SdrScanServerGui.exe'
$script:KitServer  = Join-Path $KitDir 'sdrscan-server.exe'
$script:GuiHome    = Join-Path $KitDir 'home'
$script:ConfigPath = Join-Path $script:GuiHome 'config.json'
$script:GuiCfgPath = Join-Path $script:GuiHome 'server-gui.json'
$script:StatePath  = Join-Path $script:GuiHome 'state.json'
$script:RunDir     = Join-Path $KitDir 'run'
$script:PidFile    = Join-Path $script:RunDir 'gui.pid.json'
$script:LogFile    = $null
$script:Results    = New-Object System.Collections.ArrayList

# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
function Write-TextNoBom {
    param([string]$Path, [string]$Text)
    $dir = Split-Path -Parent $Path
    if ($dir) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
    [System.IO.File]::WriteAllText($Path, $Text, (New-Object System.Text.UTF8Encoding($false)))
}

function Say {
    param([string]$Message = '')
    Write-Host $Message
    if ($script:LogFile) {
        try { Add-Content -LiteralPath $script:LogFile -Value $Message -Encoding UTF8 } catch {}
    }
}

function Add-Check {
    param([string]$Name, [bool]$Ok, [string]$Detail = '')
    [void]$script:Results.Add([pscustomobject]@{ Name = $Name; Ok = $Ok; Detail = $Detail })
    $tag = if ($Ok) { '[PASS]' } else { '[FAIL]' }
    $line = "$tag $Name"
    if ($Detail) { $line += " -- $Detail" }
    Say $line
}

function Test-SamePath {
    param([string]$A, [string]$B)
    if (-not $A -or -not $B) { return $false }
    try {
        $fa = [IO.Path]::GetFullPath($A).TrimEnd('\')
        $fb = [IO.Path]::GetFullPath($B).TrimEnd('\')
        return ($fa.ToLowerInvariant() -eq $fb.ToLowerInvariant())
    } catch { return $false }
}

function Get-ProcessPathSafe {
    param([int]$ProcessId)
    $p = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
    if (-not $p) { return $null }
    try { return $p.Path } catch { return $null }
}

function Get-KitChildren {
    param([int]$ParentPid)
    $list = @()
    try {
        $list = @(Get-CimInstance Win32_Process -Filter "ParentProcessId = $ParentPid" -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -ieq 'sdrscan-server.exe' })
    } catch {}
    return $list
}

# ---------------------------------------------------------------------------
# stop only processes that belong to THIS kit
# ---------------------------------------------------------------------------
function Stop-KitInstance {
    param([string]$Reason = 'stop')
    $stopped = New-Object System.Collections.ArrayList

    $guiPids = New-Object System.Collections.ArrayList
    if (Test-Path -LiteralPath $script:PidFile) {
        try {
            $meta = Get-Content -LiteralPath $script:PidFile -Raw | ConvertFrom-Json
            if ($meta.guiPid) { [void]$guiPids.Add([int]$meta.guiPid) }
        } catch {}
    }
    # Any SdrScanServerGui.exe running from the kit copy (never from any other path)
    foreach ($p in @(Get-Process -Name 'SdrScanServerGui' -ErrorAction SilentlyContinue)) {
        $pp = $null
        try { $pp = $p.Path } catch {}
        if ($pp -and (Test-SamePath $pp $script:KitGui)) { [void]$guiPids.Add([int]$p.Id) }
    }
    $guiPids = @($guiPids | Sort-Object -Unique)

    foreach ($gid in $guiPids) {
        $gp = Get-Process -Id $gid -ErrorAction SilentlyContinue
        if (-not $gp) { continue }
        $gpPath = $null
        try { $gpPath = $gp.Path } catch {}
        if ($gp.ProcessName -ne 'SdrScanServerGui' -or -not (Test-SamePath $gpPath $script:KitGui)) {
            Say "stop: skip pid $gid ($($gp.ProcessName)) - not the kit GUI"
            continue
        }
        $childPids = @(Get-KitChildren -ParentPid $gid | ForEach-Object { [int]$_.ProcessId })
        $closed = $false
        try { $closed = $gp.CloseMainWindow() } catch {}
        if ($closed) { [void]$gp.WaitForExit(6000) }
        if (-not $gp.HasExited) {
            try { $gp.Kill() } catch {}
            [void]$gp.WaitForExit(3000)
        }
        [void]$stopped.Add("GUI pid $gid")
        foreach ($cid in $childPids) {
            $cp = Get-Process -Id $cid -ErrorAction SilentlyContinue
            if ($cp) {
                $cpp = $null
                try { $cpp = $cp.Path } catch {}
                if (Test-SamePath $cpp $script:KitServer) {
                    try { Stop-Process -Id $cid -Force -ErrorAction Stop; [void]$stopped.Add("server pid $cid (child)") } catch {}
                }
            }
        }
    }

    # Orphaned kit server processes (only the kit's own sdrscan-server.exe path)
    foreach ($p in @(Get-Process -Name 'sdrscan-server' -ErrorAction SilentlyContinue)) {
        $pp = $null
        try { $pp = $p.Path } catch {}
        if ($pp -and (Test-SamePath $pp $script:KitServer)) {
            try { Stop-Process -Id $p.Id -Force -ErrorAction Stop; [void]$stopped.Add("server pid $($p.Id) (kit exe)") } catch {}
        }
    }

    if (Test-Path -LiteralPath $script:PidFile) {
        Remove-Item -LiteralPath $script:PidFile -Force -ErrorAction SilentlyContinue
    }
    return @($stopped)
}

if (-not (Test-Path -LiteralPath $KitDir)) {
    if ($Stop) { Write-Host "Kit folder $KitDir does not exist; nothing to stop."; exit 0 }
    New-Item -ItemType Directory -Force -Path $KitDir | Out-Null
}
foreach ($d in @($script:RunDir, (Join-Path $script:RunDir 'logs'))) {
    New-Item -ItemType Directory -Force -Path $d | Out-Null
}
$script:LogFile = Join-Path $script:RunDir ("logs\run-{0}.log" -f (Get-Date -Format 'yyyyMMdd-HHmmss'))

# ---------------------------------------------------------------------------
# -Stop mode
# ---------------------------------------------------------------------------
if ($Stop) {
    Say "Stopping kit instance in $KitDir ..."
    $stopped = @(Stop-KitInstance -Reason 'stop')
    if ($stopped.Count -eq 0) {
        Say "Nothing to stop (no kit GUI/server running, or pid file gone)."
    } else {
        foreach ($s in $stopped) { Say "Stopped $s" }
    }
    exit 0
}

# ---------------------------------------------------------------------------
# provisioning: kit files (installer layout), isolated home, config
# ---------------------------------------------------------------------------
Say "=== SDR Scan GUI + Rust server (mock) test ==="
Say "kit dir : $KitDir"
Say "log file: $($script:LogFile)"
Say "time    : $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')"

# Stop a previous instance started by this script (safe: kit paths only)
$prev = @(Stop-KitInstance -Reason 'restart')
if ($prev.Count -gt 0) {
    Say "Previous kit instance stopped: $($prev -join ', ')"
}

foreach ($d in @($KitDir, (Join-Path $KitDir 'dsd-fme'), $script:GuiHome, (Join-Path $script:GuiHome 'data'),
        (Join-Path $script:GuiHome 'iq'), $script:RunDir, (Join-Path $script:RunDir 'logs'))) {
    New-Item -ItemType Directory -Force -Path $d | Out-Null
}

function Copy-IfMissing {
    param([string]$From, [string]$To)
    if ((Test-Path -LiteralPath $From) -and -not (Test-Path -LiteralPath $To)) {
        Copy-Item -LiteralPath $From -Destination $To -Force
    }
}

# GUI: original WPF single-file exe from the Windows dist
if (-not (Test-Path -LiteralPath $script:KitGui)) {
    if (-not (Test-Path -LiteralPath $script:GuiSource)) { throw "GUI exe not found: $($script:GuiSource)" }
    Say "Copying original GUI exe -> $($script:KitGui)"
    Copy-Item -LiteralPath $script:GuiSource -Destination $script:KitGui -Force
}

# Native helpers, same layout as installer/windows/server.iss:
#   vendor\windows-rtlsdr\*  -> app root
#   vendor\windows-hackrf\*  -> app root
#   vendor\windows-dsd-fme\* -> app\dsd-fme
#   sdr_dsp.dll              -> app root
$vendorCopies = @(
    @{ From = Join-Path $script:VendorDir 'windows-rtlsdr';   To = $KitDir },
    @{ From = Join-Path $script:VendorDir 'windows-hackrf';   To = $KitDir },
    @{ From = Join-Path $script:VendorDir 'windows-dsd-fme';  To = (Join-Path $KitDir 'dsd-fme') },
    @{ From = (Join-Path $script:VendorDir 'windows-dsp\sdr_dsp.dll'); To = (Join-Path $KitDir 'sdr_dsp.dll') }
)
foreach ($vc in $vendorCopies) {
    if (Test-Path -LiteralPath $vc.From) {
        if (Test-Path -LiteralPath $vc.From -PathType Container) {
            foreach ($f in @(Get-ChildItem -LiteralPath $vc.From -File -ErrorAction SilentlyContinue)) {
                Copy-IfMissing -From $f.FullName -To (Join-Path $vc.To $f.Name)
            }
        } else {
            Copy-IfMissing -From $vc.From -To $vc.To
        }
    }
}
Copy-IfMissing -From (Join-Path $script:OrigDist 'LICENSE') -To (Join-Path $KitDir 'LICENSE')
Copy-IfMissing -From (Join-Path $script:OrigDist 'THIRD-PARTY-NOTICES.md') -To (Join-Path $KitDir 'THIRD-PARTY-NOTICES.md')

# Rust server exe: refresh from target\release into the kit (never run target\release directly)
function Update-KitServerExe {
    if ($SkipExeRefresh) {
        if (-not (Test-Path -LiteralPath $script:KitServer)) { throw "Kit server exe missing and -SkipExeRefresh set: $($script:KitServer)" }
        Say "server exe: refresh skipped (-SkipExeRefresh); using kit copy ($((Get-Item $script:KitServer).Length) bytes)"
        return
    }
    if (-not (Test-Path -LiteralPath $script:RustExe)) {
        if (Test-Path -LiteralPath $script:KitServer) {
            Say "WARNING: $($script:RustExe) not found; using existing kit copy"
            return
        }
        throw "Rust server exe not found: $($script:RustExe)"
    }
    $tmp = "$($script:KitServer).new"
    $ok = $false
    $hash = ''
    for ($attempt = 1; $attempt -le 4 -and -not $ok; $attempt++) {
        try {
            Copy-Item -LiteralPath $script:RustExe -Destination $tmp -Force
            $h1 = (Get-FileHash -LiteralPath $script:RustExe -Algorithm SHA256).Hash
            $h2 = (Get-FileHash -LiteralPath $tmp -Algorithm SHA256).Hash
            $len = (Get-Item -LiteralPath $tmp).Length
            if ($h1 -eq $h2 -and $len -gt 500000) { $ok = $true; $hash = $h2 }
            else { Start-Sleep -Milliseconds 500 }
        } catch {
            Start-Sleep -Milliseconds 600
        }
    }
    if ($ok) {
        Move-Item -LiteralPath $tmp -Destination $script:KitServer -Force
        $srcTime = (Get-Item -LiteralPath $script:RustExe).LastWriteTime.ToString('yyyy-MM-dd HH:mm:ss')
        Say "server exe: refreshed from target\release (sha256 $($hash.Substring(0, 16))..., $([math]::Round((Get-Item $script:KitServer).Length / 1MB, 2)) MB, built $srcTime)"
    } else {
        Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
        if (Test-Path -LiteralPath $script:KitServer) {
            $kitTime = (Get-Item -LiteralPath $script:KitServer).LastWriteTime.ToString('yyyy-MM-dd HH:mm:ss')
            Say "WARNING: target\release\sdrscan-server.exe is locked/being rebuilt; using existing kit copy ($((Get-Item $script:KitServer).Length) bytes, from $kitTime). Re-run later to pick up the newest build."
        } else {
            throw "Cannot copy $($script:RustExe) and no kit copy exists."
        }
    }
}
Update-KitServerExe

# Isolated home: config.json (backend mock) and server-gui.json (auto-start, exit on close)
$config = [ordered]@{
    host                = '127.0.0.1'
    port                = $Port
    backend             = 'mock'
    rtl_tcp_host        = '127.0.0.1'
    rtl_tcp_port        = 1234
    rtl_gain            = 'auto'
    auto_rtl_tcp        = $true
    rtl_sample_rate     = 240000
    multi_overlap_percent = 25
    data_dir            = (Join-Path $script:GuiHome 'data')
    iq_recordings_dir   = (Join-Path $script:GuiHome 'iq')
    retention_hours     = 72
    max_record_seconds  = 300
}
Write-TextNoBom -Path $script:ConfigPath -Text (($config | ConvertTo-Json -Depth 5) + "`n")

$guiSettings = [ordered]@{
    mock         = $true
    sdrplay      = $false
    auto_start   = $true
    auto_rtl     = $true
    close_action = 'exit'
}
Write-TextNoBom -Path $script:GuiCfgPath -Text (($guiSettings | ConvertTo-Json -Depth 5) + "`n")

# Clean previous run artifacts in the isolated home
foreach ($f in @($script:StatePath, (Join-Path $script:GuiHome 'state.tmp'))) {
    if (Test-Path -LiteralPath $f) { Remove-Item -LiteralPath $f -Force -ErrorAction SilentlyContinue }
}

# Port must be free before we start
$listener = $null
try {
    $listener = New-Object System.Net.Sockets.TcpListener([System.Net.IPAddress]::Loopback, $Port)
    $listener.Start()
    $listener.Stop()
} catch {
    $owner = ''
    try {
        $c = Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($c) { $owner = " (owned by pid $($c.OwningProcess) $((Get-Process -Id $c.OwningProcess -ErrorAction SilentlyContinue).ProcessName))" }
    } catch {}
    Say "FAIL port $Port is already in use$owner. Stop that process or pass -Port <other>."
    exit 1
}

# ---------------------------------------------------------------------------
# launch the GUI with a clean SDRSCAN_* environment pointing at the kit home
# ---------------------------------------------------------------------------
$envNames = @(Get-ChildItem Env: | Where-Object { $_.Name -like 'SDRSCAN_*' } | ForEach-Object { $_.Name })
foreach ($n in $envNames) { Remove-Item -LiteralPath "Env:$n" -ErrorAction SilentlyContinue }
$env:SDRSCAN_GUI_HOME = $script:GuiHome
$env:SDRSCAN_HOME     = $script:GuiHome

$launchTime = Get-Date
Say "Launching $($script:KitGui) --start (SDRSCAN_GUI_HOME=$($script:GuiHome))"
$gui = Start-Process -FilePath $script:KitGui -ArgumentList '--start' -WorkingDirectory $KitDir -PassThru
Say "GUI pid: $($gui.Id)"

Write-TextNoBom -Path $script:PidFile -Text (([ordered]@{
    guiPid    = $gui.Id
    port      = $Port
    kitDir    = $KitDir
    startedAt = $launchTime.ToString('o')
} | ConvertTo-Json -Depth 3) + "`n")

# ---------------------------------------------------------------------------
# wait for: GUI alive -> server child -> health -> state.json
# ---------------------------------------------------------------------------
$deadline = (Get-Date).AddSeconds($WaitSeconds)
$health = $null
$serverChild = $null
$guiExitedEarly = $false
do {
    Start-Sleep -Milliseconds 500
    $gui.Refresh()
    if ($gui.HasExited) { $guiExitedEarly = $true; break }
    $kids = @(Get-KitChildren -ParentPid $gui.Id)
    if ($kids.Count -gt 0) { $serverChild = $kids[0] }
    if ($serverChild -and (Test-Path -LiteralPath $script:StatePath)) {
        try {
            $health = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/health" -TimeoutSec 2 -UseBasicParsing
            if ($health) { break }
        } catch { $health = $null }
    }
} while ((Get-Date) -lt $deadline)

if ($guiExitedEarly) {
    Say "GUI exited early with code $($gui.ExitCode)."
}

# ---------------------------------------------------------------------------
# checks
# ---------------------------------------------------------------------------
# (a) GUI process running + window
$gui.Refresh()
$guiAlive = -not $gui.HasExited
$hwnd = [IntPtr]::Zero
$title = ''
if ($guiAlive) {
    $winDeadline = (Get-Date).AddSeconds(4)
    do {
        $gui.Refresh()
        $hwnd = $gui.MainWindowHandle
        $title = $gui.MainWindowTitle
        if ($hwnd -ne [IntPtr]::Zero) { break }
        Start-Sleep -Milliseconds 300
    } while ((Get-Date) -lt $winDeadline)
}
Add-Check -Name '(a) GUI process running' -Ok $guiAlive -Detail ("pid {0}, window handle 0x{1:X}, title '{2}'" -f $gui.Id, $hwnd.ToInt64(), $title)

# (b) Rust server child started by the GUI
$kids = @(Get-KitChildren -ParentPid $gui.Id)
$serverPid = 0
$serverPath = ''
$serverCmd = ''
if ($kids.Count -gt 0) {
    $serverChild = $kids[0]
    $serverPid = [int]$serverChild.ProcessId
    $serverCmd = [string]$serverChild.CommandLine
    $serverPath = [string]$serverChild.ExecutablePath
    if (-not $serverPath) { $serverPath = Get-ProcessPathSafe -ProcessId $serverPid }
}
$childOk = ($serverPid -ne 0) -and (Test-SamePath $serverPath $script:KitServer) -and ((Get-Process -Id $serverPid -ErrorAction SilentlyContinue) -ne $null)
Add-Check -Name '(b) Rust sdrscan-server.exe child started by GUI' -Ok $childOk -Detail $(if ($serverPid) { "pid $serverPid, parent $($gui.Id), exe $serverPath, cmdline '$serverCmd'" } else { 'no sdrscan-server.exe child found for GUI pid' })

# (c) /api/health
$healthOk = $false
$healthJson = ''
if ($health) {
    $healthOk = ($health.ok -eq $true) -and ($health.backend -eq 'mock')
    try { $healthJson = $health | ConvertTo-Json -Depth 8 } catch { $healthJson = "$health" }
} else {
    try {
        $health = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/health" -TimeoutSec 3 -UseBasicParsing
        $healthOk = ($health.ok -eq $true) -and ($health.backend -eq 'mock')
        $healthJson = $health | ConvertTo-Json -Depth 8
    } catch { Say "health request failed: $($_.Exception.Message)" }
}
Add-Check -Name "(c) GET http://127.0.0.1:$Port/api/health ok + backend mock" -Ok $healthOk -Detail $(if ($health) { "ok=$($health.ok) backend=$($health.backend) version=$($health.version) engine=$($health.engine)" } else { 'no response' })
if ($healthJson) {
    Say "--- /api/health ---"
    foreach ($l in ($healthJson -split "`r?`n")) { Say $l }
    Say "--- end /api/health ---"
}

# (d) state.json written and kept updated by the Rust server
$stateOk = $false
$stateDetail = 'state.json not found yet'
if (Test-Path -LiteralPath $script:StatePath) {
    try {
        $st1 = Get-Content -LiteralPath $script:StatePath -Raw | ConvertFrom-Json
        $u1 = [string]$st1.updated_at
        $w1 = (Get-Item -LiteralPath $script:StatePath).LastWriteTimeUtc
        $st2 = $st1; $u2 = $u1; $w2 = $w1
        $d2 = (Get-Date).AddSeconds(4)
        do {
            Start-Sleep -Milliseconds 400
            $st2 = Get-Content -LiteralPath $script:StatePath -Raw | ConvertFrom-Json
            $u2 = [string]$st2.updated_at
            $w2 = (Get-Item -LiteralPath $script:StatePath).LastWriteTimeUtc
        } while (($u2 -eq $u1 -or $w2 -le $w1) -and (Get-Date) -lt $d2)
        $fresh = $w2 -ge $launchTime.ToUniversalTime().AddSeconds(-2)
        $updated = ($u2 -ne $u1) -and ($w2 -gt $w1) -and -not [string]::IsNullOrWhiteSpace($u2)
        $devCount = 0
        $devDriver = ''
        if ($st2.devices) {
            $devCount = @($st2.devices).Count
            if ($devCount -gt 0) { $devDriver = [string]@($st2.devices)[0].driver }
        }
        $hasProfile = ($null -ne $st2.profile_data)
        $stateOk = $fresh -and $updated -and ($devCount -gt 0) -and $hasProfile
        $stateDetail = "path $($script:StatePath); state=$($st2.state) freq=$($st2.freq) mode=$($st2.mode) devices=$devCount($devDriver) profile_data=$hasProfile; updated_at $u1 -> $u2; write time $($w1.ToString('HH:mm:ss.fff')) -> $($w2.ToString('HH:mm:ss.fff')) UTC; fresh=$fresh updated=$updated"
    } catch {
        $stateDetail = "failed to parse/read state.json: $($_.Exception.Message)"
    }
}
Add-Check -Name '(d) state.json written and updated by Rust server' -Ok $stateOk -Detail $stateDetail

# (e) GUI log: WPF GUI has no log file; it pipes child stdout/stderr into the LogBox.
#     Try reading the live LogBox through UI Automation first; also/directly probe the
#     kit server banner by running the kit exe with the same environment.
function Get-GuiLogText {
    param([int]$GuiPid)
    try {
        Add-Type -AssemblyName UIAutomationClient -ErrorAction Stop
        Add-Type -AssemblyName UIAutomationTypes -ErrorAction Stop
        $rootEl = [System.Windows.Automation.AutomationElement]::RootElement
        $cond = New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::ProcessIdProperty, $GuiPid)
        $win = $rootEl.FindFirst([System.Windows.Automation.TreeScope]::Children, $cond)
        if (-not $win) { return $null }
        $logCond = New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::AutomationIdProperty, 'LogBox')
        $log = $win.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $logCond)
        if ($log) {
            try {
                $vp = $log.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
                if ($vp) { return [string]$vp.Current.Value }
            } catch {}
            try {
                $tp = $log.GetCurrentPattern([System.Windows.Automation.TextPattern]::Pattern)
                if ($tp) { return [string]$tp.DocumentRange.GetText(-1) }
            } catch {}
        }
        # Fallback: longest Edit control value in the window
        $editCond = New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
            [System.Windows.Automation.ControlType]::Edit)
        $edits = $win.FindAll([System.Windows.Automation.TreeScope]::Descendants, $editCond)
        $best = $null
        foreach ($el in $edits) {
            try {
                $vp = $el.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
                $val = [string]$vp.Current.Value
                if ($val -and ($null -eq $best -or $val.Length -gt $best.Length)) { $best = $val }
            } catch {}
        }
        return $best
    } catch {
        return $null
    }
}

function Invoke-BannerProbe {
    param([string]$ExpectedVersion)
    $probeHome = Join-Path $script:RunDir 'probe'
    New-Item -ItemType Directory -Force -Path $probeHome | Out-Null
    $probeCfg = Join-Path $probeHome 'config.json'
    Write-TextNoBom -Path $probeCfg -Text (([ordered]@{
        host              = '127.0.0.1'
        port              = $Port
        backend           = 'mock'
        rtl_tcp_host      = '127.0.0.1'
        rtl_tcp_port      = 1234
        rtl_gain          = 'auto'
        auto_rtl_tcp      = $true
        data_dir          = (Join-Path $probeHome 'data')
        iq_recordings_dir = (Join-Path $probeHome 'iq')
    } | ConvertTo-Json -Depth 4) + "`n")
    $probeListener = New-Object System.Net.Sockets.TcpListener([System.Net.IPAddress]::Loopback, 0)
    $probeListener.Start()
    $freePort = $probeListener.LocalEndpoint.Port
    $probeListener.Stop()

    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $script:KitServer
    $psi.WorkingDirectory = $KitDir
    $psi.UseShellExecute = $false
    $psi.RedirectStandardError = $true
    $psi.RedirectStandardOutput = $true
    $psi.CreateNoWindow = $true
    # same variables the GUI passes to its child, plus loopback-only probe port
    $psi.EnvironmentVariables['SDRSCAN_HOME'] = $probeHome
    $psi.EnvironmentVariables['SDRSCAN_CONFIG'] = $probeCfg
    $psi.EnvironmentVariables['SDRSCAN_STATE'] = (Join-Path $probeHome 'state.json')
    $psi.EnvironmentVariables['SDRSCAN_BACKEND'] = 'mock'
    $psi.EnvironmentVariables['SDRSCAN_RTL_TCP_PORT'] = '1234'
    $psi.EnvironmentVariables['SDRSCAN_AUTO_RTL'] = '1'
    $psi.EnvironmentVariables['SDRSCAN_PORT'] = "$freePort"
    $psi.EnvironmentVariables['SDRSCAN_HOST'] = '127.0.0.1'

    $p = [System.Diagnostics.Process]::Start($psi)
    $errTask = $p.StandardError.ReadToEndAsync()
    $outTask = $p.StandardOutput.ReadToEndAsync()
    Start-Sleep -Milliseconds 2800
    if (-not $p.HasExited) { try { $p.Kill() } catch {} }
    [void]$p.WaitForExit(3000)
    $errText = ''
    $outText = ''
    try { $errText = [string]$errTask.Result } catch {}
    try { $outText = [string]$outTask.Result } catch {}
    $banner = ''
    $m = [regex]::Match($errText, 'SDR Scan\s+\S+\s*\|\s*backend=[^\r\n]*')
    if ($m.Success) { $banner = $m.Value }
    $crashPat = "panicked at|thread 'main' panicked|cannot bind|cannot open|\[server\] error|Unhandled exception"
    $crash = [regex]::IsMatch($errText + "`n" + $outText, $crashPat)
    return [pscustomobject]@{
        Banner     = $banner
        Expected   = $ExpectedVersion
        Crash      = $crash
        Stderr     = $errText
        Stdout     = $outText
        ExitCode   = $p.ExitCode
    }
}

$expectedVersion = if ($health -and $health.version) { [string]$health.version } else { '0.2.6a' }
$verPat = [regex]::Escape($expectedVersion)
$bannerPat = "SDR Scan\s+$verPat\s*\|\s*backend=mock"
$crashPat = "panicked at|thread 'main' panicked|cannot bind|cannot open|\[server\] error|Unhandled exception"

$probe = Invoke-BannerProbe -ExpectedVersion $expectedVersion
$uiaError = ''
$guiLogText = $null
if ($guiAlive) { $guiLogText = Get-GuiLogText -GuiPid $gui.Id }
if ($guiLogText) {
    $bannerInGui = [regex]::IsMatch($guiLogText, $bannerPat)
    $crashInGui = [regex]::IsMatch($guiLogText, $crashPat)
    $guiLogLines = @($guiLogText -split "`r?`n" | Where-Object { $_ -match 'SDR Scan|devices:|server on|LAN address|config:' } | ForEach-Object { $_.Trim() })
    $snippet = ($guiLogLines | Select-Object -First 6) -join ' || '
    Add-Check -Name '(e) GUI LogBox shows Rust startup banner, no crash text' -Ok ($bannerInGui -and -not $crashInGui) -Detail "read live WPF LogBox via UI Automation; banner=$bannerInGui crashText=$crashInGui; lines: $snippet"
} else {
    $uiaError = 'UI Automation could not read LogBox (window not accessible / not found)'
    Add-Check -Name '(e1) GUI LogBox read via UI Automation' -Ok $false -Detail "$uiaError; GUI writes no log file (AppendLog only appends to the in-window LogBox), so the banner is verified by direct probe below"
}
Add-Check -Name '(e2) Rust startup banner (direct probe, same env GUI passes)' -Ok (($probe.Banner -match $bannerPat) -and -not $probe.Crash) -Detail $(if ($probe.Banner) { "banner: '$($probe.Banner)' crashText=$($probe.Crash)" } else { "banner not found; crashText=$($probe.Crash); stderr: $((($probe.Stderr -split "`r?`n") | Select-Object -First 4) -join ' | ')" })
if ($probe.Stderr) {
    Say "--- probe stderr (first lines) ---"
    foreach ($l in (@($probe.Stderr -split "`r?`n") | Select-Object -First 8)) { if ($l) { Say $l } }
    Say "--- end probe stderr ---"
}

# ---------------------------------------------------------------------------
# summary
# ---------------------------------------------------------------------------
Say ''
Say '=== SUMMARY ==='
$coreFail = 0
foreach ($r in $script:Results) {
    $tag = if ($r.Ok) { 'PASS' } else { 'FAIL' }
    Say ("{0}  {1}" -f $tag, $r.Name)
    if (-not $r.Ok) { $coreFail++ }
}
$overall = ($coreFail -eq 0)
Say ''
Say ("OVERALL: {0} ({1} checks, {2} failed)" -f $(if ($overall) { 'PASS' } else { 'FAIL' }), $script:Results.Count, $coreFail)
Say "kit home   : $($script:GuiHome)"
Say "state file : $($script:StatePath)"
Say "script log : $($script:LogFile)"
Say "health URL : http://127.0.0.1:$Port/api/health"

if ($StopAfterCheck) {
    $stopped = @(Stop-KitInstance -Reason 'stop-after-check')
    Say ''
    Say "Stopped after check: $($stopped -join ', ')"
    exit $(if ($overall) { 0 } else { 1 })
}

if ($guiAlive) {
    Say ''
    Say "LEFT RUNNING: GUI pid $($gui.Id)$(if ($serverPid) { ", Rust server pid $serverPid" }) -- look at the window on the desktop."
    Say 'Stop them with:'
    Say "  powershell -NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Stop"
    Say '(Only processes running from the kit folder are stopped; other SDR Scan processes are never touched.)'
}
exit $(if ($overall) { 0 } else { 1 })
