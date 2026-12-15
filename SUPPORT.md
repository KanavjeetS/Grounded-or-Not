# Support

Grounded or Not is pre-1.0 software. Community support is handled through [GitHub Issues](https://github.com/KanavjeetS/Grounded-or-Not/issues); response times are not guaranteed. Maintainers do not provide a production on-call or incident-response service for self-hosted deployments. Operators must configure their own monitoring, alert routing, and incident ownership.

## Report a bug or ask for help

Open a GitHub issue; use the bug report form for regressions. Include the project version or commit, affected component, operating system and runtime versions, the command or request shape, steps to reproduce, and expected versus observed behavior. Use synthetic inputs when possible. Redact access tokens, internal hostnames, and other secrets from logs.

Do not attach customer answers, private policies, personal information, database dumps, credentials, or production reports to public issues. If an issue needs sensitive material to reproduce, describe the issue without that material and wait for a private channel agreed with the maintainers.

For feature requests, describe the use case, affected workflow, and the expected outcome. Review the [README](README.md), [compatibility matrix](docs/compatibility.md), and [build plan](BUILD_PLAN.md) first so the report can reference current behavior and known limits.

## Security issues

Do not report vulnerabilities in a public issue. Use the private GitHub vulnerability reporting flow described in [SECURITY.md](SECURITY.md).

## Support scope

Until a stable release is published, only the latest commit on the default branch is the supported development line. There is no published response-time or remediation SLA. A green CI run does not qualify this early verifier for production use; follow the release gates in the build plan.
