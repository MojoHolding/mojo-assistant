# One-time Git setup for the MOJO AI Assistant.
# Usage (PowerShell, in this folder):
#   powershell -ExecutionPolicy Bypass -File .\setup-git.ps1 -RemoteUrl https://github.com/<account>/mojo-assistant.git
param([Parameter(Mandatory = $true)][string]$RemoteUrl)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Write-Host "Git is not installed. Run:  winget install --id Git.Git -e   then open a new PowerShell and retry." -ForegroundColor Red
    exit 1
}
if (-not (git config --global user.email)) {
    Write-Host 'Set your Git identity first:' -ForegroundColor Yellow
    Write-Host '  git config --global user.name  "Your Name"'
    Write-Host '  git config --global user.email "you@company.com"'
    exit 1
}

if (-not (Test-Path .git)) { git init -b main | Out-Null }
git add .

# Safety check: never push secrets or the local database
$staged = git diff --cached --name-only
$bad = $staged | Where-Object { $_ -match '(^|/)\.env$' -or $_ -match '^chroma_db/' -or $_ -match '\.(pem|key)$' }
if ($bad) {
    Write-Host "Aborted - these files must not be committed:" -ForegroundColor Red
    $bad | ForEach-Object { Write-Host "  $_" }
    git reset -q
    exit 1
}

Write-Host "Files to commit: $($staged.Count)" -ForegroundColor Cyan
git commit -m "Initial commit: MOJO AI Assistant" | Out-Null

if (git remote | Select-String -Quiet '^origin$') { git remote set-url origin $RemoteUrl }
else { git remote add origin $RemoteUrl }

git push -u origin main
Write-Host "Done. On the server run:  git clone $RemoteUrl ~/mojo-assistant" -ForegroundColor Green
