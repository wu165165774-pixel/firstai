param(
    [string]$AccessToken = "",
    [int]$WorkflowAttempts = 2,
    [int]$PlannerAttempts = 3,
    [string]$ExpectedVersion = "1.1.0",
    [string]$BaselineVersion = "1.0.0",
    [switch]$Isolated,
    [switch]$AllowProductionMutation,
    [switch]$PreflightOnly,
    [string]$ReuseOllamaVolumeName = ""
)

$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Net.Http
$repoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $repoRoot

$runStamp = Get-Date -Format "yyyyMMddTHHmmss"

function Get-Sha256Hex {
    param([byte[]]$Bytes)
    $sha256 = [System.Security.Cryptography.SHA256]::Create()
    try {
        $digest = $sha256.ComputeHash($Bytes)
    }
    finally {
        $sha256.Dispose()
    }
    return [System.BitConverter]::ToString($digest).Replace("-", "").ToLowerInvariant()
}

$runScriptText = [System.IO.File]::ReadAllText($PSCommandPath)
$runScriptText = $runScriptText.Replace("`r`n", "`n").Replace("`r", "`n")
$runScriptBytes = [System.Text.UTF8Encoding]::new($false).GetBytes($runScriptText)
$runScriptSha256 = Get-Sha256Hex -Bytes $runScriptBytes
$userId = "v1-release-journey-$runStamp"
$canonicalCharacterName = (
    [string][char]0x6797 + [string][char]0x821F
)
$chapterTargetMinimum = 3300
$chapterTargetMaximum = 4500
$chapterTargetAim = 3600
$chapterHardMaximum = 8000
$chapterTerminalSentence = "${canonicalCharacterName}在11月8日右侧写下11月10日。"
$chapterBoundaryContract = @{
    minimum_non_whitespace_characters = $chapterTargetMinimum
    preferred_maximum_non_whitespace_characters = $chapterTargetMaximum
    maximum_non_whitespace_characters = $chapterHardMaximum
    closing_markers = @($chapterTerminalSentence)
    closing_must_be_terminal = $true
}
$previousPythonPath = $env:PYTHONPATH
$previousBindHost = $env:NOVELFORGE_BIND_HOST
$previousDebug = $env:DEBUG
$previousOverride = $env:ALLOW_INSECURE_NETWORK_EXPOSURE
$previousDeepSeekApiKey = $env:DEEPSEEK_API_KEY
$previousDeepSeekModel = $env:DEEPSEEK_MODEL
$previousRegressionBaseImage = $env:NOVELFORGE_BACKEND_BASE_IMAGE
$previousRegressionTestImage = $env:NOVELFORGE_BACKEND_TEST_IMAGE
$env:PYTHONPATH = (Resolve-Path .\backend).Path
$env:NOVELFORGE_BIND_HOST = "127.0.0.1"
$env:DEBUG = "false"
$env:ALLOW_INSECURE_NETWORK_EXPOSURE = "false"
$composeBaseArgs = @()
$composeWorkerArgs = @("-f", ".\docker-compose.yml", "-f", ".\docker-compose.worker.yml")
$apiRoot = "http://127.0.0.1:18080/api/v1"
$frontendRoot = "http://127.0.0.1:18081"
$ollamaRoot = "http://127.0.0.1:11434"
$backendContainer = "novelforge-backend"
$workerContainer = "novelforge-worker"
$ollamaContainer = "novelforge-ollama"
$backendImageName = "novel-ai-backend"
$frontendImageName = "novel-ai-frontend"
$workerImageName = "novel-ai-worker"
$composeOverridePath = $null
$composeProjectName = $null
$regressionProjectName = "novelforge-10e-$runStamp-regression".ToLowerInvariant()
$regressionComposeArgs = @(
    "-p", $regressionProjectName,
    "-f", ".\docker-compose.test-isolated.yml"
)
$regressionImageName = "novelforge-10e-backend-test-$runStamp".ToLowerInvariant()
$isolatedDataDirectory = $null
$ollamaVolumeName = $null
$ollamaVolumeExternal = $false
$retrievalModelManifestSha256 = "ac6da0dfba84a81fdbfbaf330198c33cd77c4cdfc53e8bc50eb581914a15621d"
$retrievalModelConfigDigest = "9202febed9e2dadac14bca089be90864571336fa9f4375b690a26ed548957fde"
$retrievalModelConfigSize = 266
$retrievalModelLayerDigest = "06507c7b42688469c4e7298b0a1e16deff06caf291cf0a5b278c308249c3e439"
$retrievalModelLayerSize = 639150592
$productionDatabasePath = Join-Path $repoRoot "data\novels.db"
$productionDatabaseSha256Before = $null

function Get-BackendEnvironmentValue {
    param([string]$Name)
    $environmentFile = Join-Path $repoRoot "backend\.env"
    if (-not (Test-Path -LiteralPath $environmentFile -PathType Leaf)) {
        throw "Required Backend environment file is missing: backend/.env"
    }
    $line = [System.IO.File]::ReadAllLines($environmentFile) |
        Where-Object { $_ -match "^\s*$([regex]::Escape($Name))\s*=" } |
        Select-Object -First 1
    if ($null -eq $line) { return $null }
    $value = ([string]$line -split "=", 2)[1].Trim()
    if (
        $value.Length -ge 2 -and
        (($value.StartsWith('"') -and $value.EndsWith('"')) -or
            ($value.StartsWith("'") -and $value.EndsWith("'")))
    ) {
        $value = $value.Substring(1, $value.Length - 2)
    }
    return $value
}

if ($Isolated) {
    $composeProjectName = "novelforge-10e-$runStamp".ToLowerInvariant()
    $ollamaVolumeName = "$composeProjectName-ollama-data"
    if ($ReuseOllamaVolumeName) {
        if ($ReuseOllamaVolumeName -notmatch '^novelforge-10e-\d{8}t\d{6}-ollama-data$') {
            throw "Reusable Ollama volume must belong to a timestamped isolated 10E project."
        }
        $volumeJson = docker volume inspect $ReuseOllamaVolumeName
        if ($LASTEXITCODE -ne 0) {
            throw "Reusable isolated Ollama volume does not exist: $ReuseOllamaVolumeName"
        }
        $volumeInfo = @($volumeJson | ConvertFrom-Json)[0]
        $expectedVolumeProject = $ReuseOllamaVolumeName -replace '-ollama-data$', ''
        if (
            $volumeInfo.Name -ne $ReuseOllamaVolumeName -or
            $volumeInfo.Labels.'com.docker.compose.project' -ne $expectedVolumeProject -or
            $volumeInfo.Labels.'com.docker.compose.volume' -ne 'isolated_ollama_data'
        ) {
            throw "Reusable volume is not the isolated Ollama volume for its 10E project."
        }
        $ollamaVolumeName = $ReuseOllamaVolumeName
        $ollamaVolumeExternal = $true
    }
    $isolatedDataDirectory = "roadmap_10e_$runStamp"
    $isolatedDataPath = Join-Path $repoRoot "data\$isolatedDataDirectory"
    if (-not (Test-Path -LiteralPath $productionDatabasePath -PathType Leaf)) {
        throw "Production database is missing, so isolation cannot be verified."
    }
    $productionDatabaseSha256Before = (Get-FileHash -Algorithm SHA256 -LiteralPath $productionDatabasePath).Hash.ToLowerInvariant()

    $deepSeekApiKey = Get-BackendEnvironmentValue -Name "DEEPSEEK_API_KEY"
    $deepSeekModel = Get-BackendEnvironmentValue -Name "DEEPSEEK_MODEL"
    if (-not $deepSeekApiKey -or -not $deepSeekModel) {
        throw "DeepSeek API credentials are not configured for the isolated journey."
    }
    $isolatedPorts = @{
        backend = 0
        frontend = 0
        ollama = 0
    }
    $portReservations = [System.Collections.Generic.List[System.Net.Sockets.TcpListener]]::new()
    try {
        foreach ($serviceName in @("backend", "frontend", "ollama")) {
            $listener = [System.Net.Sockets.TcpListener]::new(
                [System.Net.IPAddress]::Loopback,
                0
            )
            $listener.Start()
            $portReservations.Add($listener)
            $isolatedPorts[$serviceName] = [int]$listener.LocalEndpoint.Port
        }
    }
    finally {
        foreach ($listener in $portReservations) { $listener.Stop() }
    }
    $env:DEEPSEEK_API_KEY = $deepSeekApiKey
    $env:DEEPSEEK_MODEL = $deepSeekModel
    $deepSeekApiKey = $null
    if (-not $PreflightOnly) {
        [void][System.IO.Directory]::CreateDirectory($isolatedDataPath)
    }
    $apiRoot = "http://127.0.0.1:$($isolatedPorts.backend)/api/v1"
    $frontendRoot = "http://127.0.0.1:$($isolatedPorts.frontend)"
    $ollamaRoot = "http://127.0.0.1:$($isolatedPorts.ollama)"
    $backendContainer = "$composeProjectName-backend"
    $workerContainer = "$composeProjectName-worker"
    $ollamaContainer = "$composeProjectName-ollama"
    $imageStamp = $runStamp.ToLowerInvariant()
    $backendImageName = "novelforge-10e-backend-$imageStamp"
    $frontendImageName = "novelforge-10e-frontend-$imageStamp"
    $workerImageName = "novelforge-10e-worker-$imageStamp"
    $composeOverridePath = Join-Path ([System.IO.Path]::GetTempPath()) "novelforge-10e-$runStamp.yml"
    $override = @'
services:
  frontend:
    image: __FRONTEND_IMAGE__
    container_name: __FRONTEND_CONTAINER__
    ports: !override
      - "127.0.0.1:__FRONTEND_PORT__:80"
  backend:
    image: __BACKEND_IMAGE__
    container_name: __BACKEND_CONTAINER__
    ports: !override
      - "127.0.0.1:__BACKEND_PORT__:8000"
    environment:
      DEEPSEEK_API_KEY: ${DEEPSEEK_API_KEY:?DeepSeek API key is required}
      DEEPSEEK_MODEL: ${DEEPSEEK_MODEL:?DeepSeek model is required}
    volumes: !override
      - ./backend/tests:/app/tests:ro
      - ./data/__DATA_DIRECTORY__:/app/data
      - ./plugins:/app/plugins:ro
  ollama:
    container_name: __OLLAMA_CONTAINER__
    ports: !override
      - "127.0.0.1:__OLLAMA_PORT__:11434"
    volumes: !override
      - isolated_ollama_data:/root/.ollama
  worker:
    image: __WORKER_IMAGE__
    container_name: __WORKER_CONTAINER__
    environment:
      DEEPSEEK_API_KEY: ${DEEPSEEK_API_KEY:?DeepSeek API key is required}
      DEEPSEEK_MODEL: ${DEEPSEEK_MODEL:?DeepSeek model is required}
    volumes: !override
      - ./data/__DATA_DIRECTORY__:/app/data
      - ./plugins:/app/plugins:ro
volumes:
  isolated_ollama_data:
    name: __OLLAMA_VOLUME__
    external: __OLLAMA_VOLUME_EXTERNAL__
'@
    $replacements = @{
        "__FRONTEND_IMAGE__" = $frontendImageName
        "__FRONTEND_CONTAINER__" = "$composeProjectName-frontend"
        "__FRONTEND_PORT__" = [string]$isolatedPorts.frontend
        "__BACKEND_IMAGE__" = $backendImageName
        "__BACKEND_CONTAINER__" = $backendContainer
        "__BACKEND_PORT__" = [string]$isolatedPorts.backend
        "__DATA_DIRECTORY__" = $isolatedDataDirectory
        "__OLLAMA_CONTAINER__" = "$composeProjectName-ollama"
        "__OLLAMA_PORT__" = [string]$isolatedPorts.ollama
        "__WORKER_IMAGE__" = $workerImageName
        "__WORKER_CONTAINER__" = $workerContainer
        "__OLLAMA_VOLUME__" = $ollamaVolumeName
        "__OLLAMA_VOLUME_EXTERNAL__" = $ollamaVolumeExternal.ToString().ToLowerInvariant()
    }
    foreach ($key in $replacements.Keys) {
        $override = $override.Replace($key, [string]$replacements[$key])
    }
    [System.IO.File]::WriteAllText(
        $composeOverridePath,
        $override,
        [System.Text.UTF8Encoding]::new($false)
    )
    $composeBaseArgs = @(
        "-p", $composeProjectName,
        "-f", ".\docker-compose.yml",
        "-f", $composeOverridePath
    )
    $composeWorkerArgs = @(
        "-p", $composeProjectName,
        "-f", ".\docker-compose.yml",
        "-f", ".\docker-compose.worker.yml",
        "-f", $composeOverridePath
    )
}

