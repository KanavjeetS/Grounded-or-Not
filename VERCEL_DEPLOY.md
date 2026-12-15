# Vercel preview deployment

The repository-level `vercel.json` builds the dashboard as a static, sample-only walkthrough. It does not deploy the Python API or accept verification requests.

1. Import this repository into Vercel and keep the project root at the repository root.
2. Use the default Node.js build environment. The install command, build command, and output directory are set in `vercel.json`.
3. Deploy the `main` branch for production, or use a preview deployment to review a branch first.

The public build loads the bundled example report and disables text submission. Live verification requires a separately deployed API, persistent tenant storage, authentication, quotas, and a reviewed public-data policy. Do not remove the sample-only build mode until those services are configured.
