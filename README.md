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

The initial dashboard report uses fictional policy text and is fixed. To submit your own text to the development pipeline, install the server extra and start the API in a separate terminal:

```powershell
.\.venv\Scripts\python -m pip install -e ".[server]"
.\.venv\Scripts\python -m uvicorn grounded.api:app --host 127.0.0.1 --port 8000
```

The dashboard sends the form to this local service through Vite. The service is for local development and has no authentication. For the CLI, run `grounded check --policy policy.txt --answer answer.txt --question question.txt`. The question is optional, and `--format table` provides a concise display. The check exits with code 30 for review. Until evidence verification is implemented, every submitted answer is retained as one claim and receives `ABSTAIN` and `NEEDS_REVIEW`. Risk is unscored and reports are marked degraded.

## Draft policy snapshots

Run `grounded compile ./policies --out snapshot.json --no-rules` to create a draft from UTF-8 `.txt` files. Store the output outside the policy folder. The compiler preserves source text and zero-based, half-open Unicode code-point spans for each paragraph, along with content hashes. It rejects unsupported file types and existing output files. The snapshot is a draft with no rules or approvals. Its content hash checks accidental changes and is not a signature.

The draft Policy IR schema is in `schemas/policy-ir.schema.json`. Run `grounded validate-rules rules.json --snapshot snapshot.json` to check proposed rule types, ontology values, links, and source spans against a snapshot. This structural check does not establish that a rule faithfully represents its source. Human review, policy conflict checks, and publication are under development.

The versioned request and report contracts are in `schemas/`. The report schema is also packaged with the CLI. Run `python -m pip install -e ".[dev,server]"` followed by `python -m pytest tests` to check the pipeline and contracts.
