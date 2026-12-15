param(
    [switch]$PythonOnly
)

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
$pytestTempBase = Join-Path $repoRoot '.pytest-temp'
$npmCommand = if ($env:OS -eq 'Windows_NT') { 'npm.cmd' } else { 'npm' }
$npxCommand = if ($env:OS -eq 'Windows_NT') { 'npx.cmd' } else { 'npx' }
$pythonCommand = if ($env:OS -eq 'Windows_NT') {
    $venvPython = Join-Path $repoRoot '.venv\Scripts\python.exe'
    if (Test-Path $venvPython) { $venvPython } else { 'python' }
} else {
    $venvPython = Join-Path $repoRoot '.venv/bin/python'
    if (Test-Path $venvPython) { $venvPython } else { 'python' }
}

function Invoke-CheckedStep {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][scriptblock]$Command
    )

    Write-Host "`n== $Name =="
    & $Command
    if ($LASTEXITCODE -ne 0) {
        throw "$Name failed with exit code $LASTEXITCODE."
    }
}

Push-Location $repoRoot
try {
    Invoke-CheckedStep 'Python dependency audit' { & $pythonCommand -m pip_audit --progress-spinner off --skip-editable }
    Invoke-CheckedStep 'Python lint' { & $pythonCommand -m ruff check . }
    Invoke-CheckedStep 'Python package types' { & $pythonCommand -m mypy --strict packages/core/grounded apps/mcp_server/grounded_mcp }
    Invoke-CheckedStep 'CLI interface contract' { & $pythonCommand scripts/generate_cli_contract.py --check }
    Invoke-CheckedStep 'Wheel package artifacts' { & $pythonCommand scripts/check_package_artifacts.py }
    Invoke-CheckedStep 'Python tests' { & $pythonCommand -m pytest --basetemp $pytestTempBase }
    Invoke-CheckedStep 'TypeScript SDK contract sync' { & $pythonCommand scripts/sync_sdk_contracts.py --check }

    if (-not $PythonOnly) {
        Push-Location (Join-Path $repoRoot 'apps/dashboard')
        try {
            Invoke-CheckedStep 'Install dashboard dependencies' { & $npmCommand ci }
            Invoke-CheckedStep 'Audit dashboard dependencies' { & $npmCommand audit --audit-level=high }
            Invoke-CheckedStep 'Build dashboard' { & $npmCommand run build }
            Invoke-CheckedStep 'Install Playwright Chromium' { & $npxCommand playwright install chromium }
            Invoke-CheckedStep 'Dashboard browser tests' { & $npmCommand run test:e2e -- --workers=1 }
        }
        finally {
            Pop-Location
        }

        Push-Location (Join-Path $repoRoot 'packages/sdk-typescript')
        try {
            Invoke-CheckedStep 'Install TypeScript SDK dependencies' { & $npmCommand ci }
            Invoke-CheckedStep 'Audit TypeScript SDK dependencies' { & $npmCommand audit --audit-level=high }
            Invoke-CheckedStep 'Test TypeScript SDK' { & $npmCommand test }
            Invoke-CheckedStep 'Check TypeScript SDK package contents' { & $npmCommand run pack:check }
        }
        finally {
            Pop-Location
        }
    }
}
finally {
    Pop-Location
}
