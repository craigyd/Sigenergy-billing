# Deploy the bill dashboard to the Linux box, in a Docker container.
#
#   First time - moves your data across and retires the Windows service.
#   Run from an ADMINISTRATOR PowerShell (it has to stop the Windows service):
#
#       powershell -ExecutionPolicy Bypass -File .\deploy-linux.ps1 -Migrate
#
#   After a code change - ships the code only, never touches the data:
#
#       powershell -ExecutionPolicy Bypass -File .\deploy-linux.ps1
#
# Tell it where your Linux box is, either each time:
#
#       .\deploy-linux.ps1 -LinuxHost 192.168.1.50 -LinuxUser pi
#
# or once, in deploy-linux.local.ps1 beside this script (never published - it
# is in .gitignore), so a plain .\deploy-linux.ps1 is enough:
#
#       $DeployTarget = @{ LinuxHost = "192.168.1.50"; LinuxUser = "pi" }
#
# With an SSH key set up it runs without prompting. Without one, you are asked
# for your Linux password twice: once to copy, once to build.
# Plain ASCII on purpose - Windows PowerShell 5.1 misreads UTF-8 without a BOM.

param(
    [switch]$Migrate,
    [string]$LinuxHost,
    [string]$LinuxUser,
    [string]$RemotePath,
    [int]$Port
)

$ErrorActionPreference = "Stop"

# -- Where to deploy: the command line wins, then deploy-linux.local.ps1 -----
$DeployTarget = @{}
$localSettings = Join-Path $PSScriptRoot "deploy-linux.local.ps1"
if (Test-Path $localSettings) { . $localSettings }
if (-not $LinuxHost)  { $LinuxHost  = $DeployTarget.LinuxHost }
if (-not $LinuxUser)  { $LinuxUser  = $DeployTarget.LinuxUser }
if (-not $RemotePath) { $RemotePath = $(if ($DeployTarget.RemotePath) { $DeployTarget.RemotePath } else { "/opt/sigen-bill-app" }) }
if (-not $Port)       { $Port       = $(if ($DeployTarget.Port) { [int]$DeployTarget.Port } else { 5050 }) }
$ServiceName = "SigenBillDashboard"
if (-not $LinuxHost -or -not $LinuxUser) {
    Write-Host "Tell it where your Linux box is:" -ForegroundColor Red
    Write-Host "    .\deploy-linux.ps1 -LinuxHost <address> -LinuxUser <user>"
    Write-Host "or set them once in deploy-linux.local.ps1 - see the top of this script."
    exit 1
}
# ---------------------------------------------------------------------------

. (Join-Path $PSScriptRoot "deploy\recording.ps1")
$App     = $PSScriptRoot
$Python  = Join-Path $App ".venv\Scripts\python.exe"
$Stage   = Join-Path $env:TEMP ("sigen-deploy-" + [guid]::NewGuid().ToString("N").Substring(0, 8))
$Archive = "$Stage.tar"
$Url     = "http://${LinuxHost}:$Port"

function Step($text) { Write-Host ""; Write-Host $text -ForegroundColor Cyan }
function Fail($text) { Write-Host ""; Write-Host $text -ForegroundColor Red }

function Get-WindowsService {
    Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
}

function Test-Dashboard([int]$MinSamples, [int]$TimeoutSeconds) {
    # Answering is not enough. It must be reading the inverter, recording, and
    # on the right clock - a container left on UTC answers perfectly well while
    # filing every reading under the wrong day.
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    $reason = "it never answered on $Url"
    while ((Get-Date) -lt $deadline) {
        try {
            $live = Invoke-RestMethod "$Url/api/live" -TimeoutSec 10
            if ($live.sampler.last_error) {
                $reason = "it cannot read the inverter: " + $live.sampler.last_error
            }
            elseif (-not $live.sampler.last_ok_at) {
                $reason = "it has not taken a reading yet"
            }
            else {
                $at = [datetime]::Parse($live.reading.at)
                $skew = [math]::Abs(((Get-Date) - $at).TotalMinutes)
                if ($skew -gt 60) {
                    return @{ Ok = $false; Reason = ("its clock is {0:N1} hours out from this PC - the container time zone is wrong" -f ($skew / 60)) }
                }
                if ($skew -lt 5 -and $live.reading.samples_stored -ge $MinSamples) {
                    return @{ Ok = $true; Live = $live }
                }
                $reason = "its latest reading is {0:N0} minutes old" -f $skew
            }
        }
        catch {
            $reason = "no answer from $Url ($($_.Exception.Message))"
        }
        Start-Sleep -Seconds 5
    }
    return @{ Ok = $false; Reason = $reason }
}

# -- Preconditions ----------------------------------------------------------
if (-not (Test-Path $Python)) {
    Fail "No .venv here. Run Start_Dashboard.bat once first - it builds one."
    exit 1
}

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if ($Migrate -and -not $isAdmin) {
    Fail "-Migrate has to stop the Windows service, so run this from an administrator PowerShell."
    exit 1
}

$svc = Get-WindowsService
if (-not $Migrate -and $svc -and $svc.StartType -ne "Disabled") {
    Write-Host "Note: the Windows service is still set to start. Both would poll the inverter." -ForegroundColor Yellow
    Write-Host "      If this is the first move, stop and re-run with -Migrate." -ForegroundColor Yellow
}

$migratedSamples = 0

