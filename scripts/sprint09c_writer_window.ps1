# Shared by the backup and migration wrappers. Keep the deployed container
# configuration, including optional services and the active Blueprint path.
$composeArgs = @("-f", "docker-compose.yml", "-f", "docker-compose.worker.yml",
                 "--profile", "orchestration", "--profile", "book-revision")
$workerServices = @("worker", "orchestration-worker", "book-revision-worker")

function Assert-ExternalCommand {
    param([string]$Message)
    if ($LASTEXITCODE -ne 0) {
        throw $Message
    }
}

function Get-NovelForgeWriterWindow {
    $running = @(docker-compose @composeArgs ps --services --all --status running)
    Assert-ExternalCommand "Unable to inspect running services."
    if ("backend" -notin $running) {
        throw "Maintenance requires an already running backend."
    }
    $probe = "import os; print(os.path.abspath(os.getenv('NOVELFORGE_BLUEPRINT_DB_PATH', '/app/data/blueprint_runs.db')))"
    $paths = @(docker-compose @composeArgs exec -T backend python -c $probe)
    Assert-ExternalCommand "Cannot determine the active Blueprint database."
    if ($paths.Count -ne 1 -or $paths[0] -cnotmatch '^/app/data/.+') {
        throw "Expected one Blueprint database under /app/data."
    }
    return [pscustomobject]@{
        Workers = @($workerServices | Where-Object { $_ -in $running })
        BackendStopRequested = $false
        Blueprint = $paths[0]
    }
}

function Assert-WritersOffline {
    $active = @(docker-compose @composeArgs ps --services --all --status running --status restarting --status paused)
    Assert-ExternalCommand "Cannot establish that all writers are offline."
    $writers = @((@("backend") + $workerServices) | Where-Object { $_ -in $active })
    if ($writers.Count) {
        throw "Maintenance aborted. Writers still active: $($writers -join ', ')."
    }
}

function Stop-NovelForgeWriters {
    param($Window)
    $workers = $Window.Workers
    if ($workers.Count) {
        docker-compose @composeArgs stop @workers
        Assert-ExternalCommand "Unable to stop Workers."
    }
    $Window.BackendStopRequested = $true
    docker-compose @composeArgs stop backend
    Assert-ExternalCommand "Unable to stop Backend."
}

function Start-NovelForgeWorkers {
    param($Window)
    $workers = $Window.Workers
    if ($workers.Count) {
        docker-compose @composeArgs start @workers
        Assert-ExternalCommand "Unable to restart original Workers."
    }
}

function Start-NovelForgeBackend {
    param($Window)
    if ($Window.BackendStopRequested) {
        docker-compose @composeArgs start backend
        Assert-ExternalCommand "Backend restart failed. Workers remain stopped."
    }
}

function New-NovelForgeOfflineBackup {
    param($Window, [string]$BackupId)
    $extra = @()
    if ($Window.Blueprint -cne "/app/data/blueprint_runs.db") {
        $extra = @("--blueprint-db", $Window.Blueprint)
    }
    Assert-WritersOffline
    docker-compose @composeArgs run --rm --no-deps backend `
        python -m app.backup.cli create `
        --data-root /app/data --output-root /app/data/backups `
        --backup-id $BackupId @extra --confirm-offline
    Assert-ExternalCommand "Offline backup creation failed."
}
