# Keeps something recording on this PC. Dot-sourced by deploy-linux.ps1.
#
# Checks the RESULT, not the action. The first version of the deploy restored
# "whatever it had stopped" - which on 3 October was nothing, because the
# Windows service had already died on its own two hours earlier. The deploy
# then failed and left nothing recording at all, while promising it never
# would. So now: ask the dashboard whether it is answering and sampling, and
# keep trying until it is - the service first, then a copy started by hand.
#
# Plain ASCII on purpose - Windows PowerShell 5.1 misreads UTF-8 without a BOM.

$script:RecordingApp = Split-Path $PSScriptRoot -Parent

function Test-Recording([int]$Seconds = 5) {
    # True once the dashboard on this PC answers and its sampler is running.
    $deadline = (Get-Date).AddSeconds($Seconds)
    do {
        try {
            $live = Invoke-RestMethod "http://127.0.0.1:5000/api/live" -TimeoutSec 4
            if ($live.ok -and $live.sampler.running) { return $true }
        }
        catch { }
        Start-Sleep -Seconds 2
    } while ((Get-Date) -lt $deadline)
    return $false
}

function Start-HandCopy {
    $python = Join-Path $script:RecordingApp ".venv\Scripts\python.exe"
    $server = Join-Path $script:RecordingApp "server.py"
    Start-Process -FilePath $python -ArgumentList "`"$server`"" `
        -WorkingDirectory $script:RecordingApp -WindowStyle Hidden | Out-Null
}

function Ensure-Recording([string]$ServiceName = "SigenBillDashboard") {
    # Returns what is recording afterwards, or $null if nothing could be started.
    if (Test-Recording -Seconds 3) { return "it was already recording" }

    $svc = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
    if ($svc -and $svc.StartType -ne "Disabled") {
        try {
            Start-Service -Name $ServiceName -ErrorAction Stop
            # Started is not the same as working - the service has reported
            # started before and still never answered.
            if (Test-Recording -Seconds 30) { return "the Windows service" }
        }
        catch { }
    }

    Start-HandCopy
    if (Test-Recording -Seconds 40) { return "a copy started by hand (it stops if you log off)" }
    return $null
}
