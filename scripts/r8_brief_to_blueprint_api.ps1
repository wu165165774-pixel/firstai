$ErrorActionPreference = 'Stop'

$base = 'http://localhost:18080/api/v1'
$fixture = Get-Content (Join-Path (Get-Location) 'data/r8_book_brief_mystery_v1.json') -Raw | ConvertFrom-Json
$stamp = Get-Date -Format 'yyyyMMddTHHmmss'
$userId = "r8-brief-edition-20260903T$stamp"
$evidencePath = Join-Path (Get-Location) "data/r8_brief_to_blueprint_mystery_api_$stamp.json"
$evidence = [ordered]@{
    schema_version = 1
    started_at = (Get-Date).ToUniversalTime().ToString('o')
    profile = 'mystery'
    fixture_digest = [string]$fixture.fixture_digest
    user_id = $userId
    novel_id = $null
    run_id = $null
    events = @()
    arc_batches = @()
    chapter_batches = @()
}

function Save-Evidence {
    $evidence | ConvertTo-Json -Depth 30 | Set-Content -LiteralPath $evidencePath -Encoding utf8
}

function Invoke-Nf {
    param(
        [Parameter(Mandatory=$true)][string]$Method,
        [Parameter(Mandatory=$true)][string]$Path,
        [object]$Body,
        [hashtable]$Headers = @{}
    )
    $params = @{ Uri = "$base$Path"; Method = $Method; TimeoutSec = 3600; Headers = $Headers }
    if ($null -ne $Body) {
        $params.ContentType = 'application/json; charset=utf-8'
        $params.Body = ($Body | ConvertTo-Json -Depth 30 -Compress)
    }
    try {
        return Invoke-RestMethod @params
    } catch {
        $detail = $_.ErrorDetails.Message
        throw "NovelForge API $Method $Path failed: $detail"
    }
}

$brief = $fixture.brief
$projectBody = [ordered]@{
    user_id = $userId
    title = $brief.title
    genre = $brief.genre
    premise = $brief.premise
    language = $brief.language
    target_word_count = $brief.target_word_count
    status = 'planning'
    style_guide = $brief.style_guide
    constraints = $brief.constraints
}
$projectResponse = Invoke-Nf -Method POST -Path '/novels' -Body $projectBody
$project = $projectResponse.data
$evidence.novel_id = [string]$project.novel_id

$briefBody = [ordered]@{}
foreach ($property in $brief.PSObject.Properties) {
    if ($property.Name -ne 'expected_project_revision') {
        $briefBody[$property.Name] = $property.Value
    }
}
$briefBody.expected_project_revision = [int]$project.revision
$savedBrief = (Invoke-Nf -Method PATCH -Path "/novels/$($project.novel_id)/book-brief" -Body $briefBody).data
$evidence.brief = [ordered]@{
    project_revision = [int]$savedBrief.project_revision
    ready_for_outline = [bool]$savedBrief.is_ready_for_outline
    blocking_fields = @($savedBrief.blocking_fields)
}
Save-Evidence

$runBody = [ordered]@{
    user_id = $userId
    instruction = '严格依据固定 Book Brief 生成完整、可执行的二十章悬疑蓝图。Story Bible 的可用人物只有沈璃、林昭；所有 character_id、character_name、character_ids 只能使用沈璃或林昭，绝对不要使用档案馆长、档案馆保守派、城主府、无人机等组织、地点或物件。所有章节 scene beat 的 order 必须从 1 开始连续递增；保持公平推理和可核对物证。每个 Story Arc 必须原样回显 fixed chapter range 的 target_chapter_start 与 target_chapter_end；turning_points 中每一项必须使用精确键 turning_point_id、order、title、description、consequence、character_ids，禁止任何键名变体。'
    provider = 'deepseek'
    use_memory = $false
    reasoning_effort = 'medium'
    story_bible_temperature = 0.25
    novel_plan_temperature = 0.2
    story_bible_max_tokens = 6500
    novel_plan_max_tokens = 5000
    metadata = [ordered]@{ fixture_profile = 'mystery'; fixture_digest = [string]$fixture.fixture_digest; acceptance = 'r8_brief_to_edition_v3'; retry_source = 'fresh_run_after_arc_json_audit' }
}
$runResponse = Invoke-Nf -Method POST -Path "/novels/$($project.novel_id)/blueprints/runs" -Body $runBody -Headers @{ 'Idempotency-Key' = "r8-mystery-third-api-$userId" }
$run = $runResponse.data.run
$evidence.run_id = [string]$run.run_id
$evidence.events += [ordered]@{ at = (Get-Date).ToUniversalTime().ToString('o'); stage = 'created'; status = $run.status; revision = [int]$run.revision }
Save-Evidence

for ($attempt = 1; $attempt -le 6; $attempt++) {
    if ($run.status -notin @('pending_story_bible', 'pending_novel_plan')) { break }
    $stage = if ($run.status -eq 'pending_story_bible') { 'story_bible' } else { 'novel_plan' }
    try {
        $run = (Invoke-Nf -Method POST -Path "/novels/$($project.novel_id)/blueprints/runs/$($run.run_id)/resume" -Body ([ordered]@{ user_id = $userId; expected_revision = [int]$run.revision })).data
        $evidence.events += [ordered]@{ at = (Get-Date).ToUniversalTime().ToString('o'); stage = $stage; attempt = $attempt; status = $run.status; revision = [int]$run.revision; candidate_revision = [int]$run.candidate_revision }
    } catch {
        $current = (Invoke-Nf -Method GET -Path "/novels/$($project.novel_id)/blueprints/runs/$($run.run_id)?user_id=$userId").data
        $run = $current
        $evidence.events += [ordered]@{ at = (Get-Date).ToUniversalTime().ToString('o'); stage = $stage; attempt = $attempt; status = 'error'; revision = [int]$run.revision; error = $_.Exception.Message }
    }
    Save-Evidence
}
if ($run.status -ne 'ready') { throw "Blueprint candidate did not become ready: $($run.status)" }

