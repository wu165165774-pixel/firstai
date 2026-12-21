param(
    [ValidatePattern('^r8_[a-z0-9_]+$')]
    [string]$DataDirectoryName = 'r8_orchestration_worker_drill_20261120',
    [ValidatePattern('^$|^[a-z0-9_]+(?:/[a-z0-9_]+)*$')]
    [string]$DataSubdirectory = '',
    [string]$BlueprintEvidencePath = '',
    [string]$ResumeEvidencePath = '',
    [string]$RecoverySourcePath = '',
    [string]$RecoverySourceSha256 = '',
    [int]$RecoveryExpectedRevision = 0,
    [switch]$ConfirmTerminalRecovery,
    [string]$RedraftDecisionSha256 = '',
    [switch]$ConfirmRedraft,
    [string]$RunnerImage = '',
    [string]$RunnerNetwork = 'novel-ai_default',
    [int]$MaxAcceptedChapters = 0,
    [int]$StartChapterNumber = 0,
    [int]$EndChapterNumber = 0,
    [string]$ProductionAuthorizationId = '',
    [string]$ProductionAuthorizationExpiresAt = '',
    [switch]$AuthorizeAutomaticAcceptance,
    [switch]$PreflightOnly,
    [ValidateSet('none', 'low', 'medium', 'high')]
    [string]$ReasoningEffort = 'low',
    [ValidateSet('none', 'low', 'medium', 'high')]
    [string]$ReviewReasoningEffort = 'none'
)
$ErrorActionPreference = 'Stop'

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$isolatedRoot = "/app/data/$DataDirectoryName"
$dataRoot = (Resolve-Path -LiteralPath (Join-Path $repoRoot 'data')).Path
$hostRoot = Join-Path $dataRoot $DataDirectoryName
$checkedRoot = $dataRoot
foreach ($component in @($DataDirectoryName) + @($DataSubdirectory.Split('/', [StringSplitOptions]::RemoveEmptyEntries))) {
    $componentRoot = Join-Path $checkedRoot $component
    $item = Get-Item -LiteralPath $componentRoot
    if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Isolated R8 path components must be real directories, without links or junctions.'
    }
    $checkedRoot = $item.FullName
}
$hostRoot = $checkedRoot
if ($DataSubdirectory) {
    $isolatedRoot += "/$DataSubdirectory"
}
$scriptPath = Join-Path $repoRoot 'scripts/r8_brief_to_edition_mystery_run.py'
$stamp = Get-Date -Format 'yyyyMMddTHHmmss'
$resumeEvidence = $null
$resumeExisting = $false
$prepareRecovery = [bool]$RecoverySourcePath
if ($prepareRecovery -and $ResumeEvidencePath) {
    throw 'Terminal recovery and ordinary resume must be separate invocations.'
}
if ($prepareRecovery) {
    if (-not $ConfirmTerminalRecovery -or $RecoverySourceSha256 -cnotmatch '^[a-f0-9]{64}$' -or $RecoveryExpectedRevision -lt 1) {
        throw 'Terminal recovery requires its exact source digest, expected revision, and confirmation.'
    }
} elseif ($ConfirmTerminalRecovery -or $RecoverySourceSha256 -or $RecoveryExpectedRevision) {
    throw 'Recovery parameters require -RecoverySourcePath.'
}
if (($RedraftDecisionSha256 -or $ConfirmRedraft) -and (
    -not $ConfirmRedraft -or $RedraftDecisionSha256 -cnotmatch '^[a-f0-9]{64}$' -or
    -not ($prepareRecovery -or $ResumeEvidencePath)
)) {
    throw 'A separate redraft decision requires its digest, confirmation and scoped checkpoint.'
}
if (-not $BlueprintEvidencePath) {
    throw '-BlueprintEvidencePath must explicitly identify a fully accepted DeepSeek Blueprint.'
}
$resolvedHostRoot = (Resolve-Path -LiteralPath $hostRoot).Path
if (
    (Get-Item -LiteralPath $resolvedHostRoot).Attributes -band [IO.FileAttributes]::ReparsePoint -or
    -not $resolvedHostRoot.StartsWith($dataRoot + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)
) {
    throw 'Isolated R8 directory must stay under data, without links or junctions.'
}
$sourceEvidencePath = (Resolve-Path -LiteralPath $BlueprintEvidencePath).Path
if (-not $sourceEvidencePath.StartsWith(
    $resolvedHostRoot + [IO.Path]::DirectorySeparatorChar,
    [StringComparison]::OrdinalIgnoreCase
)) {
    throw 'Blueprint evidence must stay under the isolated R8 data root.'
}
$sourceEvidence = Get-Content -LiteralPath $sourceEvidencePath -Raw -Encoding utf8 | ConvertFrom-Json
$briefProfile = [string]$sourceEvidence.profile
if ($briefProfile -notin @('mystery', 'fantasy', 'realism', 'custom')) {
    throw 'Blueprint evidence must record a supported Book Brief profile.'
}
$preparationPath = Join-Path $resolvedHostRoot 'preparation.json'
$sourceEvidenceSha = (Get-FileHash -LiteralPath $sourceEvidencePath -Algorithm SHA256).Hash.ToLowerInvariant()
if (Test-Path -LiteralPath $preparationPath -PathType Leaf) {
    $preparation = Get-Content -LiteralPath $preparationPath -Raw -Encoding utf8 | ConvertFrom-Json
    if ($preparation.profile -ne $briefProfile -or $preparation.status -notin @('prepared_empty', 'bound_existing_isolated')) {
        throw 'Blueprint profile differs from isolated directory preparation.'
    }
    if ($preparation.status -eq 'bound_existing_isolated' -and (
        $preparation.isolated_root_confirmed -cne $true -or
        $preparation.blueprint_evidence_sha256 -ne $sourceEvidenceSha -or
        $preparation.novel_id -ne $sourceEvidence.novel_id -or
        $preparation.run_id -ne $sourceEvidence.run_id -or
        $preparation.user_id -ne $sourceEvidence.user_id -or
        $preparation.blueprint_db_name -ne $sourceEvidence.blueprint_db_name
    )) {
        throw 'Existing workspace preparation is bound to different Blueprint evidence.'
    }
} elseif ($DataDirectoryName -ne 'r8_orchestration_worker_drill_20261120' -or $DataSubdirectory) {
    throw 'Selected isolated root is missing its preparation manifest.'
}
$evidenceName = "r8_brief_to_edition_${briefProfile}_$stamp.json"
$evidencePath = Join-Path $hostRoot $evidenceName
foreach ($field in @('novel_id', 'run_id')) {
    $parsedId = [guid]::Empty
    if (-not [guid]::TryParse([string]$sourceEvidence.$field, [ref]$parsedId)) {
        throw "Blueprint evidence requires a valid $field UUID."
    }
}
if (-not $sourceEvidence.user_id -or ([string]$sourceEvidence.user_id).Length -gt 128) {
    throw 'Blueprint evidence requires its recorded user_id.'
}
if ($sourceEvidence.model_configuration.provider -ne 'deepseek') {
    throw 'Blueprint evidence must record DeepSeek generation.'
}
$acceptance = $sourceEvidence.full_book_acceptance
if (
    $acceptance.authoritative_persisted -cne $true -or
    $acceptance.full_book_acceptance_complete -cne $true -or
    $acceptance.status -ne 'accepted' -or
    $acceptance.accepted_story_arc_count -lt 1 -or
    $acceptance.accepted_chapter_plan_count -lt 1 -or
    $sourceEvidence.validation.acceptance_allowed -cne $true
) {
    throw 'Blueprint evidence must record validated, complete full-book acceptance.'
}
$blueprintDbName = [string]$sourceEvidence.blueprint_db_name
if ($blueprintDbName -cnotmatch '^blueprint_runs(?:_\d{8}T\d{6})?\.db$') {
    throw 'Blueprint evidence must identify its isolated Blueprint database.'
}
$blueprintDbPath = Join-Path $hostRoot $blueprintDbName
$sourceEvidenceRelativePath = [IO.Path]::GetRelativePath($resolvedHostRoot, $sourceEvidencePath).Replace('\', '/')
if ($ResumeEvidencePath -or $prepareRecovery) {
    $checkpointPath = if ($prepareRecovery) { $RecoverySourcePath } else { $ResumeEvidencePath }
    $resolvedResumeEvidencePath = (Resolve-Path -LiteralPath $checkpointPath).Path
    if (-not $resolvedResumeEvidencePath.StartsWith(
        $resolvedHostRoot + [IO.Path]::DirectorySeparatorChar,
        [StringComparison]::OrdinalIgnoreCase
    )) {
        throw 'Resume evidence must stay under the isolated R8 data root.'
    }
    $relativeCheckpoint = [IO.Path]::GetRelativePath($resolvedHostRoot, $resolvedResumeEvidencePath).Replace('\', '/')
    $cursor = $resolvedHostRoot
    foreach ($part in $relativeCheckpoint.Split('/')) {
        $cursor = Join-Path $cursor $part
        if ((Get-Item -LiteralPath $cursor).Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw 'Checkpoint path contains a link or junction.'
        }
    }
    $jsonOptions = @{}
    if ((Get-Command ConvertFrom-Json).Parameters.ContainsKey('DateKind')) { $jsonOptions.DateKind = 'String' }
    $resumeEvidence = Get-Content -LiteralPath $resolvedResumeEvidencePath -Raw -Encoding utf8 | ConvertFrom-Json @jsonOptions
    if ($resumeEvidence.schema_version -ne 2 -or -not $resumeEvidence.idempotency_key) {
        throw 'Expected a schema-version-2 checkpoint with its original idempotency key.'
    }
    if ($prepareRecovery) {
        $lastEvent = @($resumeEvidence.events)[-1]
        $legacyFailure = $resumeEvidence.PSObject.Properties['result'] -and $null -eq $resumeEvidence.result -and
            $resumeEvidence.state_recovery -and $resumeEvidence.orchestration_terminal.status -ceq 'failed' -and
            $resumeEvidence.terminal_error -and $resumeEvidence.terminal_error -ceq $resumeEvidence.orchestration_terminal.error -and
            $lastEvent.stage -ceq 'edition_freeze_blocked' -and $lastEvent.orchestration_status -ceq 'failed' -and
            $lastEvent.PSObject.Properties['runner_result'] -and $null -eq $lastEvent.runner_result -and
            @($lastEvent.blockers).Count -eq 1 -and $lastEvent.blockers[0] -ceq 'orchestration_failed'
        if (($resumeEvidence.result -ne 'blocked' -and -not $legacyFailure) -or $resumeEvidence.checkpoint_status -ne 'terminal_blocked' -or
            -not $resumeEvidence.finished_at -or $resumeEvidence.edition -or
            (Get-FileHash -LiteralPath $resolvedResumeEvidencePath -Algorithm SHA256).Hash.ToLowerInvariant() -cne $RecoverySourceSha256) {
            throw 'Terminal recovery requires the exact blocked parent without an Edition.'
        }
    } elseif ($null -ne $resumeEvidence.result -or $null -ne $resumeEvidence.finished_at) {
        throw 'Resume evidence must be a nonterminal schema-version-2 checkpoint.'
    }
    if (-not $prepareRecovery -and [string]$resumeEvidence.pending_redraft.decision_sha256 -cne $RedraftDecisionSha256) {
        throw 'Resume must match the pending redraft decision exactly.'
    }
    if ($RedraftDecisionSha256) {
        $decisionPath = Join-Path $resolvedHostRoot "evidence/redraft_$RedraftDecisionSha256.json"
        if ((Get-FileHash -LiteralPath $decisionPath -Algorithm SHA256).Hash.ToLowerInvariant() -cne $RedraftDecisionSha256) {
            throw 'Redraft decision digest mismatch.'
        }
    }
    if ($resumeEvidence.blueprint_source.evidence_sha256 -ne $sourceEvidenceSha) {
        throw 'Resume evidence is bound to a different accepted Blueprint evidence file.'
    }
    $savedAuthorization = $resumeEvidence.production_authorization
    if (
        -not $savedAuthorization -or
        -not $savedAuthorization.authorization_id -or
        -not $savedAuthorization.authorization_expires_at -or
        [int]$savedAuthorization.authorization_revision -lt 1
    ) {
        throw 'Resume evidence has no complete scoped production authorization.'
    }
    if (
        $ProductionAuthorizationId -and
        $ProductionAuthorizationId -ne $savedAuthorization.authorization_id
    ) {
        throw 'Resume authorization ID must match the persisted checkpoint.'
    }
    if (
        $ProductionAuthorizationExpiresAt -and
        ([DateTimeOffset]::Parse($ProductionAuthorizationExpiresAt).ToUniversalTime() -ne
         [DateTimeOffset]::Parse($savedAuthorization.authorization_expires_at).ToUniversalTime())
    ) {
        throw 'Resume authorization expiry must match the persisted checkpoint.'
    }
    $ProductionAuthorizationId = [string]$savedAuthorization.authorization_id
    $savedExpiry = $savedAuthorization.authorization_expires_at
    $ProductionAuthorizationExpiresAt = if ($savedExpiry -is [datetime]) {
        $savedExpiry.ToUniversalTime().ToString('o')
    } else { [string]$savedExpiry }
    if ([DateTimeOffset]::Parse($ProductionAuthorizationExpiresAt) -le [DateTimeOffset]::UtcNow) {
        throw 'Checkpoint production authorization has expired.'
    }
    $authorizationRevision = [int]$savedAuthorization.authorization_revision
    $evidenceName = if ($prepareRecovery) { "evidence/edition_recovered_$RecoverySourceSha256.json" } else { $relativeCheckpoint }
    $evidencePath = Join-Path $resolvedHostRoot $evidenceName
    if ($prepareRecovery -and (Test-Path -LiteralPath $evidencePath)) {
        throw 'Recovery output already exists. Use ordinary resume on the derived checkpoint.'
    }
    $resumeExisting = -not $prepareRecovery
    $savedWorkflow = $resumeEvidence.workflow
    if (-not $PSBoundParameters.ContainsKey('MaxAcceptedChapters')) { $MaxAcceptedChapters = [int]$savedWorkflow.max_accepted_chapters }
    if (-not $PSBoundParameters.ContainsKey('StartChapterNumber')) { $StartChapterNumber = [int]$savedWorkflow.start_chapter_number }
    if (-not $PSBoundParameters.ContainsKey('EndChapterNumber')) { $EndChapterNumber = [int]$savedWorkflow.end_chapter_number }
    if (-not $PSBoundParameters.ContainsKey('ReasoningEffort')) { $ReasoningEffort = [string]$savedWorkflow.chapter_reasoning_effort }
} elseif (Test-Path -LiteralPath $evidencePath) {
    throw "Refusing to overwrite existing Edition evidence: $evidencePath"
}

if (-not $resumeEvidence) {
    if (-not $AuthorizeAutomaticAcceptance) {
        throw 'A new full-book Edition run requires explicit -AuthorizeAutomaticAcceptance opt-in.'
    }
    if (-not $ProductionAuthorizationId -or $ProductionAuthorizationId.Length -gt 256) {
        throw 'A production authorization ID (1-256 characters) is required for a new Edition run.'
    }
    if ($ProductionAuthorizationExpiresAt -notmatch '(Z|[+-]\d{2}:\d{2})$') {
        throw 'ProductionAuthorizationExpiresAt must include an explicit UTC offset.'
    }
    try {
        $authorizationExpiry = [DateTimeOffset]::Parse($ProductionAuthorizationExpiresAt).ToUniversalTime()
    } catch {
        throw 'ProductionAuthorizationExpiresAt is not a valid timestamp.'
    }
    $nowUtc = [DateTimeOffset]::UtcNow
    if ($authorizationExpiry -le $nowUtc) {
        throw 'Production authorization must expire in the future.'
    }
    if ($authorizationExpiry -gt $nowUtc.AddDays(30)) {
        throw 'Isolated Edition production authorization cannot exceed 30 days.'
    }
    $ProductionAuthorizationExpiresAt = $authorizationExpiry.ToString('o')
    $authorizationRevision = 1
}

if ($MaxAcceptedChapters -lt 0) {
    throw 'MaxAcceptedChapters cannot be negative.'
}
if (($StartChapterNumber -eq 0) -ne ($EndChapterNumber -eq 0)) {
    throw 'StartChapterNumber and EndChapterNumber must both be zero or positive.'
}
if ($StartChapterNumber -lt 0 -or $EndChapterNumber -lt 0) {
    throw 'Chapter bounds cannot be negative.'
}
if ($StartChapterNumber -gt 0 -and $StartChapterNumber -gt $EndChapterNumber) {
    throw 'Chapter range is reversed.'
}

foreach ($path in @(
    (Join-Path $hostRoot 'novels.db'),
    (Join-Path $hostRoot 'workflow_runs.db'),
    (Join-Path $hostRoot 'temporal_graph.db'),
    (Join-Path $hostRoot 'memory.db'),
    (Join-Path $hostRoot 'external_knowledge.db'),
    $blueprintDbPath,
    (Join-Path $hostRoot 'vector_db')
)) {
    if (-not (Test-Path -LiteralPath $path)) {
        throw "Required isolated R8 path is missing: $path"
    }
    if ((Get-Item -LiteralPath $path).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw "Required isolated R8 paths must not be links or junctions: $path"
    }
}

# Keep the review JSON budget independent of the prose writer. An explicit
# writing effort on a new run must not turn thinking back on for reviews.
$rewriteReasoningEffort = $ReasoningEffort
if ($resumeEvidence) {
    if ($ReasoningEffort -cne $savedWorkflow.chapter_reasoning_effort -or
        ($PSBoundParameters.ContainsKey('ReviewReasoningEffort') -and
         $ReviewReasoningEffort -cne $savedWorkflow.review_reasoning_effort)) {
        throw 'Reasoning settings must match the persisted checkpoint.'
    }
    $ReviewReasoningEffort = [string]$savedWorkflow.review_reasoning_effort
    if ($savedWorkflow.PSObject.Properties['rewrite_reasoning_effort']) {
        $rewriteReasoningEffort = [string]$savedWorkflow.rewrite_reasoning_effort
    }
    foreach ($effort in @($ReasoningEffort, $ReviewReasoningEffort, $rewriteReasoningEffort)) {
        if ($effort -cnotin @('none', 'low', 'medium', 'high')) {
            throw 'Checkpoint has an invalid reasoning effort.'
        }
    }
}
$authorizationConfirmed = [int]$AuthorizeAutomaticAcceptance.IsPresent
if ($PreflightOnly) {
    [pscustomobject]@{
        status = 'preflight_passed'
        host_root = $resolvedHostRoot
        container_root = $isolatedRoot
        evidence_output = "$isolatedRoot/$evidenceName"
        prepare_recovery = $prepareRecovery
        resume_existing = $resumeExisting
        blueprint_db_name = $blueprintDbName
        blueprint_evidence_sha256 = $sourceEvidenceSha
        profile = $briefProfile
        chapter_reasoning_effort = $ReasoningEffort
        review_reasoning_effort = $ReviewReasoningEffort
        rewrite_reasoning_effort = $rewriteReasoningEffort
        authorization_confirmed = $authorizationConfirmed
        model_requests = 0
        runtime_domain_validation_pending = $true
    } | ConvertTo-Json -Compress
    return
}

$idempotencyKey = if ($resumeEvidence) {
    [string]$resumeEvidence.idempotency_key
} else {
    "r8-brief-to-edition-$briefProfile-$stamp"
}
$runnerSha = (Get-FileHash -LiteralPath $scriptPath -Algorithm SHA256).Hash.ToLowerInvariant()

$envArgs = @(
    '-i',
    '-e', "R8_ISOLATED_DATA_ROOT=$isolatedRoot",
    '-e', 'R8_ISOLATED_DATA_PARENT=/app/data',
    '-e', "R8_BRIEF_TO_EDITION_NOVEL_ID=$($sourceEvidence.novel_id)",
    '-e', "R8_BRIEF_TO_EDITION_USER_ID=$($sourceEvidence.user_id)",
    '-e', "R8_BRIEF_TO_EDITION_BLUEPRINT_RUN_ID=$($sourceEvidence.run_id)",
    '-e', "R8_BRIEF_TO_EDITION_AUTHORIZATION_ID=$ProductionAuthorizationId",
    '-e', "R8_BRIEF_TO_EDITION_AUTHORIZATION_REVISION=$authorizationRevision",
    '-e', "R8_BRIEF_TO_EDITION_AUTHORIZATION_EXPIRES_AT=$ProductionAuthorizationExpiresAt",
    '-e', "R8_BRIEF_TO_EDITION_AUTHORIZATION_CONFIRMED=$authorizationConfirmed",
    '-e', "R8_BRIEF_TO_EDITION_BLUEPRINT_EVIDENCE=$isolatedRoot/$sourceEvidenceRelativePath",
    '-e', "R8_BRIEF_TO_EDITION_BLUEPRINT_EVIDENCE_SHA256=$sourceEvidenceSha",
    '-e', 'R8_BRIEF_TO_EDITION_PROVIDER=deepseek',
    '-e', "R8_BRIEF_TO_EDITION_RESUME_EXISTING=$([int]$resumeExisting)",
    '-e', "R8_BRIEF_TO_EDITION_RUNNER_SHA256=$runnerSha",
    '-e', 'DEEPSEEK_ONLY=true',
    '-e', 'QWEN_CHAT_ENABLED=false',
    '-e', 'R8_BRIEF_TO_EDITION_MAX_CHAPTER_ATTEMPTS=3',
    '-e', "R8_BRIEF_TO_EDITION_MAX_ACCEPTED_CHAPTERS=$MaxAcceptedChapters",
    '-e', "R8_BRIEF_TO_EDITION_IDEMPOTENCY_KEY=$idempotencyKey",
    '-e', "R8_BRIEF_TO_EDITION_EVIDENCE_OUTPUT=$isolatedRoot/$evidenceName",
    '-e', 'R8_BRIEF_TO_EDITION_WORKFLOW_TIMEOUT_SECONDS=1800',
    '-e', "R8_BRIEF_TO_EDITION_REVIEW_REASONING_EFFORT=$ReviewReasoningEffort",
    '-e', "R8_BRIEF_TO_EDITION_CHAPTER_REASONING_EFFORT=$ReasoningEffort",
    '-e', "R8_BRIEF_TO_EDITION_REWRITE_REASONING_EFFORT=$rewriteReasoningEffort",
    '-e', "NOVELFORGE_NOVEL_DB_PATH=$isolatedRoot/novels.db",
    '-e', "NOVELFORGE_BLUEPRINT_DB_PATH=$isolatedRoot/$blueprintDbName",
    '-e', "NOVELFORGE_WORKFLOW_DB_PATH=$isolatedRoot/workflow_runs.db",
    '-e', "NOVELFORGE_TEMPORAL_GRAPH_DB_PATH=$isolatedRoot/temporal_graph.db",
    '-e', "MEMORY_DB_PATH=$isolatedRoot/memory.db",
    '-e', "EXTERNAL_KNOWLEDGE_DB_PATH=$isolatedRoot/external_knowledge.db",
    '-e', "FAISS_INDEX_DIR=$isolatedRoot/vector_db"
)
if ($StartChapterNumber -gt 0) {
    $envArgs += @(
        '-e', "R8_BRIEF_TO_EDITION_START_CHAPTER_NUMBER=$StartChapterNumber",
        '-e', "R8_BRIEF_TO_EDITION_END_CHAPTER_NUMBER=$EndChapterNumber"
    )
}
if ($resumeEvidence -and $savedWorkflow.model) {
    $envArgs += @('-e', "R8_BRIEF_TO_EDITION_MODEL=$($savedWorkflow.model)")
}
if ($prepareRecovery) {
    $envArgs += @(
        '-e', "R8_BRIEF_TO_EDITION_RECOVERY_SOURCE=$isolatedRoot/$relativeCheckpoint",
        '-e', "R8_BRIEF_TO_EDITION_RECOVERY_SOURCE_SHA256=$RecoverySourceSha256",
        '-e', "R8_BRIEF_TO_EDITION_RECOVERY_EXPECTED_REVISION=$RecoveryExpectedRevision",
        '-e', 'R8_BRIEF_TO_EDITION_RECOVERY_CONFIRMED=true'
    )
}
if ($RedraftDecisionSha256) {
    $envArgs += @('-e', "R8_BRIEF_TO_EDITION_REDRAFT_SHA256=$RedraftDecisionSha256",
                  '-e', 'R8_BRIEF_TO_EDITION_REDRAFT_CONFIRMED=true')
}
if ($RunnerImage) {
    if ($RunnerImage.StartsWith('-')) { throw 'Invalid runner image.' }
    if ($prepareRecovery) { $RunnerNetwork = 'none' }
    $backendRoot = Join-Path $repoRoot 'backend'
    $runArgs = @(
        'run', '--rm', '--read-only', '--network', $RunnerNetwork,
        '--mount', "type=bind,source=$backendRoot,target=/app,readonly",
        '--mount', "type=bind,source=$scriptPath,target=/opt/edition.py,readonly",
        '--mount', "type=bind,source=$resolvedHostRoot,target=$isolatedRoot",
        '--tmpfs', '/app/data', '--tmpfs', '/tmp', '--tmpfs', '/app/logs',
        '-w', '/app', '-e', 'PYTHONPATH=/app', '-e', 'OLLAMA_BASE_URL=http://ollama:11434',
        '--env-file', (Join-Path $backendRoot '.env'), '--entrypoint', 'python'
    ) + $envArgs + @($RunnerImage, '-B', '/opt/edition.py')
    docker @runArgs
} else {
    $envArgs += @('novelforge-backend', 'python', '-')
    Get-Content -LiteralPath $scriptPath -Raw -Encoding utf8 | docker exec @envArgs
}
if ($LASTEXITCODE -ne 0) {
    throw "Isolated Edition runner failed with exit code $LASTEXITCODE"
}

Write-Output "Evidence: $evidencePath"
