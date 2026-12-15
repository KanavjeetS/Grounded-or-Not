# Compatibility matrix

Grounded or Not is pre-1.0. This matrix records declared minimums and the environments exercised by repository CI; it is not a general availability support promise or production qualification.

| Component | Declared or pinned version | CI coverage | Coverage limits |
| --- | --- | --- | --- |
| Python CLI, API, core, and MCP service | Python `>=3.12,<3.13`; repository pin is 3.12 | `ubuntu-latest` and `windows-latest` Python suites; strict mypy checks for core and MCP on Linux | macOS is not covered by CI. Only Python 3.12 is tested. MCP runtime cases run in the general Python suite, without a dedicated service job. |
| Dashboard build | Node.js `>=22.19`; `npm ci` from the committed lockfile | `ubuntu-latest`, Node.js 22; contract generation and production build | Other Node major versions are not tested. |
| Dashboard browser workflow | Chromium installed by Playwright | Dashboard end-to-end suite on `ubuntu-latest` | Firefox, WebKit, and specific end-user browser versions are not covered. |
| TypeScript SDK | Node.js `>=22` | `ubuntu-latest`, Node.js 22; package tests and packing check | Other Node major versions and operating systems are not covered by CI. |
| PostgreSQL persistence | PostgreSQL 17 in the integration service | Migrations and integration coverage for policy history, impact reviews, batch isolation, and worker behavior | Other PostgreSQL major versions and managed database vendors are not tested. |
| Helm deployment chart | Kubernetes metadata declares `>=1.27.0-0`; CI uses Helm 4.3.2 | Strict chart lint and rendered configuration checks on `ubuntu-latest` | CI does not install the chart into a live Kubernetes cluster or qualify a cloud distribution. |
| Local persistence | SQLite and filesystem policy storage | Python suite on Linux and Windows | These modes are for development or single-process deployment; they are not shared multi-replica storage. |

The Python and JavaScript dependency lockfiles are part of the tested environment. For local development, use the Python version in `.python-version`, install with `uv sync --locked`, and use `npm ci` in the relevant JavaScript package. The dashboard build also requires Node.js 22.19 or later.

## Support status

Until a stable release is published, security fixes target the latest commit on the default branch. Older commits and prerelease artifacts do not have a promised support window. A green CI run establishes only the matrix coverage above; it does not establish customer-workload accuracy, availability SLOs, or production readiness. See [the build plan](../BUILD_PLAN.md) for the remaining release gates.