function Restore-EnvironmentValue {
    param(
        [string]$Name,
        [object]$Value
    )
    if ($null -eq $Value) {
        Remove-Item "Env:$Name" -ErrorAction SilentlyContinue
    }
    else {
        Set-Item "Env:$Name" $Value
    }
}

function Wait-HttpStatus {
    param(
        [string]$Uri,
        [int]$Attempts = 120
    )
    for ($attempt = 1; $attempt -le $Attempts; $attempt++) {
        try {
            $status = (
                Invoke-WebRequest -UseBasicParsing -TimeoutSec 5 -Uri $Uri
            ).StatusCode
            if ($status -eq 200) { return $status }
        }
        catch {
            $status = 0
        }
        Start-Sleep -Seconds 1
    }
    throw "HTTP endpoint did not become healthy: $Uri"
}

function Assert-IsolatedRetrievalEmbeddingModel {
    param([switch]$VerifyManifestAndBlobs)

    $manifestPath = "/root/.ollama/models/manifests/registry.ollama.ai/library/qwen3-embedding/0.6b"
    if ($VerifyManifestAndBlobs) {
        $manifestHashOutput = docker exec $ollamaContainer sha256sum $manifestPath
        if ($LASTEXITCODE -ne 0) {
            throw "Isolated retrieval embedding manifest is missing."
        }
        $manifestHash = (([string]$manifestHashOutput).Trim() -split '\s+')[0]
        if ($manifestHash -ne $retrievalModelManifestSha256) {
            throw "Isolated retrieval embedding manifest digest is not the approved 0.6b artifact."
        }

        $manifestText = docker exec $ollamaContainer cat $manifestPath
        if ($LASTEXITCODE -ne 0) {
            throw "Isolated retrieval embedding manifest could not be read."
        }
        $manifest = ([string]::Join("`n", @($manifestText))) | ConvertFrom-Json
        $layers = @($manifest.layers)
        if (
            $manifest.schemaVersion -ne 2 -or
            $manifest.config.digest -ne "sha256:$retrievalModelConfigDigest" -or
            $manifest.config.size -ne $retrievalModelConfigSize -or
            $layers.Count -ne 1 -or
            $layers[0].mediaType -ne "application/vnd.ollama.image.model" -or
            $layers[0].digest -ne "sha256:$retrievalModelLayerDigest" -or
            $layers[0].size -ne $retrievalModelLayerSize
        ) {
            throw "Isolated retrieval embedding manifest does not match the approved 0.6b model."
        }

        $blobChecks = @(
            [pscustomobject]@{
                Path = "/root/.ollama/models/blobs/sha256-$retrievalModelConfigDigest"
                Digest = $retrievalModelConfigDigest
                Size = $retrievalModelConfigSize
            },
            [pscustomobject]@{
                Path = "/root/.ollama/models/blobs/sha256-$retrievalModelLayerDigest"
                Digest = $retrievalModelLayerDigest
                Size = $retrievalModelLayerSize
            }
        )
        foreach ($blob in $blobChecks) {
            $hashOutput = docker exec $ollamaContainer sha256sum $blob.Path
            if ($LASTEXITCODE -ne 0) {
                throw "Isolated retrieval embedding blob is missing: $($blob.Path)"
            }
            $actualHash = (([string]$hashOutput).Trim() -split '\s+')[0]
            if ($actualHash -ne $blob.Digest) {
                throw "Isolated retrieval embedding blob digest mismatch: $($blob.Path)"
            }
            $sizeOutput = docker exec $ollamaContainer stat -c %s $blob.Path
            if ($LASTEXITCODE -ne 0 -or [long]([string]$sizeOutput).Trim() -ne $blob.Size) {
                throw "Isolated retrieval embedding blob size mismatch: $($blob.Path)"
            }
        }
        Write-Output "ISOLATED_RETRIEVAL_MANIFEST_SHA256=$manifestHash"
    }

    $modelList = docker exec $ollamaContainer ollama list
    if ($LASTEXITCODE -ne 0) {
        throw "Isolated Ollama model list could not be read."
    }
    $modelListText = [string]::Join("`n", @($modelList))
    if ($modelListText -notmatch '(?m)^\s*qwen3-embedding:0\.6b\s+') {
        throw "The isolated Ollama instance does not have qwen3-embedding:0.6b registered."
    }
    Write-Output "ISOLATED_RETRIEVAL_MODEL=qwen3-embedding:0.6b"
}

function Invoke-IsolatedBackendRegression {
    param(
        [string]$Pattern = "",
        [string]$Label = "Backend regression"
    )

    # Match Hosted CI discovery, including pytest functions and unittest cases.
    # This project has no application services or production volumes to clean up.
    $target = if ($Pattern) { "tests/$Pattern" } else { "tests" }
    $command = @("python", "-B", "-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider", $target)
    $composeRunArgs = @($regressionComposeArgs) + @(
        "run", "--rm", "--no-deps", "backend"
    ) + $command
    docker-compose @composeRunArgs
    $testExitCode = $LASTEXITCODE

    docker-compose @regressionComposeArgs down --remove-orphans --volumes
    $cleanupExitCode = $LASTEXITCODE
    if ($cleanupExitCode -ne 0) {
        throw "Isolated regression resources could not be cleaned up after $Label."
    }
    if ($testExitCode -ne 0) {
        throw "$Label failed with exit code $testExitCode."
    }
}

function Invoke-Api {
    param(
        [ValidateSet("GET", "POST", "PUT", "PATCH")]
        [string]$Method,
        [string]$Path,
        [object]$Body = $null,
        [hashtable]$Headers = @{},
        [int]$TimeoutSec = 240
    )
    $requestHeaders = @{}
    if ($AccessToken) {
        $requestHeaders["Authorization"] = "Bearer $AccessToken"
    }
    foreach ($item in $Headers.GetEnumerator()) {
        $requestHeaders[$item.Key] = $item.Value
    }
    $client = [System.Net.Http.HttpClient]::new()
    $request = $null
    $response = $null
    try {
        $client.Timeout = [TimeSpan]::FromSeconds($TimeoutSec)
        $httpMethod = [System.Net.Http.HttpMethod]::new($Method)
        $request = [System.Net.Http.HttpRequestMessage]::new(
            $httpMethod,
            "$apiRoot$Path"
        )
        foreach ($item in $requestHeaders.GetEnumerator()) {
            [void]$request.Headers.TryAddWithoutValidation(
                [string]$item.Key,
                [string]$item.Value
            )
        }
        if ($null -ne $Body) {
            $json = $Body | ConvertTo-Json -Depth 100 -Compress
            $request.Content = [System.Net.Http.StringContent]::new(
                $json,
                [System.Text.Encoding]::UTF8,
                "application/json"
            )
        }
        $response = $client.SendAsync($request).GetAwaiter().GetResult()
        $bytes = $response.Content.ReadAsByteArrayAsync().GetAwaiter().GetResult()
        $text = [System.Text.Encoding]::UTF8.GetString($bytes)
        if (-not $response.IsSuccessStatusCode) {
            throw (
                "API $Method $Path failed ($([int]$response.StatusCode)): " +
                $text
            )
        }
        if (-not $text) { return $null }
        return $text | ConvertFrom-Json
    }
    finally {
        if ($null -ne $response) { $response.Dispose() }
        if ($null -ne $request) { $request.Dispose() }
        $client.Dispose()
    }
}

