[CmdletBinding(DefaultParameterSetName='run')]
param(
    [Parameter(Mandatory)][ValidatePattern('^r8_[a-z0-9_]+$')][string]$DataDirectoryName,
    [Parameter(Mandatory)][ValidatePattern('^[a-zA-Z0-9][a-zA-Z0-9._:/@-]*$')][string]$RunnerImage,
    [ValidateSet('custom','mystery','realism','fantasy')][string]$BriefProfile = 'custom',
    [string]$BriefPath,
    [Parameter(ParameterSetName='run')][string]$EnvironmentFile,
    [Parameter(Mandatory,ParameterSetName='run')][string]$PlanningAuthorizationId,
    [Parameter(Mandatory,ParameterSetName='run')][string]$EditionAuthorizationId,
    [Parameter(Mandatory,ParameterSetName='run')][string]$ExpiresAt,
    [switch]$AuthorizePlanning,
    [switch]$AuthorizeEdition,
    [switch]$Resume,
    [switch]$RecoverInsufficientBalance,
    [string]$ExpectedBlueprintSha256,
    [switch]$PreflightOnly,
    [Parameter(Mandatory,ParameterSetName='status')][switch]$StatusOnly,
    [Parameter(ParameterSetName='status')][ValidatePattern('^r8_[a-z0-9_]+$')][string]$StatusCopyDirectoryName
)

