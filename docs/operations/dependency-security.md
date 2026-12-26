# Dependency-security scope

The standard text-only project profile uses `pypdf` for native text PDF ingestion. The Python CI
dependency audit covers the installed `dev`, `server` and `decomposer` extras, not every optional
dependency combination in the universal lock. No vulnerability finding is allowlisted or ignored.
A separate assertion rejects Pillow in that profile. Tests continue to exercise real, generated
native PDF pages, page boundaries, empty pages, source hashes, title metadata changes, line spans,
and parser/Docling configuration contracts using the existing PDF writer.

The previous test-only ReportLab dependency pulled Pillow into this profile. It was removed in
favor of the existing pypdf writer. The optional OCR/vision `ingest` extra continues to pull Pillow
through Docling and related dependencies. [GHSA-rr9w-vmjp-9cg9](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9)
lists Pillow <= 13.0.0 as affected with no published patched version at the time of this change.
That extra remains **outside supported deployment profiles**: do not install or run it in
supported environments until a fixed upstream version is pinned and a separate full audit succeeds.
A lockfile containing optional package metadata is not proof of installed or audited software.
Retaining the existing experimental OCR implementation is not a security endorsement.

The Nginx dashboard image uses the upstream unprivileged Alpine base pinned by digest. The upstream
full image includes curl for generic service discovery; the dashboard does not need it. Its runtime
build removes curl and checks that neither curl nor libcurl remain installed, failing if an
upstream dependency keeps either one. BusyBox wget remains available for the actual Docker Compose
readiness probe. The hosted container smoke test still exercises the real proxied UI, readiness,
OpenAPI and verification endpoint. Image SBOMs and high-severity scanner gates remain unchanged.
A successful build or local source inspection alone does not establish that the image is clean:
the hosted image build, endpoint smoke check, SBOM scan and fresh advisory feeds must complete.

Local post-remediation locked base/dev/server/decomposer/SDK environment: `pip-audit
--progress-spinner off --skip-editable` exited 0 with "No known vulnerabilities found". Its output
explicitly excluded the non-PyPI `en-core-web-sm` wheel (3.8.0, unavailable in the PyPI advisory
index) and the editable project distribution. This is not an audit of the optional Docling/image
extras or the separate CPU-model environment. Exact-head hosted package/container scans remain
required before claiming the release gate is green.

The full-history secret scan identified exactly three public integrity digests in the genuine
ModernBERT measurement JSON as generic API-key-like random strings (historical commit
`148130715c6620f8600fd961114544124263b24e`, lines 9–11). The tokenizer, tokenizer configuration,
and special-token map SHA-256 values are the public pinned artifact integrity values committed
in `packages/core/grounded/modernbert.py`; all three were independently recomputed from the
downloaded pinned files and match exactly. They do not authenticate or grant access to anything.
The repository-root `.gitleaksignore` uses the [official documented fingerprint syntax](https://github.com/gitleaks/gitleaks#-gitleaksignore)
for only the three exact historical findings. The report is unchanged; full history scanning,
default detection rules, and all other findings remain enabled. A moved/copied match or a new
commit matching the rule is not globally excluded and must be reviewed separately.
