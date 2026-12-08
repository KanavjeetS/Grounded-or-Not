param(
    [switch]$PythonOnly
)

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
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
    Invoke-CheckedStep 'Python core types' { & $pythonCommand -m mypy --strict packages/core/grounded/contracts.py packages/core/grounded/ci_output.py packages/core/grounded/aggregation.py packages/core/grounded/replay.py packages/core/grounded/normalization.py packages/core/grounded/segmentation.py packages/core/grounded/policy_diff.py packages/core/grounded/api.py packages/core/grounded/evidence.py packages/core/grounded/slot_validation.py packages/core/grounded/crossrefs.py packages/core/grounded/review_agreement.py packages/core/grounded/symbolic.py packages/core/grounded/rule_analysis.py packages/core/grounded/action_reasoning.py packages/core/grounded/claim_reasoning.py packages/core/grounded/verifier.py packages/core/grounded/policy.py packages/core/grounded/cli.py packages/core/grounded/snapshot_review.py packages/core/grounded/model_review.py packages/core/grounded/retrieval.py packages/core/grounded/docx_ingest.py packages/core/grounded/html_ingest.py packages/core/grounded/grounding_diagnostic.py packages/core/grounded/ensemble_diagnostic.py packages/core/grounded/factcg.py packages/core/grounded/modernbert.py packages/core/grounded/evaluation.py }
    Invoke-CheckedStep 'Python tests' { & $pythonCommand -m pytest }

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
    }
}
finally {
    Pop-Location
}
