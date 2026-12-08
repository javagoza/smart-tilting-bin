param(
    [Parameter(Mandatory=$true)][string]$HostName,
    [Parameter(Mandatory=$true)][string]$User,
    [string]$RemotePath = "/opt/tiltie"
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

$Archive = Join-Path $env:TEMP "tiltie-deploy.tar.gz"
$SetupScript = Join-Path $PSScriptRoot "setup_cm4.sh"

if (Test-Path $Archive) { Remove-Item $Archive -Force }

tar -czf $Archive `
    --exclude=.venv `
    --exclude=.git `
    --exclude=__pycache__ `
    --exclude=.pytest_cache `
    --exclude='*.pyc' `
    .

$Target = "${User}@${HostName}"
Write-Host "Uploading project to $Target..."
scp $Archive "${Target}:/tmp/tiltie-deploy.tar.gz"
scp $SetupScript "${Target}:/tmp/setup_cm4.sh"

Write-Host "Running setup on the CM4 (sudo may ask for a password)..."
ssh -t $Target "chmod +x /tmp/setup_cm4.sh && sudo /tmp/setup_cm4.sh '$RemotePath' '$User'"
