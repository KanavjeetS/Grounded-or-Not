# Releasing the CLI

The repository can attach the installable Python CLI to a GitHub Release. The workflow builds a source distribution and wheel from the tagged source, checks package contents and the installed `grounded interface` contract, creates SHA-256 checksums, attests artifact provenance, verifies the attestations, and uploads the files to the matching GitHub Release.

## Before the first release

The project license is intentionally undecided. Before creating a release, choose and record the license in `pyproject.toml`, add its text as a root `LICENSE` file, and confirm the license choices for the code and optional model artifacts. The workflow fails closed until both the package license expression and license text file exist.

## Release steps

1. Update `project.version` in `pyproject.toml`, regenerate `uv.lock` with `uv lock`, and merge the release commit to `main`. The workflow rejects tags outside `main` and waits for successful CI, CodeQL, and secret-scan runs for the tagged commit.
2. Create an annotated Git tag whose name is exactly `v<project.version>` and push it.
3. Create and publish a GitHub Release for that existing tag. Publishing triggers `.github/workflows/release-cli.yml`; a tag/version mismatch or missing license stops publication.
4. Confirm the release contains one `.whl`, one `.tar.gz` source distribution, and `SHA256SUMS`. In the download directory, run `sha256sum --check SHA256SUMS`; the workflow verifies provenance against this repository's release workflow and the exact tag ref before upload.

The upload does not overwrite existing release assets. If an upload is interrupted, inspect and remove only the incomplete assets in the GitHub release before rerunning the workflow. This workflow does not publish to PyPI. Container image publishing remains in [the signed image release workflow](../.github/workflows/release-images.yml).
