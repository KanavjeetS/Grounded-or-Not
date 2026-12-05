# Grounded or Not

Grounded or Not is a policy verification project for customer support AI. The current milestone provides a fixed sample report shared by a CLI and dashboard. The verification engine is planned in [BUILD_PLAN.md](BUILD_PLAN.md).

## Run the sample

Install Python 3.11 or later and Node.js, then run:

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -e .
.\.venv\Scripts\grounded sample
cd apps/dashboard
npm install
npm run dev
```

The sample uses fictional policy text and returns a fixed report. It does not evaluate arbitrary answers.