$ErrorActionPreference = 'Stop'
if (-not $StatusOnly -and -not ($AuthorizePlanning -and $AuthorizeEdition)) {
    throw 'Explicit authorization is required for both planning and Edition.'
}
if (-not $StatusOnly -and (($BriefProfile -eq 'custom') -ne [bool]$BriefPath)) {
    throw 'Provide -BriefPath for custom books only.'
}
if ($RecoverInsufficientBalance -and (-not $Resume -or $ExpectedBlueprintSha256 -cnotmatch '^[0-9a-f]{64}$')) {
    throw 'Balance recovery requires -Resume and the exact lowercase SHA-256 of blueprint.json.'
}
if (-not $RecoverInsufficientBalance -and $ExpectedBlueprintSha256) {
    throw '-ExpectedBlueprintSha256 is only valid with -RecoverInsufficientBalance.'
}
if ($DataDirectoryName -cnotmatch '^r8_[a-z0-9_]+$') { throw 'Invalid isolated workspace name.' }
$repo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$data = Join-Path $repo 'data'
$hostRoot = Join-Path $data $DataDirectoryName
$root = "/app/data/$DataDirectoryName"
if ((Get-Item -LiteralPath $data).Attributes -band [IO.FileAttributes]::ReparsePoint) {
    throw 'A linked data directory is not supported.'
}
if ($StatusCopyDirectoryName) {
    if (-not $StatusOnly -or $StatusCopyDirectoryName -cnotmatch '^r8_[a-z0-9_]+$') {
        throw 'An isolated copy is only supported for read-only status.'
    }
    $copy = Get-Item -LiteralPath (Join-Path $data $StatusCopyDirectoryName) -Force
    if (-not $copy.PSIsContainer -or ($copy.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Expected an isolated copy without links.'
    }
    # Preserve the original paths sealed inside the copied evidence.
    $hostRoot = Join-Path $copy.FullName $DataDirectoryName
}
if ($Resume -or $StatusOnly) {
    $item = Get-Item -LiteralPath $hostRoot -Force
    if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Resume requires a real isolated directory.'
    }
    if (Get-ChildItem -LiteralPath $hostRoot -Force -Recurse -Attributes ReparsePoint) {
        throw 'Links are forbidden in a resumed workspace.'
    }
} elseif (Test-Path -LiteralPath $hostRoot) {
    throw 'The workspace already exists. Resume an interrupted run with -Resume.'
}
$backend = Join-Path $repo 'backend'
if ($StatusOnly) {
    function Get-R8AutobookRunnerObservation {
        # A saved stage and an unlocked autobook.lock can both outlive a run.
        # Match the writable bind and the planner/edition launcher. Exclude
        # other status readers and the read-only preflight for this same book.
        $observation = [ordered]@{
            state = 'unknown'
            container_ids = @()
            observed_at = [DateTimeOffset]::UtcNow.ToString('o')
        }
        try {
            $volume = if ($StatusCopyDirectoryName) { "$root/r8_book" } else { $root }
            $ids = @(docker ps --no-trunc --filter "volume=$volume" --format '{{.ID}}' 2>$null)
            if ($LASTEXITCODE) { return $observation }
            $format = '[{{json .State.Status}},{{json .Path}},{{if ge (len .Args) 5}}{{json (slice .Args 0 5)}}{{else}}[]{{end}},{{json .Mounts}}]'
            foreach ($id in $ids) {
                if ($id -cnotmatch '^[a-f0-9]{64}$') { return $observation }
                $raw = docker container inspect --format $format $id 2>$null
                if ($LASTEXITCODE) { return $observation }
                $details = $raw | ConvertFrom-Json
                if ($details.Count -ne 4 -or !$details[0]) { return $observation }
                if ($StatusCopyDirectoryName) {
                    # A recovery may use a dedicated entry point. Report the
                    # writable bind only, without guessing what is executing.
                    $bound = $details[3] | Where-Object {
                        $_.Type -ceq 'bind' -and $_.RW -eq $true -and $_.Destination -ceq $volume -and
                        $_.Source -eq (Join-Path $hostRoot 'r8_book')
                    }
                    if ($bound) {
                        $observation.container_ids += $id
                        $state = 'writable_mount'
                    }
                    continue
                }
                if ($details[1] -cne 'python' -or ($details[2] -join ' ') -cnotin @(
                    "-B -m scripts.r8_autobook --workspace $root",
                    "-B -m scripts.r8_plan_revision_branch --workspace $root"
                )) { continue }
                $writer = $details[3] | Where-Object {
                    $_.Type -eq 'bind' -and $_.RW -eq $true -and
                    $_.Destination -ceq $root -and $_.Source -eq $hostRoot
                }
                if (!$writer) { continue }
                $observation.container_ids += $id
                $state = $details[0]
            }
            $observation.state = switch ($observation.container_ids.Count) {
                0 { 'not_found' }
                1 { $state }
                default { 'multiple' }
            }
        } catch {
            # Docker may lose the handle between listing and inspecting.
            # Never treat an inconclusive observation as permission to resume.
            $observation.state = 'unknown'
        }
        return $observation
    }
    $read = @(
        'run', '--rm', '--read-only', '--network', 'none',
        '--mount', "type=bind,source=$backend,target=/app,readonly",
        '--mount', "type=bind,source=$hostRoot,target=$root,readonly",
        '--tmpfs', '/app/data', '--tmpfs', '/app/logs', '--tmpfs', '/tmp',
        '-w', '/app', '--entrypoint', 'python', '-e', 'PYTHONPATH=/app',
        '-e', 'DEEPSEEK_API_KEY=offline', '-e', 'DEEPSEEK_ONLY=true', '-e', 'QWEN_CHAT_ENABLED=false',
        $RunnerImage, '-B', '-m', 'scripts.r8_autobook_status', '--root', "$root/r8_book"
    )
    $saved = docker @read
    if ($LASTEXITCODE) { throw 'Automatic book status verification failed.' }
    $parseOptions = @{}
    if ((Get-Command ConvertFrom-Json).Parameters.ContainsKey('DateKind')) {
        $parseOptions.DateKind = 'String'
    }
    $report = $saved | ConvertFrom-Json @parseOptions
    if ($StatusCopyDirectoryName) {
        $report | Add-Member -NotePropertyName status_copy -NotePropertyValue $StatusCopyDirectoryName
    }
    $report | Add-Member -NotePropertyName runner -NotePropertyValue (Get-R8AutobookRunnerObservation)
    $report | ConvertTo-Json -Depth 100 -Compress
    return
}
$environmentPath = if ($EnvironmentFile) { $EnvironmentFile } else { Join-Path $backend '.env' }
$environmentItem = Get-Item -LiteralPath $environmentPath -Force
if ($environmentItem.PSIsContainer -or ($environmentItem.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
    throw 'EnvironmentFile must be a regular file without links.'
}
$runtimeEnvironmentFile = $environmentItem.FullName
function Get-R8RuntimeSources {
    # The image and the release inventory use the same explicit tool list.
    $app = Join-Path $backend 'app'
    $tools = Join-Path $backend 'scripts'
    foreach ($path in @($backend, $app, $tools, $PSScriptRoot)) {
        if ((Get-Item -LiteralPath $path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw 'Linked source directories are forbidden.'
        }
    }
    if (Get-ChildItem -LiteralPath $app -Recurse -Force -Attributes ReparsePoint) {
        throw 'Linked code is not supported in a runner snapshot.'
    }
    $ignore = Join-Path $backend '.dockerignore'
    $files = @(
        Get-ChildItem -LiteralPath $app -Recurse -File -Force -Filter '*.py'
        foreach ($line in Get-Content -LiteralPath $ignore -Encoding UTF8) {
            if ($line -cmatch '^!scripts/([a-zA-Z0-9_]+\.py)$') {
                Get-Item -LiteralPath (Join-Path $tools $Matches[1])
            }
        }
        foreach ($name in @('.dockerignore','Dockerfile','pyproject.toml','requirements.txt','requirements.lock','uv.lock')) {
            $path = Join-Path $backend $name
            if (Test-Path -LiteralPath $path) { Get-Item -LiteralPath $path -Force }
        }
        Get-Item -LiteralPath (Join-Path $PSScriptRoot 'r8_brief_to_blueprint_mystery_run.py')
        Get-Item -LiteralPath (Join-Path $PSScriptRoot 'r8_brief_to_edition_mystery_run.py')
    )
    if ((Join-Path $tools 'r8_autobook.py') -notin $files.FullName) {
        throw 'The automatic book runner is missing from the release inventory.'
    }
    foreach ($file in $files) {
        if ($file.PSIsContainer -or ($file.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'Expected regular runtime files.'
        }
        $file.FullName.Substring($repo.Length + 1)
    }
}

function Copy-R8RuntimeSources([string]$Destination) {
    $sources = @(Get-R8RuntimeSources)
    foreach ($name in $sources) {
        $copy = Join-Path $Destination $name
        [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($copy))
        [IO.File]::Copy((Join-Path $repo $name), $copy, $false)
    }
    # A checkout edit during startup must not mix two revisions.
    if (Compare-Object $sources @(Get-R8RuntimeSources) -CaseSensitive) {
        throw 'Runner file list changed during snapshot.'
    }
    foreach ($name in $sources) {
        if ((Get-FileHash -LiteralPath (Join-Path $repo $name)).Hash -cne
            (Get-FileHash -LiteralPath (Join-Path $Destination $name)).Hash) {
            throw "Runner source changed during snapshot: $name"
        }
    }
    foreach ($name in @('backend/data', 'backend/logs')) {
        [void][IO.Directory]::CreateDirectory((Join-Path $Destination $name))
    }
}

$network = if ($PreflightOnly) { 'none' } else { 'novel-ai_default' }
$snapshotName = '.autobook-source-' + [guid]::NewGuid().ToString('N')
$snapshotLabel = "novelforge.autobook.source=$snapshotName"
$snapshot = Join-Path $data $snapshotName
$frozenBackend = Join-Path $snapshot 'backend'
$frozenScripts = Join-Path $snapshot 'scripts'
$run = @(
    'run', '--rm', '--read-only', '--network', $network,
    '--label', $snapshotLabel,
    '--mount', "type=bind,source=$frozenBackend,target=/app,readonly",
    '--mount', "type=bind,source=$frozenScripts/r8_brief_to_blueprint_mystery_run.py,target=/opt/blueprint.py,readonly",
    '--mount', "type=bind,source=$frozenScripts/r8_brief_to_edition_mystery_run.py,target=/opt/edition.py,readonly",
    '--tmpfs', '/app/data', '--tmpfs', '/app/logs', '--tmpfs', '/tmp',
    '-w', '/app', '--env-file', $runtimeEnvironmentFile, '--entrypoint', 'python',
    '-e', 'DEEPSEEK_ONLY=true', '-e', 'QWEN_CHAT_ENABLED=false', '-e', 'PYTHONPATH=/app',
    '-e', 'OLLAMA_BASE_URL=http://ollama:11434'
)
$entry = @(
    $RunnerImage, '-B', '-m', 'scripts.r8_autobook', '--workspace', $root,
    '--profile', $BriefProfile.ToLowerInvariant(), '--authorize-planning', '--authorize-edition',
    "--planning-id=$PlanningAuthorizationId", "--edition-id=$EditionAuthorizationId", "--expires-at=$ExpiresAt"
)
if ($BriefPath) {
    $brief = Get-Item -LiteralPath $BriefPath
    if ($brief.PSIsContainer -or ($brief.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'BriefPath must be a regular JSON file.'
    }
    $run += @('--mount', "type=bind,source=$($brief.FullName),target=/opt/brief.json,readonly")
    $entry += @('--brief-file', '/opt/brief.json')
}
if ($Resume) { $entry += '--resume' }
if ($RecoverInsufficientBalance) {
    $entry += @('--recover-insufficient-balance', "--expected-blueprint-sha256=$ExpectedBlueprintSha256")
}
if ($PreflightOnly -and -not $Resume) {
    $run += @('--tmpfs', $root)
} else {
    $mode = if ($PreflightOnly) { ',readonly' } else { '' }
    $run += @('--mount', "type=bind,source=$hostRoot,target=$root$mode")
}
if ($PreflightOnly) { $entry += '--preflight-only' }
$created = New-Item -ItemType Directory -Path $snapshot
$launched = $false
$completed = $false
try {
    Copy-R8RuntimeSources $created.FullName
    if (!$Resume -and !$PreflightOnly) { $null = New-Item -ItemType Directory -Path $hostRoot }
    $launched = $true
    docker @run @entry
    if ($LASTEXITCODE) {
        throw "Isolated book stopped (exit $LASTEXITCODE). Inspect $hostRoot/r8_book before continuing."
    }
    $completed = $true
} finally {
    $canRemove = !$launched -or $completed
    if (!$canRemove) {
        # A disconnected Docker client is not proof the container exited.
        try {
            $owners = @(docker ps --all --filter "label=$snapshotLabel" --quiet 2>$null)
            $canRemove = ($LASTEXITCODE -eq 0 -and !$owners.Count)
        } catch { $canRemove = $false }
    }
    if ($canRemove) {
        $owned = Get-Item -LiteralPath $created.FullName -Force
        if ($owned.Parent.FullName -cne $data -or $owned.Name -cne $snapshotName -or
            ($owned.Parent.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
            ($owned.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
            (Get-ChildItem -LiteralPath $owned.FullName -Recurse -Force -Attributes ReparsePoint)) {
            throw 'Unexpected temporary source directory. Refusing cleanup.'
        }
        Remove-Item -LiteralPath $owned.FullName -Recurse -Force
    } else {
        Write-Warning "Runner exit unconfirmed. Keeping $snapshot"
    }
}
