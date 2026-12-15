# Releasing the CLI

The repository can attach the installable Python CLI to a GitHub Release. The workflow builds a source distribution and wheel from the tagged source, checks package contents and the installed `grounded interface` contract, creates SHA-256 checksums, attests artifact provenance, verifies the attestations, and uploads the files to the matching GitHub Release. CLI assets and API/dashboard images are published only when the tag matches the project version, its commit is reachable from `main`, and push-triggered CI, CodeQL, and secret scanning have succeeded for that exact commit. Review the [compatibility matrix](compatibility.md) before selecting release and deployment targets.

## License scope

The repository and CLI code use Apache-2.0, declared in `pyproject.toml` and included in the root `LICENSE` file. Optional model artifacts retain their upstream licenses and are not relicensed by this declaration. Review those terms before distributing model weights or enabling an optional model extra in a customer deployment.

## Release steps

1. Update `project.version` in `pyproject.toml`, regenerate `uv.lock` with `uv lock`, and merge the release commit to `main`. The workflow rejects tags outside `main` and waits for successful CI, CodeQL, and secret-scan runs for the tagged commit.
2. Create an annotated Git tag whose name is exactly `v<project.version>` and push it.
3. Create and publish a GitHub Release for that existing tag. Publishing triggers `.github/workflows/release-cli.yml` and `.github/workflows/release-images.yml`. A tag/version mismatch, commit outside `main`, unsuccessful or missing CI/security run, or missing license metadata/file stops publication. The workflows wait up to 15 minutes for required checks to finish.
4. Confirm the release contains one `.whl`, one `.tar.gz` source distribution, and `SHA256SUMS`. In the download directory, run `sha256sum --check SHA256SUMS`; the workflow verifies provenance against this repository's release workflow and the exact tag ref before upload.

The upload does not overwrite existing release assets. If an upload is interrupted, inspect and remove only the incomplete assets in the GitHub release before rerunning the workflow. This workflow does not publish to PyPI. The signed image release workflow publishes API and dashboard images to GHCR with SBOM/provenance and Cosign signatures after the same source and check gates pass; review registry permissions and verify the release artifacts before production use.
