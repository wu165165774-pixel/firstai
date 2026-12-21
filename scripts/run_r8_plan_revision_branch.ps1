[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidatePattern('^r8_[a-z0-9_]+$')][string]$SourceDirectoryName,
    [Parameter(Mandatory)][ValidatePattern('^r8_[a-z0-9_]+$')][string]$DataDirectoryName,
    [Parameter(Mandatory)][string]$DecisionPath,
    [Parameter(Mandatory)][ValidatePattern('^[a-zA-Z0-9][a-zA-Z0-9._:/@-]*$')][string]$RunnerImage,
    [switch]$AuthorizePlanning,
    [switch]$AuthorizeEdition,
    [switch]$PreflightOnly
)
$ErrorActionPreference = 'Stop'
if (-not ($AuthorizePlanning -and $AuthorizeEdition)) {
    throw 'Explicit authorization is required for both planning and Edition.'
}
if ($DataDirectoryName -cnotmatch '^r8_[a-z0-9_]+$' -or $SourceDirectoryName -cnotmatch '^r8_[a-z0-9_]+$') {
    throw 'Expected two isolated directory names.'
}
$repo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$data = Join-Path $repo 'data'
$parent = Join-Path $data $SourceDirectoryName
$source = Join-Path $parent 'r8_book'
$destination = Join-Path $data $DataDirectoryName
foreach ($folder in @($data, $parent, $source)) {
    $item = Get-Item -LiteralPath $folder -Force
    if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Expected a real isolated directory.'
    }
}
if (Test-Path -LiteralPath $destination) { throw 'Use a new isolated directory for each revision branch.' }
if (Get-ChildItem -LiteralPath $source -Force -Attributes ReparsePoint) { throw 'Linked sources are not allowed.' }
$decision = Get-Item -LiteralPath $DecisionPath
if ($decision.PSIsContainer -or ($decision.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
    throw 'Expected a regular decision file.'
}
$authorization = Get-Content -LiteralPath (Join-Path $source 'authorization.json') -Encoding utf8 -Raw | ConvertFrom-Json
$database = $authorization.blueprint_db_name
if ($database -cnotmatch '^blueprint_runs_\d{8}T\d{6}\.db$' -or
    $authorization.workspace -cne "/app/data/$SourceDirectoryName/r8_book") { throw 'Unexpected source binding.' }
$workspace = "/app/data/$DataDirectoryName"
$root = "$workspace/r8_book"
$backend = Join-Path $repo 'backend'
$network = if ($PreflightOnly) { 'none' } else { 'novel-ai_default' }
$run = @(
    'run', '--rm', '--read-only', '--network', $network,
    '--tmpfs', '/tmp', '--tmpfs', '/app/logs', '--tmpfs', '/app/data',
    '--mount', "type=bind,source=$backend,target=/app,readonly",
    '--mount', "type=bind,source=$source,target=/source,readonly",
    '--mount', "type=bind,source=$($decision.FullName),target=/opt/decision.json,readonly",
    '--mount', "type=bind,source=$PSScriptRoot/r8_brief_to_edition_mystery_run.py,target=/opt/edition.py,readonly",
    '-w', '/app', '--entrypoint', 'python', '--env-file', (Join-Path $backend '.env'),
    '-e', 'PYTHONPATH=/app', '-e', 'DEEPSEEK_ONLY=true', '-e', 'QWEN_CHAT_ENABLED=false',
    '-e', 'OLLAMA_BASE_URL=http://ollama:11434',
    '-e', "NOVELFORGE_NOVEL_DB_PATH=$root/novels.db",
    '-e', "NOVELFORGE_WORKFLOW_DB_PATH=$root/workflow_runs.db",
    '-e', "NOVELFORGE_BLUEPRINT_DB_PATH=$root/$database",
    '-e', "NOVELFORGE_TEMPORAL_GRAPH_DB_PATH=$root/temporal_graph.db",
    '-e', "MEMORY_DB_PATH=$root/memory.db",
    '-e', "EXTERNAL_KNOWLEDGE_DB_PATH=$root/external_knowledge.db",
    '-e', "FAISS_INDEX_DIR=$root/vector_db"
)
$entry = @($RunnerImage, '-B', '-m', 'scripts.r8_plan_revision_branch', '--workspace', $workspace,
           '--authorize-planning', '--authorize-edition')
if ($PreflightOnly) {
    $run += @('--tmpfs', $workspace)
    $entry += '--preflight-only'
} else {
    $null = New-Item -ItemType Directory -Path $destination
    $run += @('--mount', "type=bind,source=$destination,target=$workspace")
}
docker @run @entry
if ($LASTEXITCODE) { throw "Isolated planning revision stopped (exit $LASTEXITCODE)." }
