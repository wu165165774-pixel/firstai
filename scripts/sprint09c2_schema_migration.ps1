param(
    [string]$BackupId = "sprint09c2-$(Get-Date -Format 'yyyyMMddTHHmmss')"
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

. (Join-Path $PSScriptRoot "sprint09c_writer_window.ps1")

$originalLocation = (Get-Location).Path
$repoRoot = Split-Path -Parent $PSScriptRoot
$backupPath = "/app/data/backups/$BackupId"
$rehearsalRoot = "/app/data/migration-drills/$BackupId"

function Get-VerifiedVersion {
    param([string]$DataRoot, [switch]$Live)
    $command = if ($Live) { @("exec", "-T", "backend") } else { @("run", "--rm", "--no-deps", "backend") }
    $output = docker-compose @composeArgs @command python -m app.schema_migrations.cli verify --data-root $DataRoot
    Assert-ExternalCommand "Schema verification failed for $DataRoot."
    $report = ($output -join "`n") | ConvertFrom-Json
    if ($report -is [array] -or $report.result -cne "ok" -or $report.operation -cne "verify" -or
        $report.ready -isnot [bool] -or -not $report.ready -or
        ($report.target_version -isnot [int] -and $report.target_version -isnot [long]) -or
        $report.target_version -lt 1) {
        throw "Schema verification did not confirm readiness for $DataRoot."
    }
    Write-Host ($output -join "`n")
    return $report.target_version
}

try {
    Set-Location -LiteralPath $repoRoot

    Write-Host "[1/12] Inspect production schema before maintenance"
    $window = Get-NovelForgeWriterWindow
    docker-compose @composeArgs exec -T backend `
        python -m app.schema_migrations.cli status `
        --data-root /app/data
    Assert-ExternalCommand "Pre-maintenance schema status failed."

    $upgradeStarted = $false
    $offlineVerified = $false
    try {
        Write-Host "[2-3/12] Stop active Workers and Backend"
        Stop-NovelForgeWriters $window

        Write-Host "[4/12] Create verified offline backup: $BackupId"
        New-NovelForgeOfflineBackup $window $BackupId

        Write-Host "[5/12] Restore backup to isolated rehearsal root"
        docker-compose @composeArgs run --rm --no-deps backend `
            python -m app.backup.cli restore $backupPath `
            --target-root $rehearsalRoot `
            --execute
        Assert-ExternalCommand "Migration rehearsal restore failed."

        Write-Host "[6/12] Upgrade isolated rehearsal copy"
        Assert-WritersOffline
        docker-compose @composeArgs run --rm --no-deps backend `
            python -m app.schema_migrations.cli upgrade `
            --data-root $rehearsalRoot `
            --backup-dir $backupPath `
            --confirm-offline
        Assert-ExternalCommand "Isolated schema migration failed."

        Write-Host "[7/12] Verify isolated rehearsal copy"
        $expectedVersion = Get-VerifiedVersion -DataRoot $rehearsalRoot

        Write-Host "[8/12] Upgrade production authorities"
        Assert-WritersOffline
        $upgradeStarted = $true
        docker-compose @composeArgs run --rm --no-deps backend `
            python -m app.schema_migrations.cli upgrade `
            --data-root /app/data `
            --backup-dir $backupPath `
            --confirm-offline
        Assert-ExternalCommand "Production schema migration failed."

        Write-Host "[9/12] Verify production authorities"
        $offlineVersion = Get-VerifiedVersion -DataRoot /app/data
        if ($offlineVersion -ne $expectedVersion) {
            throw "Production schema version differs from the isolated rehearsal."
        }
        $offlineVerified = $true
    }
    finally {
        if ($upgradeStarted -and -not $offlineVerified) {
            Write-Warning "Production upgrade unverified. No services restarted. Inspect all databases and backup $BackupId before recovery."
        }
        else {
            Write-Host "[10/12] Start existing Backend"
            Start-NovelForgeBackend $window
            if (-not $upgradeStarted) {
                Start-NovelForgeWorkers $window
            }
        }
    }

    Write-Host "[11/12] Wait for Backend schema-compatible startup"
    $deadline = (Get-Date).AddSeconds(45)
    $health = $null
    while ((Get-Date) -lt $deadline) {
        try {
            $health = Invoke-WebRequest `
                -UseBasicParsing `
                http://127.0.0.1:18080/api/v1/health `
                -TimeoutSec 3
            break
        }
        catch {
            Start-Sleep -Seconds 1
        }
    }
    if ($null -eq $health -or $health.StatusCode -ne 200) {
        throw "Backend health check failed after schema migration."
    }

    Write-Host "[12/12] Verify live schema before resuming Workers"
    $liveVersion = Get-VerifiedVersion -DataRoot /app/data -Live
    if ($liveVersion -ne $offlineVersion) {
        throw "Live schema version differs from the offline verification. Workers remain stopped."
    }
    Start-NovelForgeWorkers $window

    Write-Host "SCHEMA_MIGRATION=OK"
    Write-Host "BACKUP_ID=$BackupId"
    Write-Host "SCHEMA_VERSION=$liveVersion"
    Write-Host "BACKEND_STATUS=$($health.StatusCode)"
}
finally {
    Set-Location -LiteralPath $originalLocation
}
