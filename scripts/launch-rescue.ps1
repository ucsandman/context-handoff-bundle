param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('codex', 'antigravity')]
    [string]$Target
)

$ErrorActionPreference = 'Stop'
$checkpointRoot = Join-Path $HOME '.context-handoff-bundles\checkpoints'
$checkpoint = Get-ChildItem -LiteralPath $checkpointRoot -Filter '*.json' |
    Sort-Object LastWriteTimeUtc -Descending |
    Select-Object -First 1
if (-not $checkpoint) { throw 'No recovery checkpoint exists yet. Start Claude Code once, then retry.' }

$state = Get-Content -Raw -LiteralPath $checkpoint.FullName | ConvertFrom-Json
$project = [string]$state.cwd
if (-not (Test-Path -LiteralPath $project)) { throw "Checkpoint project no longer exists: $project" }

$artifactDir = Join-Path $project '.agent-rescue'
New-Item -ItemType Directory -Force -Path $artifactDir | Out-Null
$resumeFile = Join-Path $artifactDir ("RESUME-{0}.md" -f $Target.ToUpperInvariant())
& agent-rescue --target $Target --output $resumeFile
if ($LASTEXITCODE -ne 0) { throw 'Could not create recovery bootstrap.' }

$prompt = "Read '$resumeFile' first. Verify the current diff before changing files, then continue the interrupted work."
Set-Clipboard -Value $prompt

if ($Target -eq 'codex') {
    Start-Process -FilePath 'powershell.exe' -WorkingDirectory $project -ArgumentList @('-NoExit', '-Command', "codex -C `"$project`" `"$prompt`"")
} else {
    # Antigravity's interactive mode does not reliably accept an initial prompt
    # across versions. The exact prompt is already on the clipboard.
    Start-Process -FilePath 'powershell.exe' -WorkingDirectory $project -ArgumentList @('-NoExit', '-Command', 'agy')
    Add-Type -AssemblyName PresentationFramework
    [System.Windows.MessageBox]::Show("Antigravity opened in $project. The recovery prompt is already copied: paste it once into the new session.", 'Recovery ready') | Out-Null
}