function Invoke-PlannerCandidate {
    param(
        [string]$NovelId,
        [string]$Target,
        [string]$Instruction,
        [hashtable]$Coordinates = @{},
        [int]$MinimumTargetCharacters = 0,
        [int]$MaximumTargetCharacters = 0,
        [int]$AimTargetCharacters = 0
    )
    $generate = @{
        target = $Target
        instruction = $Instruction
        provider = "deepseek"
        use_memory = $true
        reasoning_effort = "medium"
        temperature = 0.1
        max_tokens = 2400
    }
    foreach ($item in $Coordinates.GetEnumerator()) {
        $generate[$item.Key] = $item.Value
    }
    $generated = $null
    $generationAttempt = 0
    for ($attempt = 1; $attempt -le $PlannerAttempts; $attempt++) {
        $generationAttempt = $attempt
        try {
            $candidateResponse = Invoke-Api `
                -Method POST `
                -Path "/novels/$NovelId/planner/generate" `
                -Body $generate `
                -TimeoutSec 600
        }
        catch {
            if ($attempt -eq $PlannerAttempts) { throw }
            Write-Warning (
                "Planner generation attempt $attempt failed for $Target; " +
                "retrying a candidate-only request"
            )
            continue
        }
        if ($candidateResponse.data.persisted -ne $false) {
            throw "Planner generation persisted the $Target candidate"
        }
        if ($Isolated -and $isolatedDataPath) {
            $candidateDirectory = Join-Path $isolatedDataPath "planner_candidates"
            [void][System.IO.Directory]::CreateDirectory($candidateDirectory)
            $candidateJson = $candidateResponse.data.candidate |
                ConvertTo-Json -Depth 100 -Compress
            $candidateBytes = [System.Text.UTF8Encoding]::new($false).GetBytes($candidateJson)
            $candidateHash = Get-Sha256Hex -Bytes $candidateBytes
            $candidateEvidence = [ordered]@{
                format = "novelforge-isolated-planner-candidate"
                format_version = 1
                target = $Target
                attempt = $attempt
                provider = "deepseek"
                persisted = $false
                coordinates = $Coordinates
                source_revisions = $candidateResponse.data.source_revisions
                candidate_sha256 = $candidateHash
                candidate = $candidateResponse.data.candidate
            }
            $candidatePath = Join-Path $candidateDirectory "$Target-attempt-$('{0:D2}' -f $attempt).json"
            if (Test-Path -LiteralPath $candidatePath) {
                throw "Planner candidate evidence already exists: $candidatePath"
            }
            $candidateEvidenceJson = $candidateEvidence | ConvertTo-Json -Depth 100
            [System.IO.File]::WriteAllText(
                $candidatePath,
                $candidateEvidenceJson + [Environment]::NewLine,
                [System.Text.UTF8Encoding]::new($false)
            )
        }
        if ($Target -eq "chapter_plan" -and $MinimumTargetCharacters -gt 0) {
            $candidateTarget = 0
            $candidateTargetValid = [int]::TryParse(
                [string]$candidateResponse.data.candidate.target_word_count,
                [ref]$candidateTarget
            )
            if (
                -not $candidateTargetValid -or
                $candidateTarget -lt $MinimumTargetCharacters -or
                $candidateTarget -gt $MaximumTargetCharacters
            ) {
                if ($attempt -eq $PlannerAttempts) {
                    throw (
                        "Planner Chapter Plan target $candidateTarget is outside " +
                        "the required range $MinimumTargetCharacters-$MaximumTargetCharacters " +
                        "after $PlannerAttempts candidate-only attempts"
                    )
                }
                Write-Warning (
                    "Chapter Plan candidate target $candidateTarget is outside " +
                    "$MinimumTargetCharacters-$MaximumTargetCharacters; " +
                    "requesting a new candidate before explicit acceptance"
                )
                $generate.instruction = (
                    $Instruction + "`n`n" +
                    "CHAPTER_LENGTH_POLICY_RETRY: Set target_word_count to " +
                    "$AimTargetCharacters non-whitespace characters. It must be " +
                    "within $MinimumTargetCharacters-$MaximumTargetCharacters. " +
                    "The previous candidate's target $candidateTarget is invalid. " +
                    "Add distinct causal scene actions that substantively support " +
                    "this target. Do not pad with repeated waiting, recaps, or a " +
                    "scene after the required closing action."
                )
                continue
            }
        }
        if ($Target -eq "chapter_plan") {
            $candidateBeats = @($candidateResponse.data.candidate.scene_beats)
            $candidateBeatPurposes = @(
                $candidateBeats |
                    ForEach-Object { ([string]$_.purpose).Trim() } |
                    Where-Object { $_ }
            )
            $candidateHasDistinctBeats = (
                $candidateBeats.Count -ge 10 -and
                @($candidateBeatPurposes | Select-Object -Unique).Count -ge 10
            )
            if (-not $candidateHasDistinctBeats) {
                if ($attempt -eq $PlannerAttempts) {
                    throw (
                        "Planner Chapter Plan candidate has " +
                        "$($candidateBeats.Count) beats and " +
                        "$(@($candidateBeatPurposes | Select-Object -Unique).Count) " +
                        "distinct purposes; at least ten of each are required " +
                        "before acceptance"
                    )
                }
                Write-Warning (
                    "Chapter Plan candidate has $($candidateBeats.Count) beats and " +
                    "$(@($candidateBeatPurposes | Select-Object -Unique).Count) " +
                    "distinct purposes; requesting another candidate before acceptance"
                )
                $generate.instruction = (
                    $Instruction + "`n`n" +
                    "CHAPTER_PLAN_STRUCTURE_RETRY: Return at least ten scene_beats " +
                    "with at least ten distinct, non-empty purposes. The initial " +
                    "numbered sequence contains eleven separate causal actions. " +
                    "Represent those actions in order without combining or splitting " +
                    "them. Every beat must advance a different causal step with a " +
                    "concrete action and " +
                    "observable consequence. The previous candidate had only " +
                    "$($candidateBeats.Count) beats and " +
                    "$(@($candidateBeatPurposes | Select-Object -Unique).Count) " +
                    "distinct purposes. Do not split one repeated check or waiting " +
                    "action into multiple beats."
                )
                continue
            }
            $candidatePlan = $candidateResponse.data.candidate
            $candidateBeatSix = $candidateBeats |
                Where-Object { [int]$_.order -eq 6 } |
                Select-Object -First 1
            $candidateBeatSixText = @(
                [string]$candidateBeatSix.title,
                [string]$candidateBeatSix.purpose,
                [string]$candidateBeatSix.summary
            ) -join " "
            $candidateClosingState = [string]$candidatePlan.closing_state
            $hasObservableElapsedTime = (
                $candidateBeatSixText -match 'T0\+4' -and
                $candidateBeatSixText -match '(计时|时长|历时|用时|elapsed|duration)'
            )
            $showsPendingToReceivedTransition = (
                $candidateBeatSixText -match '待回|pending' -and
                $candidateBeatSixText -match '(已回|已收到|已接收|返回|回声抵达|received|returned)' -and
                $candidateBeatSixText -match '(变为|转为|切换|更新|不再|结束|解除|changes? to|switch(?:es|ed)? to)'
            )
            $closingStateShowsEchoReceived = (
                $candidateClosingState -match '(回声.{0,8}(已)?(收|返|到|抵)|收到.{0,8}回声|链路.{0,8}(已回|已收|已接收)|received|returned)'
            )
            $closingStateContradictsEcho = (
                $candidateClosingState -match '(仍|保持|维持|继续).{0,6}待回|待回.{0,6}(仍|保持|维持|继续)|still.{0,8}pending|pending.{0,8}still'
            )
            if (
                -not $hasObservableElapsedTime -or
                -not $showsPendingToReceivedTransition -or
                -not $closingStateShowsEchoReceived -or
                $closingStateContradictsEcho
            ) {
                if ($attempt -eq $PlannerAttempts) {
                    throw (
                        "Planner Chapter Plan candidate must measure the T0-to-T0+4 " +
                        "interval on the existing radio display, transition the link " +
                        "from pending to received when the echo arrives, and describe " +
                        "the received state in closing_state"
                    )
                }
                Write-Warning (
                    "Chapter Plan candidate lacks a verifiable T0+4 radio-duration " +
                    "anchor or leaves the post-echo link state ambiguous; requesting " +
                    "a corrected candidate before acceptance"
                )
                $generate.instruction = (
                    $Instruction + "`n`n" +
                    "CHAPTER_PLAN_ECHO_TIMING_RETRY: In scene beat 6, explicitly " +
                    "show the existing TIDE-17 radio's relative elapsed-duration " +
                    "readout reaching T0+4 as the verbatim echo arrives. State that " +
                    "the link status must be described in Chinese as changing " +
                    "from 待回 to 已回 at that same event. The " +
                    "chapter closing_state must describe the post-echo received " +
                    "state and the unresolved date discrepancy. Do not leave the " +
                    "post-echo link pending. Do not add a wall clock, separate " +
                    "timer, absolute time, or another confirmation source."
                )
                continue
            }
            $candidateBeatTwo = $candidateBeats |
                Where-Object { [int]$_.order -eq 2 } |
                Select-Object -First 1
            $candidateBeatEleven = $candidateBeats |
                Where-Object { [int]$_.order -eq 11 } |
                Select-Object -First 1
            $candidateBeatTwoText = @(
                [string]$candidateBeatTwo.title,
                [string]$candidateBeatTwo.purpose,
                [string]$candidateBeatTwo.summary
            ) -join " "
            $candidateBeatElevenText = @(
                [string]$candidateBeatEleven.title,
                [string]$candidateBeatEleven.purpose,
                [string]$candidateBeatEleven.summary
            ) -join " "
            $warningDateRecordedBeforeEnding = (
                $candidateBeatTwoText -match '11月8日' -and
                $candidateBeatTwoText -match '(笔记本|口袋本|本子)' -and
                $candidateBeatTwoText -match '(写|记|录)'
            )
            $endingReferencesExistingDate = (
                $candidateBeatElevenText -match '(笔记本|口袋本|本子).{0,12}(已有|已写|已记|此前|先前|之前|已经|existing|already).{0,10}11月8日' -or
                $candidateBeatElevenText -match '11月8日.{0,10}(已有|已写|已记|此前|先前|之前|已经|existing|already)'
            )
            $endingAddsOnlyLaterDate = (
                $candidateBeatElevenText -match '11月8日' -and
                $candidateBeatElevenText -match '11月10日' -and
                $candidateBeatElevenText -match '(右侧|右边|旁边)' -and
                $candidateBeatElevenText -match '(写|记|添)' -and
                $endingReferencesExistingDate -and
                (
                    $candidateBeatElevenText -match '(只|仅).{0,18}(右侧|右边).{0,14}(写|记|添).{0,12}11月10日' -or
                    $candidateBeatElevenText -match '没有再写11月8日'
                )
            )
            if (-not $warningDateRecordedBeforeEnding -or -not $endingAddsOnlyLaterDate) {
                if ($attempt -eq $PlannerAttempts) {
                    throw (
                        "Planner Chapter Plan must record 11月8日 in the notebook " +
                        "before the final beat and add only 11月10日 to its right " +
                        "at the ending"
                    )
                }
                Write-Warning (
                    "Chapter Plan candidate does not bind the final notebook action " +
                    "to its earlier 11月8日 entry; requesting a corrected candidate " +
                    "before acceptance"
                )
                $generate.instruction = (
                    $Instruction + "`n`n" +
                    "CHAPTER_PLAN_NOTEBOOK_CONTINUITY_RETRY: Beat 2 must write " +
                    "11月8日 and the fixed-marker direction in the pocket notebook " +
                    "once, leaving the page open. Beat 11 must state that 11月8日 " +
                    "is already written and add only 11月10日 immediately to its " +
                    "right. Do not copy or rewrite 11月8日 in beat 11. Preserve the " +
                    "exact terminal sentence and the unresolved date discrepancy."
                )
                continue
            }
        }
        $generated = $candidateResponse
        break
    }
    if ($null -eq $generated) {
        throw "Planner generation returned no $Target candidate"
    }
    if ($generated.data.persisted -ne $false) {
        throw "Planner generation persisted the $Target candidate"
    }
    $accept = @{
        target = $Target
        candidate = $generated.data.candidate
        source_revisions = $generated.data.source_revisions
    }
    foreach ($item in $Coordinates.GetEnumerator()) {
        $accept[$item.Key] = $item.Value
    }
    $accepted = Invoke-Api `
        -Method POST `
        -Path "/novels/$NovelId/planner/accept" `
        -Body $accept
    if ($accepted.data.persisted -ne $true) {
        throw "Planner acceptance did not persist $Target"
    }
    return @{
        Generated = $generated.data
        Accepted = $accepted.data
        GenerationAttempts = $generationAttempt
    }
}

function Wait-WorkflowTerminal {
    param(
        [string]$RunId,
        [int]$Attempts = 420
    )
    $terminal = @(
        "succeeded",
        "resumable",
        "failed",
        "dead_letter",
        "cancelled"
    )
    for ($attempt = 1; $attempt -le $Attempts; $attempt++) {
        $run = Invoke-Api -Method GET -Path "/workflows/runs/$RunId"
        if ($terminal -contains [string]$run.data.execution_status) {
            return $run.data
        }
        Start-Sleep -Seconds 3
    }
    throw "Workflow did not reach a terminal state: $RunId"
}

function Format-WorkflowRetryBrief {
    param(
        [object]$WorkflowResult,
        [int]$AttemptNumber
    )

    if ($null -eq $WorkflowResult) { return "" }
    $lines = [System.Collections.Generic.List[string]]::new()
    [void]$lines.Add(
        "REVIEW_GUIDED_RETRY: Independent review of the previous complete draft " +
        "rejected it. Preserve canon, causal beats, and the exact ending, then " +
        "make structural corrections before writing. Do not repeat any reviewed " +
        "physical gesture, state explanation, or evidence check unless it changes " +
        "the state or adds new information. Do not satisfy the word target by " +
        "repeating the same action or conclusion."
    )
    $scores = $WorkflowResult.quality_scores
    if ($null -ne $scores) {
        $scoreText = @(
            "overall=$($scores.overall)",
            "prose=$($scores.prose_quality)",
            "pacing=$($scores.pacing)"
        ) -join ", "
        [void]$lines.Add("Previous review scores were $scoreText.")
    }
    $previousFinalCharacters = 0
    $characterValue = $WorkflowResult.metadata.content_non_whitespace_chars
    if ([int]::TryParse([string]$characterValue, [ref]$previousFinalCharacters)) {
        if ($previousFinalCharacters -lt $chapterTargetMinimum) {
            [void]$lines.Add(
                "The previous final revision contained $previousFinalCharacters non-whitespace characters, " +
                "below the hard minimum of $chapterTargetMinimum. This attempt must retain at least " +
                "$chapterTargetMinimum non-whitespace characters after every review correction. " +
                "Build toward $chapterTargetAim with distinct grounded actions, consequences, and dialogue, " +
                "then end at the exact planned closing sentence. Do not repeat material to recover length."
            )
        }
    }
    $gateReasons = @(
        $WorkflowResult.quality_gate_reasons |
            Where-Object { -not [string]::IsNullOrWhiteSpace([string]$_) }
    )
    if ($gateReasons.Count -gt 0) {
        $gateSummary = ($gateReasons | Select-Object -First 6) -join " | "
        if ($gateSummary.Length -gt 600) {
            $gateSummary = $gateSummary.Substring(0, 600)
        }
        [void]$lines.Add("Previous machine quality-gate reasons: $gateSummary")
    }
    $report = $WorkflowResult.review_report
    $issues = @()
    if ($null -ne $report -and $null -ne $report.issues) {
        $issues = @($report.issues | Select-Object -First 3)
    }
    foreach ($issue in $issues) {
        $category = ([string]$issue.category).Trim()
        $severity = ([string]$issue.severity).Trim()
        $description = ([string]$issue.issue -replace '\s+', ' ').Trim()
        $recommendation = ([string]$issue.recommendation -replace '\s+', ' ').Trim()
        if ($description.Length -gt 500) {
            $description = $description.Substring(0, 500)
        }
        if ($recommendation.Length -gt 500) {
            $recommendation = $recommendation.Substring(0, 500)
        }
        if ($category -or $description -or $recommendation) {
            [void]$lines.Add(
                "Finding [$severity/$category]: $description Correction: " +
                "$recommendation"
            )
        }
    }
    [void]$lines.Add(
        "This is a new draft attempt ($AttemptNumber). Address each listed finding " +
        "in the prose itself. Do not quote review findings or these instructions " +
        "in the chapter."
    )
    return ($lines -join "`n")
}

