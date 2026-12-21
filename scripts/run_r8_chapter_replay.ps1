[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$DataDirectoryName,
    [Parameter(Mandatory)][ValidatePattern('^[a-zA-Z0-9][a-zA-Z0-9._:/@-]*$')][string]$RunnerImage,
    [Parameter(Mandatory)][string]$EditionSha256,
    [string]$GenerateOnce
)

$ErrorActionPreference = 'Stop'
$online = $PSBoundParameters.ContainsKey('GenerateOnce')
if ($DataDirectoryName -cnotmatch '\Ar8_[a-z0-9_]+\z' -or $EditionSha256 -cnotmatch '\A[a-f0-9]{64}\z' -or
    ($online -and $GenerateOnce -cnotmatch '\A[a-f0-9]{64}\z')) {
    throw 'Expected one isolated data directory and exact lowercase SHA-256 digests.'
}
$repo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$backend = Join-Path $repo 'backend'
$data = Join-Path $repo 'data'
$book = Join-Path $data "$DataDirectoryName/r8_book"
$reports = Join-Path $data 'chapter_replay_reports'
foreach ($path in @($data, (Join-Path $data $DataDirectoryName), $book, $backend)) {
    $item = Get-Item -LiteralPath $path -Force
    if (!$item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Replay paths must be real directories.'
    }
}
if (Test-Path -LiteralPath $reports) {
    $item = Get-Item -LiteralPath $reports -Force
    if (!$item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Invalid replay report directory.'
    }
}
$envFile = Join-Path $backend '.env'
$config = @(Select-String -LiteralPath $envFile -Pattern '^DEEPSEEK_MODEL=')
if ($config.Count -ne 1) { throw 'Expected exactly one DEEPSEEK_MODEL.' }
$model = $config[0].Line.Substring('DEEPSEEK_MODEL='.Length).Trim()
if ($model -cnotmatch '\Adeepseek-[a-z0-9._-]+\z') { throw 'Invalid DeepSeek model.' }
$root = "/app/data/$DataDirectoryName/r8_book"
$network = if ($online) { 'bridge' } else { 'none' }
$command = @(
    'run', '--rm', '--pull', 'never', '--read-only', '--network', $network,
    '--mount', "type=bind,source=$backend,target=/app,readonly",
    '--tmpfs', '/app/data', '--mount', "type=bind,source=$book,target=$root,readonly",
    '--tmpfs', '/tmp', '--tmpfs', '/app/logs', '-w', '/app', '--entrypoint', 'python',
    '-e', "DEEPSEEK_MODEL=$model", '-e', 'DEEPSEEK_ONLY=true', '-e', 'QWEN_CHAT_ENABLED=false',
    '-e', 'PYTHONPATH=/app'
)
if (!$online) { $command += @('-e', 'DEEPSEEK_API_KEY=offline') }
$command += @($RunnerImage, '-B', '-m', 'scripts.r8_chapter_replay', '--root', $root, '--edition-sha256', $EditionSha256)
if ($online) { $command += @('--generate-once', $GenerateOnce) }

$previousEncoding = [Console]::OutputEncoding
try {
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    $output = @(docker @command)
    if ($LASTEXITCODE -ne 0 -or !$output.Count) { throw 'Replay failed. No report written.' }
} finally {
    [Console]::OutputEncoding = $previousEncoding
}
$json = $output[-1]
$report = $json | ConvertFrom-Json
if ($report.diagnostic_only -ne $true -or $report.release_eligible -ne $false -or
    $report.generated -ne $online -or $report.edition_sha256 -cne $EditionSha256 -or
    ($online -and $report.preflight_sha256 -cne $GenerateOnce)) {
    throw 'Unexpected replay report.'
}
[void][IO.Directory]::CreateDirectory($reports)
$path = Join-Path $reports ("{0}_ch{1}_{2}.json" -f $DataDirectoryName, $report.chapter, [guid]::NewGuid().ToString('N'))
$stream = [IO.File]::Open($path, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write)
try {
    $bytes = [Text.Encoding]::UTF8.GetBytes($json)
    $stream.Write($bytes, 0, $bytes.Length)
} finally {
    $stream.Dispose()
}
[ordered]@{
    report = $path
    chapter = $report.chapter
    preflight_sha256 = $report.preflight_sha256
    generated = $report.generated
    quality_gate_passed = $report.quality_gate_passed
    release_eligible = $false
} | ConvertTo-Json -Compress
