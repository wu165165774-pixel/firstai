param(
    [ValidatePattern('^r8_[a-z0-9_]+$')]
    [string]$DataDirectoryName = 'r8_orchestration_worker_drill_20261120',
    [ValidateSet('mystery', 'fantasy', 'realism')]
    [string]$BriefProfile = 'mystery',
    [string]$ResumeEvidencePath = '',
    [string]$ResumeBlueprintDbName = '',
    [string]$StopAfterStage = '',
    [string]$ChapterPlanInstructionPath = '',
    [string]$SupervisorDecisionProfile = '',
    [string]$NewRunFromNovelId = '',
    [ValidateSet('none', 'low', 'medium', 'high')]
    [string]$ReasoningEffort = 'medium'
)
$ErrorActionPreference = 'Stop'
if ($SupervisorDecisionProfile -and $BriefProfile -ne 'mystery') {
    throw 'SupervisorDecisionProfile is specific to the mystery Brief.'
}
if ($NewRunFromNovelId -and ($ResumeEvidencePath -or $SupervisorDecisionProfile)) {
    throw '-NewRunFromNovelId uses the current Brief and cannot resume an old run or apply a profile.'
}
if ($NewRunFromNovelId) {
    $parsedNovelId = [guid]::Empty
    if (-not [guid]::TryParse($NewRunFromNovelId, [ref]$parsedNovelId)) {
        throw '-NewRunFromNovelId must be a novel UUID.'
    }
}

if ($StopAfterStage -and $StopAfterStage -notin @('story_bible', 'novel_plan')) {
    throw '-StopAfterStage must be story_bible or novel_plan.'
}
if ($ChapterPlanInstructionPath -and $BriefProfile -notin @('fantasy', 'realism')) {
    throw '-ChapterPlanInstructionPath requires fantasy or realism.'
}
if (
    $SupervisorDecisionProfile -and
    $SupervisorDecisionProfile -ne 'supervisor_approved_options_a_20261128'
) {
    throw 'Unsupported -SupervisorDecisionProfile.'
}
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$stamp = Get-Date -Format 'yyyyMMddTHHmmss'
$dataRoot = (Resolve-Path -LiteralPath (Join-Path $repoRoot 'data')).Path
$hostRoot = Join-Path $dataRoot $DataDirectoryName
$resolvedHostRoot = (Resolve-Path -LiteralPath $hostRoot).Path
if (
    (Get-Item -LiteralPath $resolvedHostRoot).Attributes -band [IO.FileAttributes]::ReparsePoint -or
    (Split-Path -Parent $resolvedHostRoot) -ne $dataRoot
) {
    throw 'Isolated R8 directory must be a direct data child, without links or junctions.'
}
$chapterPlanInstruction = ''
if ($ChapterPlanInstructionPath) {
    $resolvedInstructionPath = (Resolve-Path -LiteralPath $ChapterPlanInstructionPath).Path
    if (-not $resolvedInstructionPath.StartsWith(
        $resolvedHostRoot + [IO.Path]::DirectorySeparatorChar,
        [StringComparison]::OrdinalIgnoreCase
    )) {
        throw 'Chapter plan instruction must stay under the selected isolated R8 data root.'
    }
    if ((Get-Item -LiteralPath $resolvedInstructionPath).PSIsContainer) {
        throw 'Chapter plan instruction must be a file.'
    }
    $chapterPlanInstruction = Get-Content -LiteralPath $resolvedInstructionPath -Raw -Encoding utf8
    if (-not $chapterPlanInstruction.Trim() -or $chapterPlanInstruction.Length -gt 4000) {
        throw 'Chapter plan instruction must be non-empty and at most 4000 characters.'
    }
}
$relativeEvidence = "blueprint_${BriefProfile}_$stamp.json"
$isolatedRoot = "/app/data/$DataDirectoryName"
$preparationPath = Join-Path $resolvedHostRoot 'preparation.json'
if (Test-Path -LiteralPath $preparationPath -PathType Leaf) {
    $preparation = Get-Content -LiteralPath $preparationPath -Raw -Encoding utf8 | ConvertFrom-Json
    if ($preparation.status -ne 'prepared_empty' -or $preparation.profile -ne $BriefProfile) {
        throw 'Selected directory preparation does not match the requested fixed Book Brief profile.'
    }
} elseif ($DataDirectoryName -ne 'r8_orchestration_worker_drill_20261120') {
    throw 'Prepare a new isolated root with scripts.prepare_r8_isolated_book before running.'
}
$resume = $null
$blueprintDbName = "blueprint_runs_$stamp.db"
if ($ResumeEvidencePath) {
    $resolvedResumePath = (Resolve-Path -LiteralPath $ResumeEvidencePath).Path
    if (-not $resolvedResumePath.StartsWith(
        $resolvedHostRoot + [IO.Path]::DirectorySeparatorChar,
        [StringComparison]::OrdinalIgnoreCase
    )) {
        throw 'Resume evidence must stay under the selected isolated R8 data root.'
    }
    $resume = Get-Content -LiteralPath $resolvedResumePath -Raw -Encoding utf8 | ConvertFrom-Json
    if ($resume.profile -ne $BriefProfile) {
        throw 'Resume evidence profile differs from -BriefProfile.'
    }
    if (-not $resume.novel_id -or -not $resume.run_id -or -not $resume.user_id) {
        throw 'Resume evidence must include novel_id, run_id, and user_id.'
    }
    $relativeEvidence = "blueprint_${BriefProfile}_resume_$stamp.json"
    $blueprintDbName = if ($ResumeBlueprintDbName) {
        $ResumeBlueprintDbName
    } else {
        [string]$resume.blueprint_db_name
    }
    if ($blueprintDbName -notmatch '^blueprint_runs_\d{8}T\d{6}\.db$') {
        throw 'Resume requires a specific blueprint_db_name from evidence or -ResumeBlueprintDbName.'
    }
    $resumeBlueprintDb = Join-Path $resolvedHostRoot $blueprintDbName
    if (-not (Test-Path -LiteralPath $resumeBlueprintDb -PathType Leaf)) {
        throw "Resume Blueprint database is missing: $resumeBlueprintDb"
    }
} elseif ($ResumeBlueprintDbName) {
    throw '-ResumeBlueprintDbName requires -ResumeEvidencePath.'
}