function Add-UsageTotal {
    param(
        [int]$Current,
        [object]$Usage
    )
    if ($null -eq $Usage -or $null -eq $Usage.total_tokens) {
        return $Current
    }
    return $Current + [int]$Usage.total_tokens
}

try {
    if ($ReuseOllamaVolumeName -and -not $Isolated) {
        throw "ReuseOllamaVolumeName is supported only with isolated runs."
    }
    if (-not $Isolated -and -not $AllowProductionMutation) {
        throw "Production mode requires explicit -AllowProductionMutation authorization. Prefer -Isolated."
    }
    $env:NOVELFORGE_BACKEND_BASE_IMAGE = $backendImageName
    $env:NOVELFORGE_BACKEND_TEST_IMAGE = $regressionImageName
if ($WorkflowAttempts -lt 1 -or $WorkflowAttempts -gt 8) {
    throw "WorkflowAttempts must be between 1 and 8"
    }
    if ($PlannerAttempts -lt 1 -or $PlannerAttempts -gt 4) {
        throw "PlannerAttempts must be between 1 and 4"
    }

    Write-Output "[1/15] Validate final release contracts"
    $versions = python -c `
        "from app.release_engineering.service import ReleaseEngineeringService; import json; print(json.dumps(ReleaseEngineeringService('.').versions(), sort_keys=True))" |
        ConvertFrom-Json
    if ($LASTEXITCODE -ne 0) { throw "Version contract failed" }
    foreach ($value in $versions.psobject.Properties.Value) {
        if ($value -ne $expectedVersion) {
            throw "Release identity is not $expectedVersion"
        }
    }
    $dependency = python -c `
        "from app.release_engineering.service import ReleaseEngineeringService; import json; print(json.dumps(ReleaseEngineeringService('.').dependency_contract(), sort_keys=True))" |
        ConvertFrom-Json
    if ($LASTEXITCODE -ne 0) { throw "Dependency contract failed" }
    $readiness = python -c `
        "from app.release_engineering.service import ReleaseEngineeringService; import json; print(json.dumps(ReleaseEngineeringService('.').readiness_contract('$ExpectedVersion'), sort_keys=True))" |
        ConvertFrom-Json
    if ($LASTEXITCODE -ne 0) { throw "Readiness contract failed" }
    if (@($readiness.required_acceptance).Count -ne 9) {
        throw "Unexpected readiness acceptance count"
    }
    $upgrade = python -m app.release_engineering.cli assess `
        --repo-root . `
        --operation upgrade `
        --other-version $baselineVersion `
        --schema-version 1 | ConvertFrom-Json
    $rollback = python -m app.release_engineering.cli assess `
        --repo-root . `
        --operation rollback `
        --other-version $baselineVersion `
        --schema-version 1 | ConvertFrom-Json
    $newerSchema = python -m app.release_engineering.cli assess `
        --repo-root . `
        --operation rollback `
        --other-version $baselineVersion `
        --schema-version 2 | ConvertFrom-Json
    if ($upgrade.decision -ne "migrate" -or $rollback.decision -ne "direct") {
        throw "Baseline migration or rollback compatibility path is invalid"
    }
    if ($newerSchema.decision -ne "restore_backup") {
        throw "Newer schema rollback did not require restore_backup"
    }
    git diff --check
    if ($LASTEXITCODE -ne 0) { throw "git diff --check failed" }
    $startingCommit = (git rev-parse HEAD).Trim()
    if ($LASTEXITCODE -ne 0) { throw "Could not capture initial source commit" }
    $initialChanges = @(git status --porcelain --untracked-files=all)
    if ($LASTEXITCODE -ne 0) { throw "Could not capture initial worktree status" }

    Write-Output "[2/15] Validate Compose configurations"
    docker-compose @composeBaseArgs config --quiet
    if ($LASTEXITCODE -ne 0) { throw "Base Compose validation failed" }
    docker-compose @composeWorkerArgs config --quiet
    if ($LASTEXITCODE -ne 0) { throw "Worker Compose validation failed" }
    docker-compose @regressionComposeArgs config --quiet
    if ($LASTEXITCODE -ne 0) { throw "Isolated regression Compose validation failed" }
    if ($PreflightOnly) {
        if ($Isolated) {
            $productionDatabaseSha256After = (Get-FileHash -Algorithm SHA256 -LiteralPath $productionDatabasePath).Hash.ToLowerInvariant()
            if ($productionDatabaseSha256After -ne $productionDatabaseSha256Before) {
                throw "Isolation preflight modified the production database."
            }
            Write-Output "ISOLATED_PREFLIGHT=PASS"
            Write-Output "PRODUCTION_DATA_MODIFIED=false"
            Write-Output "ISOLATED_COMPOSE_PROJECT=$composeProjectName"
            Write-Output "ISOLATED_DATA_CREATED=false"
        }
        else {
            Write-Output "PRODUCTION_PREFLIGHT=PASS"
            Write-Output "PRODUCTION_DATA_MODIFIED=not_checked"
        }
        return
    }

    Write-Output "[3/15] Run Frontend tests"
    npm test --prefix frontend
    if ($LASTEXITCODE -ne 0) { throw "Frontend tests failed" }

    Write-Output "[4/15] Build final production images"
    # The working tree is deliberately allowed to carry unreleased source edits.
    # Docker keys COPY and dependent layers by their inputs, so source changes
    # invalidate stale layers while unchanged locked dependencies remain cached.
    docker-compose @composeBaseArgs build backend frontend
    if ($LASTEXITCODE -ne 0) { throw "Backend/Frontend build failed" }
    docker-compose @composeWorkerArgs build worker
    if ($LASTEXITCODE -ne 0) { throw "Worker build failed" }
    docker-compose @regressionComposeArgs build backend
    if ($LASTEXITCODE -ne 0) { throw "Isolated Backend regression image build failed" }

    Write-Output "[5/15] Verify image runtime locks"
    docker run --rm --entrypoint python $backendImageName `
        -m app.release_engineering.runtime_lock `
        --lock /app/requirements.lock
    if ($LASTEXITCODE -ne 0) { throw "Backend runtime lock mismatch" }
    docker run --rm --entrypoint python $workerImageName `
        -m app.release_engineering.runtime_lock `
        --lock /app/requirements.lock
    if ($LASTEXITCODE -ne 0) { throw "Worker runtime lock mismatch" }

    Write-Output "[6/15] Start isolated Ollama and initialize the isolated Backend database"
    if ($Isolated) {
        docker-compose @composeBaseArgs up -d --no-deps --force-recreate ollama
        if ($LASTEXITCODE -ne 0) { throw "Isolated Ollama start failed" }
        if ($ReuseOllamaVolumeName) {
            Write-Output "[6a] Verify the approved embedding model in the reused isolated volume"
        }
        else {
            Write-Output "[6a] Pull retrieval embedding model into isolated Ollama volume"
            docker exec $ollamaContainer ollama pull qwen3-embedding:0.6b
            if ($LASTEXITCODE -ne 0) { throw "Isolated retrieval embedding model download failed" }
        }
        Assert-IsolatedRetrievalEmbeddingModel -VerifyManifestAndBlobs
        docker-compose @composeBaseArgs up -d --no-deps --force-recreate backend
        if ($LASTEXITCODE -ne 0) { throw "Isolated Backend initialization failed" }
        [void](Wait-HttpStatus "$apiRoot/health")

        Write-Output "[6b] Stop the isolated Backend for offline migration"
        docker-compose @composeBaseArgs stop backend
        if ($LASTEXITCODE -ne 0) { throw "Isolated Backend could not stop for migration" }
        $migrationBackupId = ("10e-" + $runStamp).ToLowerInvariant()
        docker-compose @composeBaseArgs run --rm --no-deps backend `
            python -m app.backup.cli create `
            --data-root /app/data `
            --output-root /app/data/migration_backups `
            --backup-id $migrationBackupId `
            --confirm-offline
        if ($LASTEXITCODE -ne 0) { throw "Isolated pre-migration backup failed" }
        docker-compose @composeBaseArgs run --rm --no-deps backend `
            python -m app.schema_migrations.cli upgrade `
            --data-root /app/data `
            --backup-dir "/app/data/migration_backups/$migrationBackupId" `
            --confirm-offline
        if ($LASTEXITCODE -ne 0) { throw "Isolated schema migration failed" }
        $migrationVerification = docker-compose @composeBaseArgs run --rm --no-deps backend `
            python -m app.schema_migrations.cli verify --data-root /app/data |
            ConvertFrom-Json
        if (
            $LASTEXITCODE -ne 0 -or
            $migrationVerification.ready -ne $true -or
            $migrationVerification.result -ne "ok"
        ) {
            throw "Isolated schema migration verification failed"
        }
        $script:IsolatedMigrationBackupId = $migrationBackupId
        Write-Output "ISOLATED_MIGRATION_BACKUP_ID=$migrationBackupId"
        Write-Output "ISOLATED_SCHEMA_VERSION=$($migrationVerification.target_version)"
        docker-compose @composeBaseArgs up -d --no-deps --force-recreate backend frontend
        if ($LASTEXITCODE -ne 0) { throw "Isolated Backend/Frontend start failed" }
    }
    else {
        docker-compose @composeBaseArgs up -d --no-deps --force-recreate ollama backend frontend
        if ($LASTEXITCODE -ne 0) { throw "Base service recreate failed" }
    }
    docker-compose @composeWorkerArgs up -d --no-deps --force-recreate worker
    if ($LASTEXITCODE -ne 0) { throw "Worker recreate failed" }
    if ($Isolated) {
        Write-Output "[6c] Confirm the isolated retrieval embedding model remains available"
        Assert-IsolatedRetrievalEmbeddingModel
    }

    Write-Output "[7/15] Verify live version, schema, DeepSeek configuration and Worker"
    $backendStatus = Wait-HttpStatus "$apiRoot/health"
    $frontendStatus = Wait-HttpStatus "$frontendRoot/healthz"
    $ollamaStatus = Wait-HttpStatus "$ollamaRoot/"
    $openapi = Invoke-RestMethod "$($apiRoot -replace '/api/v1$', '')/openapi.json"
    if ($openapi.info.version -ne $expectedVersion) {
        throw "Live Backend is not $expectedVersion"
    }
    $schema = docker exec $backendContainer `
        python -m app.schema_migrations.cli verify `
        --data-root /app/data | ConvertFrom-Json
    if ($LASTEXITCODE -ne 0 -or $schema.ready -ne $true) {
        throw "Live schema verification failed"
    }
    $providers = Invoke-Api `
        -Method GET `
        -Path "/providers?probe=false"
    $deepseek = @($providers.data.catalog) |
        Where-Object { $_.name -eq "deepseek" } |
        Select-Object -First 1
    if ($null -eq $deepseek -or $deepseek.configured -ne $true) {
        throw "DeepSeek Provider is not configured"
    }
    $textModel = docker exec $backendContainer python -c "from app.config.settings import settings; print(settings.deepseek_model)"
    if ($LASTEXITCODE -ne 0 -or $textModel.Trim() -ne $env:DEEPSEEK_MODEL) {
        throw "Isolated Backend is not configured with the selected DeepSeek text model"
    }
    $textPolicy = docker exec $backendContainer python -c "import os; print(os.getenv('DEEPSEEK_ONLY','false').lower() == 'true' and os.getenv('QWEN_CHAT_ENABLED','false').lower() == 'false')"
    if ($LASTEXITCODE -ne 0 -or $textPolicy.Trim() -ne "True") {
        throw "Isolated Backend text policy does not exclude Qwen chat"
    }
    if ($AccessToken) {
        $identity = Invoke-Api -Method GET -Path "/auth/me"
        $userId = [string]$identity.data.user_id
        if (-not $userId) { throw "Authenticated user identity is missing" }
    }
    $workerRunning = docker inspect -f "{{.State.Running}}" $workerContainer
    if ($LASTEXITCODE -ne 0 -or $workerRunning.Trim() -ne "true") {
        throw "Worker is not running"
    }
    $workerTextModel = docker exec $workerContainer python -c "from app.config.settings import settings; print(settings.deepseek_model if settings.deepseek_api_key.strip() else '')"
    if ($LASTEXITCODE -ne 0 -or $workerTextModel.Trim() -ne $env:DEEPSEEK_MODEL) {
        throw "Isolated Worker is not configured with the selected DeepSeek provider and model"
    }
    $workerTextPolicy = docker exec $workerContainer python -c "import os; print(os.getenv('DEEPSEEK_ONLY','false').lower() == 'true' and os.getenv('QWEN_CHAT_ENABLED','false').lower() == 'false')"
    if ($LASTEXITCODE -ne 0 -or $workerTextPolicy.Trim() -ne "True") {
        throw "Isolated Worker text policy does not exclude Qwen chat"
    }

    Write-Output "[8/15] Run focused Backend release regressions"
    Invoke-IsolatedBackendRegression `
        -Pattern "test_release_engineering.py" -Label "Release Engineering tests"
    Invoke-IsolatedBackendRegression `
        -Pattern "test_dependency_lock.py" -Label "Dependency lock tests"
    Invoke-IsolatedBackendRegression `
        -Pattern "test_schema_migrations.py" -Label "Schema Migration tests"
    Invoke-IsolatedBackendRegression `
        -Pattern "test_plugin_catalog.py" -Label "Plugin Catalog tests"
    Invoke-IsolatedBackendRegression `
        -Pattern "test_plugin_runtime.py" -Label "Plugin Runtime tests"

    Write-Output "[9/15] Run full Backend regression"
    Invoke-IsolatedBackendRegression -Label "Backend full regression"

    Write-Output "[10/15] Create release journey Project and aligned Story Bible"
    $projectResponse = Invoke-Api -Method POST -Path "/novels" -Body @{
        user_id = $userId
        title = "Tidal Beacon: v1 Release Acceptance"
        genre = "near-future mystery"
        premise = "Beacon keeper $canonicalCharacterName must keep Mirror Harbor's only safe channel open while investigating a contradictory TIDE-17 warning dated 11月8日 and a sealed physical maintenance record dated 11月10日. The missing mentor may have left a warning, but an exact radio echo delayed by the sea fog contains no independent confirmation. This opening chapter establishes the evidence and leaves its cause unresolved."
        language = "zh-CN"
        target_word_count = 120000
        status = "planning"
        style_guide = @{
            tense = "past"
            viewpoint = "third-person limited"
            tone = "restrained, concrete, suspenseful"
        }
        constraints = @(
            "The canonical character name must remain $canonicalCharacterName exactly",
            "The beacon identifier must remain TIDE-17"
        )
        metadata = @{ acceptance = "v$ExpectedVersion" }
    }
    $project = $projectResponse.data
    $novelId = [string]$project.novel_id
    if (-not $novelId -or [int]$project.revision -ne 1) {
        throw "Project creation failed"
    }
    $locationResponse = Invoke-Api `
        -Method POST `
        -Path "/novels/$novelId/entities" `
        -Body @{
            entity_id = "loc_001"
            entity_type = "location"
            canonical_name = "TIDE-17 Beacon"
            aliases = @("TIDE-17")
            description = "An automated beacon tower offshore from Mirror Harbor."
            metadata = @{ acceptance = "v$ExpectedVersion" }
        }
    $locationEntityId = [string]$locationResponse.data.entity_id
    if (
        $locationEntityId -ne "loc_001" -or
        [string]$locationResponse.data.entity_type -ne "location"
    ) {
        throw "Canonical location entity creation failed"
    }
    $currentBibleResponse = Invoke-Api `
        -Method GET `
        -Path "/novels/$novelId/story-bible"
    $expectedBibleRevision = [int]$currentBibleResponse.data.revision
    $bibleResponse = Invoke-Api `
        -Method PUT `
        -Path "/novels/$novelId/story-bible" `
        -Body @{
            expected_revision = $expectedBibleRevision
            world = @{
                name = "Mirror Harbor"
                summary = "A near-future port periodically enclosed by sea fog; offshore beacons maintain its only safe channel. TIDE-17 displays a warning dated 11月8日, which conflicts with the later date on its sealed physical maintenance record, 11月10日."
            }
            characters = @(
                @{
                    name = $canonicalCharacterName
                    role = "protagonist"
                    description = "A cautious young beacon keeper who verifies evidence before acting."
                    aliases = @("Lin Zhou", "Zhou")
                }
            )
            locations = @(
                @{
                    entity_id = $locationEntityId
                    name = "TIDE-17 Beacon"
                    description = "An automated beacon tower offshore from Mirror Harbor."
                }
            )
            rules = @(
                @{ name = "Fog Tide"; description = "The sea fog delays each radio echo by exactly four minutes. TIDE-17's existing radio status line includes a relative elapsed-duration counter for the current transmission. It starts at T0 and reaches T0+4 minutes when the single verbatim echo arrives. This counter is part of the radio interface, not a separate clock or absolute time source, and it provides no independent confirmation of the beacon's status. The link shows 待回 during the delay and changes to 已回 when this echo arrives. Fog cannot forge physical navigation markers." }
            )
            themes = @("trust and evidence", "responsibility")
            timeline = @(
                @{ event = "The mentor disappears"; order = 1 },
                @{ event = "TIDE-17 displays a warning dated 11月8日; its sealed physical maintenance record is dated 11月10日"; order = 2 }
            )
            metadata = @{ acceptance = "v$ExpectedVersion" }
        }
    $alignmentResponse = Invoke-Api `
        -Method POST `
        -Path "/novels/$novelId/story-bible/entities/align" `
        -Body @{
            expected_revision = [int]$bibleResponse.data.revision
            create_missing = $true
        }
    $alignment = $alignmentResponse.data
    $alignedBible = $alignment.story_bible
    $alignedCharacters = @($alignedBible.characters)
    $alignedLocations = @($alignedBible.locations)
    if (
        $alignedCharacters.Count -ne 1 -or
        $alignedLocations.Count -ne 1 -or
        [string]$alignedCharacters[0].role -ne "protagonist" -or
        [string]$alignedLocations[0].entity_id -ne $locationEntityId
    ) {
        throw "Story Bible alignment was not persisted for its protagonist and location"
    }
    $entityId = [string]$alignedCharacters[0].entity_id
    if (-not $entityId) { throw "Canonical entity ID is missing" }

    Write-Output "[11/15] Generate candidate-only planning and explicitly accept it"
    $plannerTokens = 0
    $plannerCalls = 0
    $novelPlanResult = Invoke-PlannerCandidate `
        -NovelId $novelId `
        -Target "novel_plan" `
        -Instruction "Create a concise long-form near-future mystery plan. Preserve the canonical character name $canonicalCharacterName exactly, along with Mirror Harbor, TIDE-17, the contradictory 11月8日 warning, the sealed 11月10日 maintenance record, and every established world rule. A radio echo repeats its transmission and cannot confirm beacon status. The main plot must progress toward revealing the truth and a choice about responsibility."
    $plannerTokens = Add-UsageTotal `
        -Current $plannerTokens `
        -Usage $novelPlanResult.Generated.usage
    $plannerCalls += [int]$novelPlanResult.GenerationAttempts
    $novelPlan = $novelPlanResult.Accepted.novel_plan
    if ($null -eq $novelPlan -or $novelPlan.is_stale -eq $true) {
        throw "Accepted Novel Plan is missing or stale"
    }

    $arcResult = Invoke-PlannerCandidate `
        -NovelId $novelId `
        -Target "story_arc" `
        -Instruction "Create volume 1 story arc 1: $canonicalCharacterName reaches TIDE-17, encounters its warning dated 11月8日, and sees that the sealed physical maintenance record is dated 11月10日. $canonicalCharacterName sends exactly one radio inquiry at T0. The existing relative elapsed-duration counter on TIDE-17's radio reaches T0+4 minutes as the verbatim echo arrives; describe the link status in Chinese as changing from 待回 to 已回 at that same event. The counter measures delay only and does not confirm the warning's truth. $canonicalCharacterName observes one physical navigation marker and finds verifiable evidence left by the mentor. Advance the mystery without explaining the discrepancy or resolving the warning. Preserve the canonical character name exactly, keep the conflict focused, and preserve the requested coordinates." `
        -Coordinates @{ volume_number = 1; arc_number = 1 }
    $plannerTokens = Add-UsageTotal `
        -Current $plannerTokens `
        -Usage $arcResult.Generated.usage
    $plannerCalls += [int]$arcResult.GenerationAttempts
    $arc = $arcResult.Accepted.story_arc
    if ($null -eq $arc -or [int]$arc.volume_number -ne 1 -or [int]$arc.arc_number -ne 1) {
        throw "Accepted Story Arc coordinates changed"
    }

    $chapterPlanInstruction = @(
        "Create chapter 1 with target_word_count exactly $chapterTargetAim non-whitespace characters, within the required $chapterTargetMinimum-$chapterTargetMaximum range. Prefer a compact, complete chapter over adding extra descriptive material.",
        "Return exactly eleven scene_beats in the numbered order below, with one distinct beat for each item. Do not combine items, omit an item, or split an item into repeated checks.",
        "Every beat must have a distinct non-empty purpose, a concrete physical action, and an observable result or consequence. The purposes must causally advance the chapter.",
        "1. Enter the canonical TIDE-17 location and establish the fog-bound physical conditions and immediate safety state.",
        "2. Notice the warning dated 11月8日 and the conflicting fixed navigation marker, then write the warning date and marker direction once in the open pocket notebook. Keep this existing 11月8日 entry for the final beat.",
        "3. Perform the readiness inspection once and show its direct observable result. Do not copy this result into the pocket notebook or repeat the inspection.",
        "4. Send exactly one clearly worded radio inquiry at T0. The existing elapsed-duration counter on the radio status line starts with this transmission and the link shows 待回.",
        "5. During the single continuous wait, complete one specific safety action with one observable physical consequence. Do not mention the timer or repeat the link status in this beat. Do not repeat or recheck the safety action.",
        "6. At T0+4 minutes, the radio's elapsed-duration counter shows the full interval as the verbatim echo arrives. Describe the link status in Chinese as changing from 待回 to 已回 at that same event.",
        "7. Recognize once that the measured four-minute delay is the only fact proved by the echo; it does not independently confirm the warning. Do not replay, re-read, or compare the returned message again.",
        "8. Inspect the mentor's physical maintenance record and intact seal once, then open it. Do not inspect or test the seal a second time.",
        "9. Read the 11月10日 date once and compare it with the already recorded 11月8日 notebook entry once, without speculation, reopening the notebook, or rereading the warning.",
        "10. Without issuing another inquiry, return the radio selector to its marked standby position and set the opened maintenance record beneath the dry edge of the tool case. Show the selector settling and the record staying flat, then leave the warning-record discrepancy unresolved.",
        "11. The notebook already contains 11月8日 from beat 2. Write only 11月10日 immediately to its right as the final action and final prose. Do not write 11月8日 again.",
        "Do not invent another warning, transmission, confirmation source, location, or unsupported clock reading. Do not compare clocks or introduce absolute clock readings. Use only T0 and T0+4 minutes as event markers.",
        "Never describe the link as dropped before the echo arrives. Preserve the canonical character name $canonicalCharacterName exactly, use third-person limited, and use canonical location_id $locationEntityId for every scene at the beacon.",
        "The chapter closing_state must say the single echo has been received, the link status is 已回, the date discrepancy remains unresolved, and the notebook already contains 11月8日 with 11月10日 added to its right.",
        "The final sentence must be exactly '$chapterTerminalSentence'. After it, do not close or move the notebook, inspect its heading, confirm handwriting, recheck either date, or add any thought, explanation, action, or evidence."
    ) -join "`n"
    $chapterResult = Invoke-PlannerCandidate `
        -NovelId $novelId `
        -Target "chapter_plan" `
        -Instruction $chapterPlanInstruction `
        -MinimumTargetCharacters $chapterTargetMinimum `
        -MaximumTargetCharacters $chapterTargetMaximum `
        -AimTargetCharacters $chapterTargetAim `
        -Coordinates @{
            arc_id = [string]$arc.arc_id
            chapter_number = 1
        }
    $plannerTokens = Add-UsageTotal `
        -Current $plannerTokens `
        -Usage $chapterResult.Generated.usage
    $plannerCalls += [int]$chapterResult.GenerationAttempts
    $chapterPlan = $chapterResult.Accepted.chapter_plan
    if (
        $null -eq $chapterPlan -or
        [string]$chapterPlan.arc_id -ne [string]$arc.arc_id -or
        [int]$chapterPlan.chapter_number -ne 1 -or
        $chapterPlan.is_stale -eq $true
    ) {
        throw "Accepted Chapter Plan is invalid"
    }
    $chapterBeatPurposes = @(
        $chapterPlan.scene_beats |
            ForEach-Object { ([string]$_.purpose).Trim() } |
            Where-Object { $_ }
    )
    if (
        @($chapterPlan.scene_beats).Count -lt 10 -or
        @($chapterBeatPurposes | Select-Object -Unique).Count -lt 10
    ) {
        throw "Accepted Chapter Plan must contain at least ten distinct, purposeful scene beats"
    }
    $chapterLocationIds = @(
        $chapterPlan.scene_beats |
            ForEach-Object { [string]$_.location_id } |
            Where-Object { $_ }
    )
    if (
        $chapterLocationIds.Count -eq 0 -or
        @($chapterLocationIds | Where-Object { $_ -ne $locationEntityId }).Count -ne 0
    ) {
        throw "Accepted Chapter Plan did not preserve the canonical location ID"
    }
    $targetChapterCharacters = [int]$chapterPlan.target_word_count
    if (
        $targetChapterCharacters -lt $chapterTargetMinimum -or
        $targetChapterCharacters -gt $chapterTargetMaximum
    ) {
        throw (
            "Accepted Chapter Plan target $targetChapterCharacters is outside " +
            "the required range $chapterTargetMinimum-$chapterTargetMaximum"
        )
    }
    Write-Output "CHAPTER_PLAN_SCENE_BEATS=$(@($chapterPlan.scene_beats).Count)"
    $workflowWritingAim = [Math]::Min(
        $chapterTargetMaximum,
        $targetChapterCharacters + 300
    )
    $chapterBoundaryContract.writing_aim_non_whitespace_characters = $workflowWritingAim

    Write-Output "[12/15] Execute idempotent asynchronous Chapter Workflow"
    $successfulRun = $null
    $successfulAttempt = 0
    $successfulFinalCharacters = 0
    $successfulQualityScores = $null
    $chapterWritingInstruction = @(
        "Write the complete chapter 1 prose in Simplified Chinese from the accepted Chapter Plan and Canon. Preserve every plan coordinate, the canonical character name $canonicalCharacterName, the TIDE-17 identifier, and third-person limited viewpoint.",
        "Establish once the TIDE-17 warning dated 11月8日 and the sealed physical maintenance record dated 11月10日. Perform the planned readiness inspection once and show its direct observable result. Observe one fixed physical navigation marker.",
        "In beat 2, record the warning date 11月8日 and the fixed marker direction once in the pocket notebook, and leave that page open. Perform the readiness inspection once, show its direct result, and do not copy the inspection result into the notebook.",
        "Send exactly one clearly worded radio inquiry at T0. The existing relative elapsed-duration counter on TIDE-17's radio status line starts at T0 and shows T0+4 minutes when the verbatim echo arrives. Describe the link status in Chinese as changing from 待回 to 已回 at that same event. Do not add a wall clock, absolute time, or separate timing device, and do not issue another inquiry.",
        "The measured echo proves the four-minute delay only and does not independently confirm beacon status. State this conclusion once. The inquiry is spoken once and echoed verbatim once. Do not replay, re-read, or compare the returned message word by word, and do not repeat this conclusion in later beats. Use the Chinese link labels 待回 and 已回 in prose, never the English words pending or received.",
        "During the one continuous wait, complete one specific safety action with a concrete physical consequence, then do not repeat or recheck it. The radio status-line duration counter continues running during this action. Mention the duration counter only at T0 and once at T0+4, never describe it as stopped, paused, reset, or frozen, and do not restate pending status during the intervening safety action. Inspect the maintenance record and intact seal once, then open it. Read the record date once and compare it with the existing notebook entry once, without rereading the warning or rechecking either source. In beat 10, return the radio selector to its marked standby position and set the opened record beneath the dry edge of the tool case without issuing another inquiry, showing both physical results before leaving the discrepancy unresolved. In the final beat write only 11月10日 to the right of the already written 11月8日.",
        "Cover all eleven accepted scene beats in order. Develop each through its own concrete action, dialogue where useful, physical reaction, and observable consequence. Keep each beat concise and move directly to the next causal action. Use concrete causal detail rather than repeated statements that nothing happened or that the link remained pending. Reach a total near $workflowWritingAim characters through distinct consequential prose, with a hard minimum of $chapterTargetMinimum, a preferred ceiling of $chapterTargetMaximum, and an absolute maximum of $chapterHardMaximum. Do not pad or repeat.",
        "If a review correction removes material, replace it with new, grounded detail before the final action and retain at least $chapterTargetMinimum non-whitespace characters. Never satisfy the length target with a summary, repeated evidence check, duplicated explanation, or any event after the planned closing action.",
        "Use only T0 and T0+4 minutes as time references. The duration indicator is an established part of the existing radio status line, not another device or confirmation source. Do not compare clocks or add absolute readings. Do not invent a warning, transmission, location, technology, or cause for the discrepancy.",
        "The final planned beat writes only 11月10日 to the right of the 11月8日 entry already recorded in beat 2, then ends with this exact final sentence: '$chapterTerminalSentence'. This is the final action and final prose. Do not copy 11月8日 again, close or move the notebook, inspect its heading, confirm handwriting, recheck either date, or write anything after that sentence. Do not include scene labels, plan text, word counts, or editing instructions in the prose."
    ) -join "`n"
    $workflowDeduplicated = $false
    for ($workflowAttempt = 1; $workflowAttempt -le $WorkflowAttempts; $workflowAttempt++) {
        $idempotencyKey = "v1:${novelId}:chapter-1:attempt-$workflowAttempt"
        if (-not $idempotencyKey.StartsWith("v1:${novelId}:")) {
            throw "Workflow idempotency key lost the Novel ID scope"
        }
        $workflowPayload = @{
            user_id = $userId
            novel_id = $novelId
            instruction = $chapterWritingInstruction
            chapter_plan_id = [string]$chapterPlan.chapter_plan_id
            chapter_plan_revision = [int]$chapterPlan.revision
            provider = "deepseek"
            use_memory = $true
            auto_rewrite = $true
            max_revision_rounds = 3
            review_retry_attempts = 2
            review_retry_reasoning_effort = "none"
            minimum_overall_score = 80
            minimum_dimension_score = 70
            require_all_issues_resolved = $true
            chapter_reasoning_effort = "low"
            review_reasoning_effort = "medium"
            rewrite_reasoning_effort = "none"
            chapter_temperature = 0.2
            review_temperature = 0.0
            rewrite_temperature = 0.3
            chapter_max_tokens = 6000
            review_max_tokens = 2500
            rewrite_max_tokens = 6000
            rewrite_on_severities = @("critical", "major", "moderate")
            metadata = @{
                acceptance = "v$ExpectedVersion"
                attempt = $workflowAttempt
                chapter_boundary_contract = $chapterBoundaryContract
            }
        }
        $queueHeaders = @{
            "Idempotency-Key" = $idempotencyKey
            "X-Workflow-Priority" = "10"
            "X-Workflow-Max-Attempts" = "2"
            "X-Workflow-Retry-Base-Seconds" = "2"
            "X-Workflow-Timeout-Seconds" = "1200"
        }
        $submission = Invoke-Api `
            -Method POST `
            -Path "/workflows/chapter/runs/async" `
            -Body $workflowPayload `
            -Headers $queueHeaders
        if (
            $submission.data.deduplicated -ne $false -or
            [string]$submission.data.run.novel_id -ne $novelId
        ) {
            throw "Workflow submission was not new and scoped to the Novel"
        }
        $duplicate = Invoke-Api `
            -Method POST `
            -Path "/workflows/chapter/runs/async" `
            -Body $workflowPayload `
            -Headers $queueHeaders
        if (
            $duplicate.data.deduplicated -ne $true -or
            [string]$duplicate.data.run.run_id -ne [string]$submission.data.run.run_id -or
            [string]$duplicate.data.run.novel_id -ne $novelId
        ) {
            throw "Workflow idempotency contract failed"
        }
        $workflowDeduplicated = $true
        $terminalRun = Wait-WorkflowTerminal `
            -RunId ([string]$submission.data.run.run_id)
        $terminalResult = $terminalRun.result
        $terminalQualityScores = $terminalResult.quality_scores
        $terminalFinalCharacters = [int]$terminalResult.metadata.content_non_whitespace_chars
        $terminalFinalContent = [string]$terminalResult.final_content
        $terminalFinalContent = $terminalFinalContent.TrimEnd()
        $terminalEndingOccurrences = [regex]::Matches(
            $terminalFinalContent,
            [regex]::Escape($chapterTerminalSentence)
        ).Count
        $terminalEndingValid = (
            -not [string]::IsNullOrWhiteSpace($terminalFinalContent) -and
            $terminalEndingOccurrences -eq 1 -and
            $terminalFinalContent.EndsWith(
                $chapterTerminalSentence,
                [System.StringComparison]::Ordinal
            )
        )
        $terminalReviewApproved = (
            $null -ne $terminalResult.review_report -and
            $terminalResult.review_report.approved -eq $true
        )
        $terminalIssuesResolved = (
            @($terminalResult.unresolved_issue_ids).Count -eq 0
        )
        $terminalQualityThresholdsMet = (
            $null -ne $terminalQualityScores -and
            [double]$terminalQualityScores.overall -ge 80 -and
            [double]$terminalQualityScores.continuity -ge 70 -and
            [double]$terminalQualityScores.character_consistency -ge 70 -and
            [double]$terminalQualityScores.world_consistency -ge 70 -and
            [double]$terminalQualityScores.plot_logic -ge 70 -and
            [double]$terminalQualityScores.prose_quality -ge 70 -and
            [double]$terminalQualityScores.pacing -ge 70
        )
        if (
            $terminalRun.execution_status -eq "succeeded" -and
            $terminalRun.workflow_status -eq "completed" -and
            $terminalRun.quality_gate_passed -eq $true -and
            $terminalFinalCharacters -ge $chapterTargetMinimum -and
            $terminalFinalCharacters -le $chapterHardMaximum -and
            $terminalEndingValid -and
            $terminalReviewApproved -and
            $terminalIssuesResolved -and
            $terminalQualityThresholdsMet
        ) {
            $successfulRun = $terminalRun
            $successfulAttempt = $workflowAttempt
            $successfulFinalCharacters = $terminalFinalCharacters
            $successfulQualityScores = $terminalQualityScores
            break
        }
        Write-Warning (
            "Workflow attempt $workflowAttempt did not pass: " +
            "$($terminalRun.execution_status)/$($terminalRun.workflow_status); " +
            "quality_gate=$($terminalRun.quality_gate_passed); " +
            "characters=$terminalFinalCharacters/$chapterTargetMinimum; " +
            "terminal_ending_valid=$terminalEndingValid; " +
            "review_approved=$terminalReviewApproved; issues_resolved=$terminalIssuesResolved; " +
            "thresholds_met=$terminalQualityThresholdsMet; error=$($terminalRun.error)"
        )
        if ($workflowAttempt -lt $WorkflowAttempts) {
            $retryBrief = Format-WorkflowRetryBrief `
                -WorkflowResult $terminalResult `
                -AttemptNumber ($workflowAttempt + 1)
            if (-not [string]::IsNullOrWhiteSpace($retryBrief)) {
                $chapterWritingInstruction += "`n`n$retryBrief"
            }
        }
    }
    if ($null -eq $successfulRun) {
        throw "No Workflow attempt passed the complete quality gate"
    }

    Write-Output "[13/15] Import, explicitly accept and project accepted facts"
    $importResponse = Invoke-Api `
        -Method POST `
        -Path "/novels/$novelId/manuscript/chapters/import-workflow" `
        -Body @{
            workflow_run_id = [string]$successfulRun.run_id
            expected_manuscript_revision = $null
        }
    $imported = $importResponse.data
    $approved = @($imported.imported_revisions) |
        Where-Object { $_.review_status -eq "approved" } |
        Sort-Object revision -Descending |
        Select-Object -First 1
    if ($null -eq $approved) {
        throw "Workflow import did not create an approved Manuscript candidate"
    }
    $manuscriptChapterId = [string]$imported.chapter.manuscript_chapter_id
    $acceptResponse = Invoke-Api `
        -Method POST `
        -Path (
            "/novels/$novelId/manuscript/chapters/$manuscriptChapterId" +
            "/revisions/$($approved.revision)/accept"
        ) `
        -Body @{
            expected_manuscript_revision = [int]$imported.chapter.revision
        } `
        -TimeoutSec 600
    $accepted = $acceptResponse.data
    if (
        [int]$accepted.chapter.accepted_revision -ne [int]$approved.revision -or
        $accepted.accepted_revision.is_accepted -ne $true
    ) {
        throw "Manuscript explicit acceptance failed"
    }
    $projectionResponse = Invoke-Api `
        -Method GET `
        -Path (
            "/novels/$novelId/manuscript/chapters/$manuscriptChapterId" +
            "/revisions/$($approved.revision)/fact-projection"
        )
    $projection = $projectionResponse.data
    if ($projection.status -eq "failed") {
        $projectionResponse = Invoke-Api `
            -Method POST `
            -Path (
                "/novels/$novelId/manuscript/chapters/$manuscriptChapterId" +
                "/revisions/$($approved.revision)/fact-projection/retry"
            ) `
            -TimeoutSec 600
        $projection = $projectionResponse.data
    }
    if ($projection.status -ne "completed" -or [int]$projection.failed_count -ne 0) {
        throw "Accepted fact projection did not complete"
    }

    Write-Output "[14/15] Verify deterministic export, restart durability and user isolation"
    $exportArguments = @(
        "-NoProfile",
        "-ExecutionPolicy", "Bypass",
        "-File", ".\scripts\sprint09c3_export_drill.ps1",
        "-NovelId", $novelId,
        "-ApiRoot", $apiRoot
    )
    if ($Isolated) {
        $exportArguments += @(
            "-ContainerName", $backendContainer,
            "-SkipRestart"
        )
    }
    if ($AccessToken) {
        $exportArguments += @("-AccessToken", $AccessToken)
    }
    $exportOutput = & powershell @exportArguments
    $exportExit = $LASTEXITCODE
    $exportOutput | Write-Output
    if ($exportExit -ne 0) { throw "Deterministic novel export failed" }
    $exportReport = @{}
    foreach ($line in @($exportOutput)) {
        $text = [string]$line
        if ($text -match "^([A-Z0-9_]+)=(.*)$") {
            $exportReport[$matches[1]] = $matches[2]
        }
    }
    if (
        $exportReport["EXPORT_DRILL"] -ne "OK" -or
        $exportReport["DETERMINISTIC"] -ne "true" -or
        [int]$exportReport["ACCEPTED_CHAPTERS"] -ne 1 -or
        [string]$exportReport["MANIFEST_SHA256"] -notmatch "^[a-f0-9]{64}$"
    ) {
        throw "Export report is incomplete"
    }
    if ($Isolated) {
        Write-Output "[14a] Restart only the isolated Backend for durability verification"
        docker restart $backendContainer
        if ($LASTEXITCODE -ne 0) { throw "Isolated Backend restart failed" }
        [void](Wait-HttpStatus "$apiRoot/health")
    }
    $durableProject = Invoke-Api -Method GET -Path "/novels/$novelId"
    $durableManuscript = Invoke-Api `
        -Method GET `
        -Path "/novels/$novelId/manuscript/chapters/$manuscriptChapterId"
    if (
        [string]$durableProject.data.novel_id -ne $novelId -or
        [int]$durableManuscript.data.chapter.accepted_revision -ne [int]$approved.revision
    ) {
        throw "Accepted product journey did not survive Backend restart"
    }
    if ($AccessToken) {
        $scopeRejected = $false
        try {
            Invoke-Api `
                -Method GET `
                -Path "/novels?user_id=v1-release-other-$runStamp&limit=200" |
                Out-Null
        }
        catch {
            if ($_ -match "403|declared user|scope") {
                $scopeRejected = $true
            }
        }
        if (-not $scopeRejected) {
            throw "Authenticated cross-user declaration was not rejected"
        }
    }
    else {
        $otherUser = Invoke-Api `
            -Method GET `
            -Path "/novels?user_id=v1-release-other-$runStamp&limit=200"
        if (@($otherUser.data | Where-Object { $_.novel_id -eq $novelId }).Count -ne 0) {
            throw "Novel leaked into another user list scope"
        }
    }
    $workerRunning = docker inspect -f "{{.State.Running}}" $workerContainer
    if ($LASTEXITCODE -ne 0 -or $workerRunning.Trim() -ne "true") {
        throw "Worker is not running after Backend restart"
    }
    $backendStatus = Wait-HttpStatus "$apiRoot/health"
    $frontendStatus = Wait-HttpStatus "$frontendRoot/healthz"

    Write-Output "[15/15] Report"
    $backendImage = docker image inspect $backendImageName -f "{{.Id}}"
    $frontendImage = docker image inspect $frontendImageName -f "{{.Id}}"
    $workerImage = docker image inspect $workerImageName -f "{{.Id}}"
    Write-Output "V1_RELEASE_DRILL=OK"
    Write-Output "VERSION=$expectedVersion"
    Write-Output "BASELINE_VERSION=$baselineVersion"
    Write-Output "USER_ID=$userId"
    Write-Output "NOVEL_ID=$novelId"
    Write-Output "ENTITY_ID=$entityId"
    Write-Output "LOCATION_ENTITY_ID=$locationEntityId"
    Write-Output "NOVEL_PLAN_REVISION=$($novelPlan.revision)"
    Write-Output "STORY_ARC_ID=$($arc.arc_id)"
    Write-Output "STORY_ARC_REVISION=$($arc.revision)"
    Write-Output "CHAPTER_PLAN_ID=$($chapterPlan.chapter_plan_id)"
    Write-Output "CHAPTER_PLAN_REVISION=$($chapterPlan.revision)"
    Write-Output "CHAPTER_PLAN_TARGET_WORD_COUNT=$targetChapterCharacters"
    Write-Output "WORKFLOW_WRITING_AIM=$workflowWritingAim"
    Write-Output "PLANNER_TARGETS=3"
    Write-Output "PLANNER_GENERATIONS=$plannerCalls"
    Write-Output "PLANNER_TOTAL_TOKENS=$plannerTokens"
    Write-Output "PLANNER_CANDIDATE_ONLY=true"
    Write-Output "PLANNING_EXPLICIT_ACCEPT=true"
    Write-Output "WORKFLOW_RUN_ID=$($successfulRun.run_id)"
    Write-Output "WORKFLOW_ATTEMPT=$successfulAttempt"
    Write-Output "WORKFLOW_IDEMPOTENT=$($workflowDeduplicated.ToString().ToLowerInvariant())"
    Write-Output "WORKFLOW_STATUS=$($successfulRun.workflow_status)"
    Write-Output "QUALITY_GATE_PASSED=$($successfulRun.quality_gate_passed.ToString().ToLowerInvariant())"
    Write-Output "CHAPTER_TERMINAL_SENTENCE_VALID=true"
    Write-Output "MANUSCRIPT_CHAPTER_ID=$manuscriptChapterId"
    Write-Output "MANUSCRIPT_REVISION=$($approved.revision)"
    Write-Output "MANUSCRIPT_EXPLICIT_ACCEPT=true"
    Write-Output "FACT_PROJECTION_STATUS=$($projection.status)"
    Write-Output "FACT_PROJECTION_TOTAL=$($projection.total_count)"
    Write-Output "FACT_PROJECTION_COMPLETED=$($projection.completed_count)"
    Write-Output "EXPORT_FILES=$($exportReport['FILES'])"
    Write-Output "EXPORT_MANIFEST_SHA256=$($exportReport['MANIFEST_SHA256'])"
    Write-Output "EXPORT_DETERMINISTIC=true"
    Write-Output "RESTART_DURABLE=true"
    Write-Output "USER_SCOPE_ISOLATED=true"
    Write-Output "SCHEMA_VERSION=$($schema.target_version)"
    Write-Output "BACKEND_STATUS=$backendStatus"
    Write-Output "FRONTEND_STATUS=$frontendStatus"
    Write-Output "OLLAMA_STATUS=$ollamaStatus"
    Write-Output "WORKER_RUNNING=$($workerRunning.Trim())"
    Write-Output "WORKER_TEXT_MODEL=$($workerTextModel.Trim())"
    Write-Output "BACKEND_LOCKED_PACKAGES=$($dependency.backend_locked_packages)"
    Write-Output "FRONTEND_LOCKED_PACKAGES=$($dependency.frontend_locked_packages)"
    Write-Output "BACKEND_IMAGE=$backendImage"
    Write-Output "FRONTEND_IMAGE=$frontendImage"
    Write-Output "WORKER_IMAGE=$workerImage"
    if ($Isolated) {
        $productionDatabaseSha256After = (Get-FileHash -Algorithm SHA256 -LiteralPath $productionDatabasePath).Hash.ToLowerInvariant()
        if ($productionDatabaseSha256After -ne $productionDatabaseSha256Before) {
            throw "Isolated journey modified the production database."
        }
        Write-Output "PRODUCTION_DATA_MODIFIED=false"
        Write-Output "ISOLATED_COMPOSE_PROJECT=$composeProjectName"
        Write-Output "ISOLATED_DATA_DIRECTORY=$isolatedDataDirectory"
        Write-Output "ISOLATED_OLLAMA_VOLUME_REUSED=$($ollamaVolumeExternal.ToString().ToLowerInvariant())"
    }
    else {
        Write-Output "PRODUCTION_DATA_MODIFIED=true"
    }
    Write-Output "LOCAL_GO_CANDIDATE=true"
    Write-Output "DISTRIBUTION_DECISION=pending_hosted_release"

    if ($Isolated) {
        $acceptanceDirectory = Join-Path $repoRoot "data\isolated_acceptance_runs"
        [void][System.IO.Directory]::CreateDirectory($acceptanceDirectory)
        $statusLines = @(git status --porcelain --untracked-files=all)
        if ($LASTEXITCODE -ne 0) { throw "Could not capture source worktree status" }
        $sourceCommit = (git rev-parse HEAD).Trim()
        if ($LASTEXITCODE -ne 0) { throw "Could not capture source commit" }
        $sourceWorktreeClean = (
            $initialChanges.Count -eq 0 -and $statusLines.Count -eq 0 -and
            $startingCommit -eq $sourceCommit
        )
        $journeyEvidence = [ordered]@{
            sprint = "10E"
            version = $expectedVersion
            recorded_at = (Get-Date).ToUniversalTime().ToString("o")
            rehearsal_only = (-not $sourceWorktreeClean)
            source_commit = $sourceCommit
            source_worktree_clean = $sourceWorktreeClean
            drill_script_sha256 = $runScriptSha256
            product_journey = @{
                result = "OK"
                user_id = $userId
                novel_id = $novelId
                planning = @{
                    targets = 3
                    generations = $plannerCalls
                    candidate_only = $true
                    explicitly_accepted = $true
                    novel_plan_revision = $novelPlan.revision
                    story_arc_id = $arc.arc_id
                    story_arc_revision = $arc.revision
                    chapter_plan_id = $chapterPlan.chapter_plan_id
                    chapter_plan_revision = $chapterPlan.revision
                    chapter_plan_target_word_count = $targetChapterCharacters
                    chapter_length_policy = @{
                        minimum_non_whitespace_characters = $chapterTargetMinimum
                        target_aim_non_whitespace_characters = $chapterTargetAim
                        drafting_aim_non_whitespace_characters = $workflowWritingAim
                        preferred_maximum_non_whitespace_characters = $chapterTargetMaximum
                        absolute_maximum_non_whitespace_characters = $chapterHardMaximum
                    }
                }
                workflow = @{
                    run_id = $successfulRun.run_id
                    attempts = $workflowAttempt
                    successful_attempt = $successfulAttempt
                    idempotent = $workflowDeduplicated
                    execution_status = $successfulRun.execution_status
                    workflow_status = $successfulRun.workflow_status
                    quality_gate_passed = $successfulRun.quality_gate_passed
                    review_approved = $successfulRun.result.review_report.approved
                    unresolved_issue_ids = @($successfulRun.result.unresolved_issue_ids)
                    final_non_whitespace_characters = $successfulFinalCharacters
                    quality_scores = $successfulQualityScores
                    terminal_action_verified = $true
                    minimum_overall_score = 80
                    minimum_dimension_score = 70
                }
                manuscript = @{
                    chapter_id = $manuscriptChapterId
                    revision = $approved.revision
                    explicitly_accepted = $true
                }
                fact_projection = @{
                    status = $projection.status
                    total = $projection.total_count
                    completed = $projection.completed_count
                    failed = $projection.failed_count
                }
                export = @{
                    files = $exportReport["FILES"]
                    accepted_chapters = $exportReport["ACCEPTED_CHAPTERS"]
                    manifest_sha256 = $exportReport["MANIFEST_SHA256"]
                    deterministic = $true
                }
                runtime = @{
                    backend_status = $backendStatus
                    frontend_status = $frontendStatus
                    ollama_status = $ollamaStatus
                    worker_running = ($workerRunning.Trim() -eq "true")
                    restart_durable = $true
                    user_scope_isolated = $true
                    text_provider = "deepseek"
                    text_model = $textModel.Trim()
                    worker_text_model = $workerTextModel.Trim()
                    retrieval_embedding_model = "qwen3-embedding:0.6b"
                    retrieval_embedding_manifest_sha256 = $retrievalModelManifestSha256
                    retrieval_embedding_volume_reused = $ollamaVolumeExternal
                }
                schema_migration = @{
                    result = "verified"
                    backup_id = $script:IsolatedMigrationBackupId
                    target_version = $schema.target_version
                }
                checks = @{
                    project_created = $true
                    story_bible_aligned = $true
                    planner_candidate_only = $true
                    planning_explicitly_accepted = $true
                    worker_deepseek_configured = $true
                    workflow_idempotent = $true
                    workflow_quality_gate_passed = $true
                    chapter_terminal_action_verified = $true
                    manuscript_explicitly_accepted = $true
                    fact_projection_completed = $true
                    export_deterministic = $true
                    restart_durable = $true
                    user_scope_isolated = $true
                }
            }
            automation = @{
                hosted_ci_executed = $false
                hosted_release_executed = $false
                local_equivalent_gates_passed = $true
            }
            production_data = @{
                modified = $false
                novels_db_sha256_before = $productionDatabaseSha256Before
                novels_db_sha256_after = $productionDatabaseSha256After
            }
            secrets_recorded = $false
            provider_endpoints_recorded = $false
            business_content_recorded = $false
            production_data_modified = $false
            result = "PASS"
        }
        $evidencePath = Join-Path $acceptanceDirectory "10e-$runStamp.json"
        $evidenceJson = $journeyEvidence | ConvertTo-Json -Depth 30
        [System.IO.File]::WriteAllText(
            $evidencePath,
            $evidenceJson + [Environment]::NewLine,
            [System.Text.UTF8Encoding]::new($false)
        )
        $repositoryPrefix = [System.IO.Path]::GetFullPath($repoRoot) + [System.IO.Path]::DirectorySeparatorChar
        $evidenceFullPath = [System.IO.Path]::GetFullPath($evidencePath)
        if (-not $evidenceFullPath.StartsWith($repositoryPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "Isolated acceptance evidence escaped the repository root."
        }
        $relativeEvidencePath = $evidenceFullPath.Substring($repositoryPrefix.Length)
        Write-Output "ISOLATED_ACCEPTANCE_EVIDENCE=$relativeEvidencePath"
    }
}
finally {
    if ($Isolated -and $composeProjectName) {
        if ($PreflightOnly) {
            Write-Output "ISOLATED_RESOURCE_CLEANUP=not_required"
        }
        else {
            $cleanupError = $null
            try {
                docker-compose @composeWorkerArgs down --remove-orphans
                if ($LASTEXITCODE -ne 0) {
                    $cleanupError = "Isolated Compose services did not stop cleanly."
                }
            }
            catch {
                $cleanupError = "Isolated Compose cleanup failed."
            }
            if ($cleanupError) {
                Write-Warning $cleanupError
                Write-Warning "Isolated containers and their named embedding volume were retained for inspection."
            }
            else {
                foreach ($imageName in @(
                    $backendImageName,
                    $frontendImageName,
                    $workerImageName,
                    $regressionImageName
                )) {
                    docker image rm $imageName 2>$null | Out-Null
                }
                Write-Output "ISOLATED_DATABASE_RETAINED=$(Join-Path 'data' $isolatedDataDirectory)"
            }
        }
        if ($composeOverridePath -and (Test-Path -LiteralPath $composeOverridePath -PathType Leaf)) {
            Remove-Item -LiteralPath $composeOverridePath -Force
        }
    }
    Restore-EnvironmentValue -Name "PYTHONPATH" -Value $previousPythonPath
    Restore-EnvironmentValue `
        -Name "NOVELFORGE_BIND_HOST" `
        -Value $previousBindHost
    Restore-EnvironmentValue -Name "DEBUG" -Value $previousDebug
    Restore-EnvironmentValue `
        -Name "ALLOW_INSECURE_NETWORK_EXPOSURE" `
        -Value $previousOverride
    Restore-EnvironmentValue -Name "DEEPSEEK_API_KEY" -Value $previousDeepSeekApiKey
    Restore-EnvironmentValue -Name "DEEPSEEK_MODEL" -Value $previousDeepSeekModel
    Restore-EnvironmentValue `
        -Name "NOVELFORGE_BACKEND_BASE_IMAGE" `
        -Value $previousRegressionBaseImage
    Restore-EnvironmentValue `
        -Name "NOVELFORGE_BACKEND_TEST_IMAGE" `
        -Value $previousRegressionTestImage
}