try {
    # -- 1. Stop recording on Windows, so the database holds still ----------
    if ($Migrate) {
        Step "[1/5] Stopping recording on this PC..."
        if (-not (Test-Recording -Seconds 3)) {
            # Say so. The first time this ran, the Windows service had already
            # died on its own, and nothing about the output showed it.
            Write-Host "   note: nothing was recording on this PC when this started" -ForegroundColor Yellow
        }
        if ($svc -and $svc.Status -ne "Stopped") {
            Stop-Service -Name $ServiceName -Force
            Write-Host "   stopped the Windows service"
        }
        Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
            Where-Object { $_.CommandLine -and $_.CommandLine.IndexOf((Join-Path $App "server.py"), [StringComparison]::OrdinalIgnoreCase) -ge 0 } |
            ForEach-Object { Stop-Process -Id $_.ProcessId -Force; Write-Host "   stopped a copy started by hand" }
        Start-Sleep -Seconds 2
    }
    else {
        Step "[1/5] Code only - your data on the server is not touched."
    }

    # -- 2. Stage the code, and on a first move the data --------------------
    Step "[2/5] Packing it up..."
    New-Item -ItemType Directory -Path $Stage | Out-Null
    robocopy $App $Stage /E /NFL /NDL /NJH /NJS /NP `
        /XD .venv venv data legacy __pycache__ .vs deploy-staging `
        /XF *.pyc config.json config.json.bak config.json.tmp *.backup.db deploy-linux.local.ps1 .env | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "copying the code to a staging folder failed (robocopy $LASTEXITCODE)" }

    if ($Migrate) {
        $migrateDir = Join-Path $Stage "migrate"
        New-Item -ItemType Directory -Path $migrateDir | Out-Null
        $liveDb = Join-Path $App "data\samples.db"
        $snapDb = Join-Path $migrateDir "samples.db"
        # One consistent file, counted back to prove it (see deploy\snapshot.py).
        $check = & $Python (Join-Path $App "deploy\snapshot.py") $liveDb $snapDb
        if ($LASTEXITCODE -ne 0) { throw "the database snapshot did not check out ($check)" }
        $counts = "$check".Trim() -split "\s+"
        if ($counts[0] -ne $counts[1] -or [int]$counts[1] -lt 1) {
            throw "the database snapshot holds $($counts[1]) readings but the live one has $($counts[0])"
        }
        $migratedSamples = [int]$counts[1]
        Copy-Item (Join-Path $App "config.json") (Join-Path $migrateDir "config.json")
        Write-Host ("   database snapshot verified: {0:N0} readings, plus your settings" -f $migratedSamples)
    }

    tar -cf $Archive -C $Stage .
    if ($LASTEXITCODE -ne 0) { throw "tar failed" }
    Write-Host ("   {0:N0} KB" -f ((Get-Item $Archive).Length / 1KB))

    # -- 3. Copy across -----------------------------------------------------
    Step "[3/5] Copying to $LinuxHost..."
    scp $Archive "${LinuxUser}@${LinuxHost}:/tmp/sigen-bill-app.tar"
    if ($LASTEXITCODE -ne 0) { throw "copying to the server failed" }

    # -- 4. Unpack, build, start --------------------------------------------
    Step "[4/5] Building and starting it there - the first build takes a few minutes..."
    $remote = ("mkdir -p {0} || {{ echo 'Cannot create {0}. Run this once on the box, then try again:'; " +
               "echo '  sudo mkdir -p {0} && sudo chown {1}: {0}'; exit 3; }}; " +
               "tar -xf /tmp/sigen-bill-app.tar -C {0} && rm -f /tmp/sigen-bill-app.tar && " +
               "bash {0}/deploy/remote.sh") -f $RemotePath, $LinuxUser
    ssh "${LinuxUser}@${LinuxHost}" $remote
    if ($LASTEXITCODE -ne 0) { throw "building or starting it on the server failed - see above" }

    # -- 5. Check it from here ----------------------------------------------
    Step "[5/5] Checking it from this PC: answering, reading the inverter, on the right clock..."
    $result = Test-Dashboard -MinSamples ($migratedSamples + 1) -TimeoutSeconds 150
    if (-not $result.Ok) { throw $result.Reason }

    $live = $result.Live
    Write-Host ("   reading the inverter, {0:N0} readings stored, latest at {1}" -f $live.reading.samples_stored, $live.reading.at)

    if ($Migrate) {
        if ($svc) {
            Set-Service -Name $ServiceName -StartupType Disabled
            Write-Host "   Windows service disabled - the Linux box is recording now"
        }
    }

    Write-Host ""
    Write-Host "Done, and checked. Open $Url/" -ForegroundColor Green
    exit 0
}
catch {
    Fail ("Not done: " + $_.Exception.Message)
    if ($Migrate) {
        # Never finish with nothing recording - checked by asking the dashboard,
        # not assumed from what was stopped (see deploy\recording.ps1).
        Write-Host "Making sure this PC is recording..." -ForegroundColor Yellow
        $what = Ensure-Recording -ServiceName $ServiceName
        if ($what) {
            Write-Host "   recording on this PC: $what" -ForegroundColor Yellow
        }
        else {
            Fail "   AND nothing would start recording on this PC. Run Start_Dashboard.bat."
        }
    }
    exit 1
}
finally {
    Remove-Item $Stage -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item $Archive -Force -ErrorAction SilentlyContinue
}