$requiredFiles = @(
    (Join-Path $hostRoot 'novels.db'),
    (Join-Path $hostRoot 'workflow_runs.db'),
    (Join-Path $hostRoot 'temporal_graph.db'),
    (Join-Path $hostRoot 'memory.db'),
    (Join-Path $hostRoot 'external_knowledge.db')
)
foreach ($path in $requiredFiles) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw "Required isolated database is missing: $path"
    }
}

$scriptPath = Join-Path $repoRoot 'scripts/r8_brief_to_blueprint_mystery_run.py'
$envArgs = @(
    '-i',
    '-e', "R8_ISOLATED_DATA_ROOT=$isolatedRoot",
    '-e', "R8_BOOK_BRIEF_PROFILE=$BriefProfile",
    '-e', "NOVELFORGE_NOVEL_DB_PATH=$isolatedRoot/novels.db",
    '-e', "NOVELFORGE_BLUEPRINT_DB_PATH=$isolatedRoot/$blueprintDbName",
    '-e', "NOVELFORGE_WORKFLOW_DB_PATH=$isolatedRoot/workflow_runs.db",
    '-e', "NOVELFORGE_TEMPORAL_GRAPH_DB_PATH=$isolatedRoot/temporal_graph.db",
    '-e', "MEMORY_DB_PATH=$isolatedRoot/memory.db",
    '-e', "EXTERNAL_KNOWLEDGE_DB_PATH=$isolatedRoot/external_knowledge.db",
    '-e', "FAISS_INDEX_DIR=$isolatedRoot/vector_db",
    '-e', 'DEEPSEEK_ONLY=true',
    '-e', 'QWEN_CHAT_ENABLED=false',
    '-e', "R8_BLUEPRINT_REASONING_EFFORT=$ReasoningEffort",
    '-e', "R8_BLUEPRINT_EVIDENCE_OUTPUT=$isolatedRoot/$relativeEvidence"
)
if ($resume) {
    $envArgs += @(
        '-e', "R8_BLUEPRINT_EXISTING_NOVEL_ID=$($resume.novel_id)",
        '-e', "R8_BLUEPRINT_EXISTING_RUN_ID=$($resume.run_id)",
        '-e', "R8_BLUEPRINT_EXISTING_USER_ID=$($resume.user_id)"
    )
} elseif ($NewRunFromNovelId) {
    $envArgs += @('-e', "R8_BLUEPRINT_EXISTING_NOVEL_ID=$NewRunFromNovelId")
}
if ($StopAfterStage) {
    $envArgs += @('-e', "R8_BLUEPRINT_STOP_AFTER_STAGE=$StopAfterStage")
}
if ($chapterPlanInstruction) {
    $envArgs += @('-e', "R8_CHAPTER_PLAN_ADDITIONAL_INSTRUCTION=$chapterPlanInstruction")
}
if ($SupervisorDecisionProfile) {
    $envArgs += @(
        '-e',
        "R8_SUPERVISOR_DECISION_PROFILE=$SupervisorDecisionProfile"
    )
}
$envArgs += @('novelforge-backend', 'python', '-')

Get-Content -LiteralPath $scriptPath -Raw -Encoding utf8 | docker exec @envArgs
if ($LASTEXITCODE -ne 0) {
    throw "Isolated Blueprint runner failed with exit code $LASTEXITCODE"
}

Write-Output "Evidence: $(Join-Path $resolvedHostRoot $relativeEvidence)"