$compileQuery = "?user_id=$userId&preferred_arc_chapter_count=4&fallback_chapter_word_count=4000&tolerance_ratio=0.05"
$compiled = (Invoke-Nf -Method GET -Path "/novels/$($project.novel_id)/blueprints/runs/$($run.run_id)/candidate/full-book-compilation$compileQuery").data
$saveCompilationBody = [ordered]@{
    user_id = $userId
    expected_revision = [int]$run.revision
    preferred_arc_chapter_count = 4
    fallback_chapter_word_count = 4000
    tolerance_ratio = 0.05
}
$run = (Invoke-Nf -Method POST -Path "/novels/$($project.novel_id)/blueprints/runs/$($run.run_id)/candidate/full-book-compilation" -Body $saveCompilationBody).data
$artifact = $run.full_book_compilation_artifact
$evidence.events += [ordered]@{ at = (Get-Date).ToUniversalTime().ToString('o'); stage = 'full_book_compilation'; status = $run.status; revision = [int]$run.revision; compilation_revision = [int]$artifact.compilation_revision; chapter_count = @($artifact.compilation.chapters).Count; arc_count = @($artifact.compilation.arcs).Count; word_count = [int]$artifact.compilation.total_word_count }
Save-Evidence

for ($attempt = 1; $attempt -le 25; $attempt++) {
    $body = [ordered]@{ user_id = $userId; expected_revision = [int]$run.revision; max_items = 5; retry_failed = $true; instruction = '可用人物只有沈璃、林昭；所有 character_id、character_name、character_ids 只能使用沈璃或林昭，绝对不要使用组织、地点或物件名称。每个 Story Arc 必须回显 fixed chapter range；turning_points 使用精确键 turning_point_id、order、title、description、consequence、character_ids。'; lease_seconds = 900 }
    $result = Invoke-Nf -Method POST -Path "/novels/$($project.novel_id)/blueprints/runs/$($run.run_id)/candidate/story-arcs/generate-batch" -Body $body
    $run = $result.data.run
    $entry = [ordered]@{ at = (Get-Date).ToUniversalTime().ToString('o'); attempt = $attempt; status = $run.status; revision = [int]$run.revision; claimed_count = [int]$result.data.claimed_count; ready_count = [int]$result.data.ready_count; failed_count = [int]$result.data.failed_count; remaining_count = [int]$result.data.remaining_count }
    $evidence.arc_batches += $entry
    Save-Evidence
    if ([int]$result.data.remaining_count -eq 0) { break }
    if ([int]$result.data.claimed_count -eq 0 -and [int]$result.data.failed_count -eq 0) { throw 'Arc generation made no progress' }
}

for ($attempt = 1; $attempt -le 35; $attempt++) {
    $body = [ordered]@{ user_id = $userId; expected_revision = [int]$run.revision; max_items = 5; retry_failed = $true; instruction = 'Chapter Plan 必须回显 fixed chapter_number 和 candidate_arc_id；所有 scene_beats 使用精确 order 1..N 连续整数，所有 character_ids 必须来自 Story Bible。'; lease_seconds = 900 }
    $result = Invoke-Nf -Method POST -Path "/novels/$($project.novel_id)/blueprints/runs/$($run.run_id)/candidate/chapters/generate-batch" -Body $body
    $run = $result.data.run
    $entry = [ordered]@{ at = (Get-Date).ToUniversalTime().ToString('o'); attempt = $attempt; status = $run.status; revision = [int]$run.revision; claimed_count = [int]$result.data.claimed_count; ready_count = [int]$result.data.ready_count; failed_count = [int]$result.data.failed_count; remaining_count = [int]$result.data.remaining_count; blocked_by_arc_count = [int]$result.data.blocked_by_arc_count }
    $evidence.chapter_batches += $entry
    Save-Evidence
    if ([int]$result.data.remaining_count -eq 0) { break }
    if ([int]$result.data.claimed_count -eq 0 -and [int]$result.data.failed_count -eq 0) { throw 'Chapter generation made no progress' }
}

$validation = (Invoke-Nf -Method GET -Path "/novels/$($project.novel_id)/blueprints/runs/$($run.run_id)/candidate/full-book-validation?user_id=$userId").data
$evidence.validation = $validation
Save-Evidence
if (-not [bool]$validation.acceptance_allowed) { throw "Full-book validation blocked acceptance: $($validation.issues.code -join ',')" }

$acceptBody = [ordered]@{ user_id = $userId; expected_revision = [int]$run.revision; confirm_unresolved_requirements = $true; lease_seconds = 900 }
$accepted = (Invoke-Nf -Method POST -Path "/novels/$($project.novel_id)/blueprints/runs/$($run.run_id)/accept-full-book" -Body $acceptBody).data
$run = $accepted.run
$evidence.full_book_acceptance = [ordered]@{ at = (Get-Date).ToUniversalTime().ToString('o'); status = $run.status; revision = [int]$run.revision; accepted_story_arc_count = [int]$accepted.accepted_story_arc_count; accepted_chapter_plan_count = [int]$accepted.accepted_chapter_plan_count; authoritative_persisted = [bool]$run.authoritative_persisted; full_book_acceptance_complete = [bool]$run.full_book_acceptance_complete }
$evidence.finished_at = (Get-Date).ToUniversalTime().ToString('o')
Save-Evidence
$evidence.full_book_acceptance | ConvertTo-Json -Depth 10
