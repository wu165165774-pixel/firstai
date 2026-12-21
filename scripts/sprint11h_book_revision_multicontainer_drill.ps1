param(
    [ValidateRange(1, 500)]
    [int]$CoordinatorCount = 64,

    [ValidateRange(2, 16)]
    [int]$FirstWaveWorkers = 4,

    [ValidateRange(2, 16)]
    [int]$RestartWaveWorkers = 3
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Assert-ExternalCommand {
    param([string]$Message)
    if ($LASTEXITCODE -ne 0) {
        throw $Message
    }
}

function Convert-ProbeOutput {
    param([object[]]$Lines)
    $jsonLine = @(
        $Lines |
            ForEach-Object { $_.ToString().Trim() } |
            Where-Object { $_.StartsWith("{") }
    ) | Select-Object -Last 1
    if (-not $jsonLine) {
        throw "Probe did not emit a JSON result."
    }
    $payload = $jsonLine | ConvertFrom-Json
    if ($payload.result -ne "ok") {
        throw "Probe failed: $($payload.error)"
    }
    return $payload
}

$originalLocation = (Get-Location).Path
$repoRoot = Split-Path -Parent $PSScriptRoot
$drillId = "$(Get-Date -Format 'yyyyMMddHHmmss')-$PID"
$volumeName = "novelforge-book-revision-drill-$drillId".ToLowerInvariant()
$containerPrefix = "novelforge-br-drill-$drillId".ToLowerInvariant()
$expectedVolumePrefix = "novelforge-book-revision-drill-"
$expectedContainerPrefix = "novelforge-br-drill-"
if (-not $volumeName.StartsWith($expectedVolumePrefix)) {
    throw "Unexpected drill volume name."
}
if (-not $containerPrefix.StartsWith($expectedContainerPrefix)) {
    throw "Unexpected drill container prefix."
}

$composeArgs = @(
    "-p", $containerPrefix,
    "--profile", "book-revision-drill",
    "-f", ".\docker-compose.book-revision-drill.yml"
)
$createdContainers = [System.Collections.Generic.List[string]]::new()
$volumeCreated = $false
$drillPassed = $false
$previousVolume = $env:NOVELFORGE_BOOK_REVISION_DRILL_VOLUME

function Invoke-Probe {
    param([string[]]$ProbeArgs)
    $lines = @(
        & docker-compose @script:composeArgs run --rm --no-deps `
            book-revision-drill @ProbeArgs
    )
    Assert-ExternalCommand "Book revision drill probe failed."
    return Convert-ProbeOutput $lines
}

function Start-ClaimWave {
    param(
        [string]$Wave,
        [string]$WorkerPrefix,
        [int]$WorkerCount,
        [int]$ExpectedRevision,
        [int]$LeaseSeconds
    )
    $names = [System.Collections.Generic.List[string]]::new()
    for ($index = 0; $index -lt $WorkerCount; $index++) {
        $name = "$script:containerPrefix-$Wave-$index"
        if (-not $name.StartsWith($script:expectedContainerPrefix)) {
            throw "Container name escaped the drill prefix."
        }
        $script:createdContainers.Add($name)
        $names.Add($name)
        & docker-compose @script:composeArgs run -d --no-deps `
            --name $name `
            book-revision-drill `
            claim `
            --wave $Wave `
            --worker-id "$WorkerPrefix$index" `
            --participants $WorkerCount `
            --expected-revision $ExpectedRevision `
            --lease-seconds $LeaseSeconds `
            --scan-offset $index | Out-Host
        Assert-ExternalCommand "Unable to start drill container: $name"
    }
    return $names
}

function Wait-ClaimWave {
    param([string[]]$Names)
    $results = [System.Collections.Generic.List[object]]::new()
    foreach ($name in $Names) {
        $waitResult = @(& docker wait $name)
        Assert-ExternalCommand "Unable to wait for drill container: $name"
        $exitCode = [int]($waitResult | Select-Object -Last 1)
        $logLines = @(& docker logs $name 2>&1)
        Assert-ExternalCommand "Unable to read drill container logs: $name"
        if ($exitCode -ne 0) {
            $logText = $logLines -join [Environment]::NewLine
            throw "Drill container failed: $name`n$logText"
        }
        $results.Add((Convert-ProbeOutput $logLines))
        & docker rm $name | Out-Null
        Assert-ExternalCommand "Unable to remove drill container: $name"
    }
    return $results
}

function Assert-WaveTotals {
    param(
        [object[]]$Results,
        [int]$Workers,
        [int]$ExpectedClaims,
        [int]$ExpectedConflicts
    )
    if ($Results.Count -ne $Workers) {
        throw "Unexpected number of Worker results."
    }
    $claims = ($Results | Measure-Object -Property claimed -Sum).Sum
    $conflicts = ($Results | Measure-Object -Property conflicts -Sum).Sum
    if ([int]$claims -ne $ExpectedClaims) {
        throw "Unexpected claim total: $claims"
    }
    if ([int]$conflicts -ne $ExpectedConflicts) {
        throw "Unexpected conflict total: $conflicts"
    }
}

try {
    Set-Location $repoRoot
    $env:NOVELFORGE_BOOK_REVISION_DRILL_VOLUME = $volumeName

    $volumes = @(& docker volume ls --format "{{.Name}}")
    Assert-ExternalCommand "Unable to verify that the drill volume is unused."
    if ($volumes -contains $volumeName) {
        throw "Refusing to reuse an existing drill volume: $volumeName"
    }

    Write-Output "[1/10] Validate the isolated drill Compose service"
    & docker-compose @composeArgs config --quiet
    Assert-ExternalCommand "Book revision drill Compose validation failed."

    Write-Output "[2/10] Build the isolated drill image"
    & docker-compose @composeArgs build book-revision-drill
    Assert-ExternalCommand "Book revision drill image build failed."

    Write-Output "[3/10] Seed $CoordinatorCount coordinators in a unique named volume"
    # Compose may create the exact named volume before the probe starts, so
    # cleanup must own it even when seeding fails.
    $volumeCreated = $true
    $seed = Invoke-Probe @(
        "seed",
        "--coordinator-count", $CoordinatorCount.ToString()
    )
    if ([int]$seed.coordinator_count -ne $CoordinatorCount) {
        throw "Seeded coordinator count does not match the request."
    }

    Write-Output "[4/10] Start $FirstWaveWorkers first-wave containers"
    $firstNames = Start-ClaimWave `
        -Wave "first" `
        -WorkerPrefix "node-first-" `
        -WorkerCount $FirstWaveWorkers `
        -ExpectedRevision 1 `
        -LeaseSeconds 10
    $firstResults = @(Wait-ClaimWave $firstNames)
    Assert-WaveTotals `
        -Results $firstResults `
        -Workers $FirstWaveWorkers `
        -ExpectedClaims $CoordinatorCount `
        -ExpectedConflicts ($CoordinatorCount * ($FirstWaveWorkers - 1))
    Invoke-Probe @(
        "verify",
        "--expected-revision", "2",
        "--expected-attempt", "1",
        "--expected-status", "running",
        "--owner-prefix", "node-first-"
    ) | Out-Null

    Write-Output "[5/10] Prove active leases reject a replacement container"
    $prematureNames = Start-ClaimWave `
        -Wave "premature" `
        -WorkerPrefix "node-premature-" `
        -WorkerCount 1 `
        -ExpectedRevision 2 `
        -LeaseSeconds 10
    $prematureResults = @(Wait-ClaimWave $prematureNames)
    Assert-WaveTotals `
        -Results $prematureResults `
        -Workers 1 `
        -ExpectedClaims 0 `
        -ExpectedConflicts $CoordinatorCount

    Write-Output "[6/10] Wait for the persisted first-wave leases to expire"
    Invoke-Probe @(
        "wait-expired",
        "--timeout-seconds", "30"
    ) | Out-Null

    Write-Output "[7/10] Start $RestartWaveWorkers replacement containers"
    $restartNames = Start-ClaimWave `
        -Wave "restart" `
        -WorkerPrefix "node-restart-" `
        -WorkerCount $RestartWaveWorkers `
        -ExpectedRevision 2 `
        -LeaseSeconds 10
    $restartResults = @(Wait-ClaimWave $restartNames)
    Assert-WaveTotals `
        -Results $restartResults `
        -Workers $RestartWaveWorkers `
        -ExpectedClaims $CoordinatorCount `
        -ExpectedConflicts ($CoordinatorCount * ($RestartWaveWorkers - 1))

    Write-Output "[8/10] Verify full-batch takeover preserved the action attempt"
    $verified = Invoke-Probe @(
        "verify",
        "--expected-revision", "3",
        "--expected-attempt", "1",
        "--expected-status", "running",
        "--owner-prefix", "node-restart-"
    )
    if ([int]$verified.coordinator_count -ne $CoordinatorCount) {
        throw "Verified coordinator count does not match the request."
    }
    $drillPassed = $true
}
finally {
    Set-Location $repoRoot
    Write-Output "[9/10] Remove only exact drill containers"
    foreach ($name in $createdContainers) {
        if ($name.StartsWith($expectedContainerPrefix)) {
            & docker rm -f $name 2>$null | Out-Null
        }
    }

    Write-Output "[10/10] Remove only the unique drill volume"
    if ($volumeCreated -and $volumeName.StartsWith($expectedVolumePrefix)) {
        & docker volume rm $volumeName 2>$null | Out-Null
        if ($LASTEXITCODE -ne 0) {
            Write-Warning "Unable to remove drill volume: $volumeName"
        }
    }
    if ($null -eq $previousVolume) {
        Remove-Item Env:NOVELFORGE_BOOK_REVISION_DRILL_VOLUME `
            -ErrorAction SilentlyContinue
    }
    else {
        $env:NOVELFORGE_BOOK_REVISION_DRILL_VOLUME = $previousVolume
    }
    Set-Location $originalLocation
}

if (-not $drillPassed) {
    throw "Book revision multi-container drill did not complete."
}

Write-Output "BOOK_REVISION_MULTICONTAINER_DRILL=OK"
Write-Output "COORDINATORS=$CoordinatorCount"
Write-Output "FIRST_WAVE_WORKERS=$FirstWaveWorkers"
Write-Output "RESTART_WAVE_WORKERS=$RestartWaveWorkers"
