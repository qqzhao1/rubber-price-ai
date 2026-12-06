param([Parameter(Mandatory = $true)][string]$Python)

$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$state = Join-Path $project 'data/workbench_live'
$null = New-Item -ItemType Directory -Force -Path $state
$log = Join-Path $state 'scheduler.log'
Push-Location -LiteralPath $project
try {
    Add-Content -LiteralPath $log -Encoding UTF8 -Value ("Started " + (Get-Date -Format o))
    [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
    $ErrorActionPreference = 'Continue'
    & $Python -X utf8 -u -m scripts.refresh_workbench 2>&1 |
        ForEach-Object { "$_" } | Add-Content -LiteralPath $log -Encoding UTF8
    $code = $LASTEXITCODE
    $ErrorActionPreference = 'Stop'
    Add-Content -LiteralPath $log -Encoding UTF8 -Value "Exited $code"
    exit $code
} finally {
    Pop-Location
}
