param(
    [string]$BackupId = "sprint09c1-$(Get-Date -Format 'yyyyMMddTHHmmss')"
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

. (Join-Path $PSScriptRoot "sprint09c_writer_window.ps1")

$originalLocation = (Get-Location).Path
$repoRoot = Split-Path -Parent $PSScriptRoot

try {
    Set-Location -LiteralPath $repoRoot
    $window = Get-NovelForgeWriterWindow
    try {
        Write-Host "[1-2/7] Stop active Workers and Backend"
        Stop-NovelForgeWriters $window
        Write-Host "[3/7] Create offline backup: $BackupId"
        New-NovelForgeOfflineBackup $window $BackupId
    }
    finally {
        Write-Host "[4/7] Restart original Backend and Workers"
        Start-NovelForgeBackend $window
        Start-NovelForgeWorkers $window
    }

    Write-Host "[5/7] Verify backup"
    docker-compose @composeArgs exec -T backend `
        python -m app.backup.cli verify `
        "/app/data/backups/$BackupId"
    Assert-ExternalCommand "Backup verification failed."

    Write-Host "[6/7] Restore dry-run"
    docker-compose @composeArgs exec -T backend `
        python -m app.backup.cli restore `
        "/app/data/backups/$BackupId" `
        --target-root "/app/data/restore-drills/$BackupId"
    Assert-ExternalCommand "Restore dry-run failed."

    Write-Host "[7/7] Restore to a new isolated directory"
    docker-compose @composeArgs exec -T backend `
        python -m app.backup.cli restore `
        "/app/data/backups/$BackupId" `
        --target-root "/app/data/restore-drills/$BackupId" `
        --execute
    Assert-ExternalCommand "Restore execution failed."

    $deadline = (Get-Date).AddSeconds(30)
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
        throw "Backend health check failed after restore drill."
    }

    Write-Host "RESTORE_DRILL=OK"
    Write-Host "BACKUP_ID=$BackupId"
    Write-Host "BACKEND_STATUS=$($health.StatusCode)"
}
finally {
    Set-Location -LiteralPath $originalLocation
}
