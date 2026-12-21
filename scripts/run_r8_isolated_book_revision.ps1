[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet('prepare','generate','accept')][string]$Mode,
    [Parameter(Mandatory)][ValidatePattern('^r8_[a-z0-9_]+(/[a-z0-9_]+)*$')][string]$BookDirectory,
    [Parameter(Mandatory)][ValidatePattern('^[a-z0-9_-]+\.json$')][string]$Checkpoint,
    [Parameter(Mandatory)][ValidatePattern('^[a-f0-9]{64}$')][string]$TerminalSha256,
    [string]$ApproveCandidatesSha256 = '',
    [ValidatePattern('^[a-z0-9][a-z0-9.:/@_-]*$')][string]$RunnerImage = 'novelforge-roadmap21-backend-pinned:20261202'
)
$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path $PSScriptRoot -Parent
$backend = Join-Path $repoRoot 'backend'
$data = Join-Path $repoRoot 'data'
$copyRoot = Join-Path $data "r8_book_revision_$TerminalSha256"
$container = "/app/data/$BookDirectory"
if (($Mode -eq 'accept' -and $ApproveCandidatesSha256 -cnotmatch '^[a-f0-9]{64}$') -or
        ($Mode -ne 'accept' -and $ApproveCandidatesSha256)) {
    throw 'Only accept takes the exact SHA-256 of the reviewed candidate journal.'
}
function Assert-PlainBookPath([string]$Path) {
    $item = Get-Item -LiteralPath $Path -Force
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Unexpected link $Path" }
}
Assert-PlainBookPath $data
$origin = $data
foreach ($part in $BookDirectory.Split('/')) {
    $origin = Join-Path $origin $part
    Assert-PlainBookPath $origin
}
if ($origin -eq $copyRoot -or $origin.StartsWith($copyRoot + '\', [StringComparison]::OrdinalIgnoreCase)) {
    throw 'The revision workspace must be separate from the original book.'
}
Assert-PlainBookPath (Join-Path $origin 'evidence')
$parent = Join-Path $origin "evidence/$Checkpoint"
Assert-PlainBookPath $parent
if ((Get-FileHash -LiteralPath $parent).Hash -ne $TerminalSha256) { throw 'Terminal SHA-256 mismatch.' }
$source = Get-Content -LiteralPath $parent -Raw -Encoding UTF8 | ConvertFrom-Json
if ($source.checkpoint_status -ne 'terminal_book_review_not_pass' -or
    $source.orchestration_terminal.status -ne 'completed' -or $source.edition -or $source.result) {
    throw 'Expected a complete unfrozen book stopped by book review.'
}
$files = [ordered]@{
    NOVELFORGE_NOVEL_DB_PATH='novels.db'
    NOVELFORGE_BLUEPRINT_DB_PATH='blueprint_runs.db'
    NOVELFORGE_WORKFLOW_DB_PATH='workflow_runs.db'
    NOVELFORGE_TEMPORAL_GRAPH_DB_PATH='temporal_graph.db'
    MEMORY_DB_PATH='memory.db'
    EXTERNAL_KNOWLEDGE_DB_PATH='external_knowledge.db'
    FAISS_INDEX_DIR='vector_db'
}
foreach ($key in $files.Keys) {
    if ($source.run_binding.storage_paths.$key -cne "$container/$($files[$key])") {
        throw "Unexpected original path for $key"
    }
}
if (-not (Test-Path -LiteralPath $copyRoot)) {
    if ($Mode -ne 'prepare') { throw 'Prepare the isolated book revision first.' }
    $list = @($files.Values) + @('evidence')
    $inventory = @{}
    foreach ($entry in $list) {
        $path = Join-Path $origin $entry
        Assert-PlainBookPath $path
        if ($entry.EndsWith('.db')) {
            foreach ($suffix in '-wal','-shm','-journal') {
                if (Test-Path -LiteralPath ($path + $suffix)) { throw 'Original database is not quiescent.' }
            }
        }
        foreach ($f in (Get-ChildItem -LiteralPath $path -Recurse -Force)) {
            Assert-PlainBookPath $f.FullName
            if (-not $f.PSIsContainer) {
                $inventory[$f.FullName.Substring($origin.Length+1)] = (Get-FileHash -LiteralPath $f.FullName).Hash
            }
        }
    }
    New-Item -ItemType Directory -Path $copyRoot | Out-Null
    foreach ($entry in $list) {
        Copy-Item -LiteralPath (Join-Path $origin $entry) -Destination $copyRoot -Recurse
    }
    foreach ($relative in $inventory.Keys) {
        foreach ($base in $origin,$copyRoot) {
            if ((Get-FileHash -LiteralPath (Join-Path $base $relative)).Hash -ne $inventory[$relative]) {
                throw "Book data changed during copy $relative"
            }
        }
    }
    $marker = @{parent_sha256=$TerminalSha256;purpose='isolated_book_revision'} | ConvertTo-Json -Compress
    [IO.File]::WriteAllText((Join-Path $copyRoot 'revision_origin.json'),$marker,[Text.UTF8Encoding]::new($false))
}
Assert-PlainBookPath $copyRoot
$network = if ($Mode -eq 'prepare') {'none'} else {'novel-ai_default'}
$runArgs = @(
    'run','--rm','--read-only','--network',$network,
    '--mount',"type=bind,source=$backend,target=/app,readonly",
    '--mount',"type=bind,source=$copyRoot,target=$container",
    '--tmpfs','/app/data','--tmpfs','/tmp','--tmpfs','/app/logs',
    '-w','/app','--env-file',(Join-Path $backend '.env'),
    '-e','DEEPSEEK_ONLY=true','-e','QWEN_CHAT_ENABLED=false',
    '-e','OLLAMA_BASE_URL=http://ollama:11434','-e',"R8_ISOLATED_DATA_ROOT=$container"
)
foreach ($key in $files.Keys) { $runArgs += @('-e',"$key=$container/$($files[$key])") }
$runArgs += @('--entrypoint','python',$RunnerImage,'-B','-m','scripts.r8_book_revision',$Mode,
              '--checkpoint',$Checkpoint,'--sha256',$TerminalSha256)
if ($Mode -eq 'accept') { $runArgs += @('--approve-candidates-sha256',$ApproveCandidatesSha256) }
docker @runArgs
if ($LASTEXITCODE) { throw "Isolated book revision failed with exit code $LASTEXITCODE" }
