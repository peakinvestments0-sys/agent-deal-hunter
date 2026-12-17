param([switch]$Restart)

$ErrorActionPreference = 'Stop'
$appUrl = 'http://127.0.0.1:8001'
$pythonPath = (Get-Command python.exe).Source
$runtimeSource = Join-Path $PSScriptRoot 'src/server_runtime.py'
$expectedFingerprint = (& $pythonPath $runtimeSource).Trim()
if ($LASTEXITCODE -ne 0 -or $expectedFingerprint -notmatch '^[a-f0-9]{64}$') {
    throw 'Could not identify the current application sources.'
}

function Get-DealHunterStatus {
    param([int]$ExpectedProcessId = 0)
    try {
        $schema = Invoke-RestMethod "$appUrl/openapi.json" -TimeoutSec 3
    } catch {
        $listeners = @(Get-NetTCPConnection -LocalPort 8001 -State Listen -ErrorAction SilentlyContinue)
        if ($listeners.Count -gt 0) {
            if ($ExpectedProcessId -gt 0 -and -not ($listeners | Where-Object { $_.OwningProcess -ne $ExpectedProcessId })) {
                return $null
            }
            throw "Port 8001 is occupied but Agent Deal Hunter did not respond. $($_.Exception.Message)"
        }
        return $null
    }
    if ($schema.info.title -ne 'Agent Deal Hunter') {
        throw 'Port 8001 is occupied by a different application.'
    }
    $runtime = $null
    if ($schema.paths.PSObject.Properties.Name -contains '/api/runtime') {
        try {
            $runtime = Invoke-RestMethod "$appUrl/api/runtime" -TimeoutSec 3
        } catch {
            if ($ExpectedProcessId -gt 0) {
                return $null
            }
            throw "Port 8001 is occupied but Agent Deal Hunter did not respond. $($_.Exception.Message)"
        }
        if ([IO.Path]::GetFullPath($runtime.project_root).TrimEnd('\') -ne $PSScriptRoot.TrimEnd('\')) {
            throw 'Port 8001 is running Agent Deal Hunter from another project folder.'
        }
    }
    $hud = $schema.paths.PSObject.Properties['/api/fixers/{fixer_id}/call-hud']
    $hasHud = $hud -and $hud.Value.PSObject.Properties['get'] -and $hud.Value.PSObject.Properties['put']
    return [pscustomobject]@{ Runtime = $runtime; Current = ($runtime -and $runtime.source_fingerprint -eq $expectedFingerprint -and $hasHud) }
}

function Stop-ProjectServer($state) {
    # New servers report their PID and folder. For the pre-runtime server, use
    # this project's startup log and verify its exact launch command.
    $serverProcessId = if ($state.Runtime) { [int]$state.Runtime.process_id } else { 0 }
    if (-not $serverProcessId) {
        $logFile = Join-Path $PSScriptRoot 'data/server.stderr.log'
        $matchesInLog = [regex]::Matches((Get-Content -LiteralPath $logFile -Raw), 'Started server process \[(\d+)\]')
        if ($matchesInLog.Count) { $serverProcessId = [int]$matchesInLog[$matchesInLog.Count - 1].Groups[1].Value }
    }
    if ($serverProcessId -le 0) { throw 'Could not identify this project server for restart.' }
    $process = Get-CimInstance Win32_Process -Filter "ProcessId = $serverProcessId"
    if (-not $process -or $process.CommandLine -notmatch '\buvicorn\s+server:app\s+--host\s+0\.0\.0\.0\s+--port\s+8001\b' -or
        (Split-Path -Parent $process.ExecutablePath) -ne (Split-Path -Parent $pythonPath)) {
        throw 'The recorded process does not match this project startup command; it was left running.'
    }
    $drip = Invoke-RestMethod "$appUrl/api/drip/status" -TimeoutSec 3
    if ($drip.is_alive -or $drip.status -eq 'RUNNING' -or $drip.status -eq 'PAUSED') {
        throw 'An outbound queue is active. Finish or stop it in the app before restarting.'
    }
    Write-Output "Restarting Agent Deal Hunter process $serverProcessId to load current sources."
    Stop-Process -Id $serverProcessId -Force
    $stopTimer = [Diagnostics.Stopwatch]::StartNew()
    while ($stopTimer.Elapsed.TotalSeconds -lt 15) {
        $running = Get-Process -Id $serverProcessId -ErrorAction SilentlyContinue
        if (-not $running -or $running.HasExited) { break }
        Start-Sleep -Milliseconds 200
    }
    $stillRunning = Get-Process -Id $serverProcessId -ErrorAction SilentlyContinue
    if ($stillRunning -and -not $stillRunning.HasExited) {
        throw "Agent Deal Hunter process $serverProcessId did not stop in time."
    }
    $portReleaseTimer = [Diagnostics.Stopwatch]::StartNew()
    while ($portReleaseTimer.Elapsed.TotalSeconds -lt 10 -and (Get-NetTCPConnection -LocalPort 8001 -State Listen -ErrorAction SilentlyContinue)) {
        Start-Sleep -Milliseconds 250
    }
}

try {
    $state = Get-DealHunterStatus
    if ($state -and ($Restart -or -not $state.Current)) {
        Stop-ProjectServer $state
        $state = $null
    }
    if (-not $state) {
        $pythonWindowless = Join-Path (Split-Path -Parent $pythonPath) 'pythonw.exe'
        $serverProcess = Start-Process -FilePath $pythonWindowless -ArgumentList @('-u', '-m', 'uvicorn', 'server:app', '--host', '0.0.0.0', '--port', '8001') -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $PSScriptRoot 'data/server.stdout.log') -RedirectStandardError (Join-Path $PSScriptRoot 'data/server.stderr.log') -PassThru
        $ready = $false
        $startupTimer = [Diagnostics.Stopwatch]::StartNew()
        while ($startupTimer.Elapsed.TotalSeconds -lt 30) {
            Start-Sleep -Seconds 1
            $serverProcess.Refresh()
            if ($serverProcess.HasExited) {
                throw 'Agent Deal Hunter exited. Check data/server.stderr.log.'
            }
            $state = Get-DealHunterStatus -ExpectedProcessId $serverProcess.Id
            if ($state -and $state.Current) {
                $ready = $true
                break
            }
        }
        if (-not $ready) { throw 'The current Agent Deal Hunter version did not become ready on port 8001.' }
    }
    Write-Output "Agent Deal Hunter is ready at $appUrl (current backend and Fixer Call HUD routes verified)."
} catch {
    Write-Error $_
    exit 1
}
