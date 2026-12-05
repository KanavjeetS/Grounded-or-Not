# Grounded or Not

Grounded or Not is a policy verification project for customer support AI. The current milestone provides a fixed sample report shared by a CLI and dashboard. The verification engine is planned in [BUILD_PLAN.md](BUILD_PLAN.md).

## Run the sample

Install Python 3.11 or later and Node.js, then run:

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -e .
.\.venv\Scripts\grounded sample
.\.venv\Scripts\grounded validate packages/core/grounded/sample_report.json
cd apps/dashboard
npm install
npm run dev
```

The sample uses fictional policy text and returns a fixed report. It does not evaluate arbitrary answers.

The versioned request and report contracts are in `schemas/`. The report schema is also packaged with the CLI. Run `python -m pip install -e ".[dev]"` followed by `python -m pytest tests` to check the sample and contracts.
