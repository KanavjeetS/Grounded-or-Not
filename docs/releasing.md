# Releasing the CLI

The repository can attach the installable Python CLI to a GitHub Release. The workflow builds a source distribution and wheel from the tagged source, checks package contents and the installed `grounded interface` contract, creates SHA-256 checksums, attests artifact provenance, verifies the attestations, and uploads the files to the matching GitHub Release.

## License scope

The repository and CLI code use Apache-2.0, declared in `pyproject.toml` and included in the root `LICENSE` file. Optional model artifacts retain their upstream licenses and are not relicensed by this declaration. Review those terms before distributing model weights or enabling an optional model extra in a customer deployment.

## Release steps

1. Update `project.version` in `pyproject.toml`, regenerate `uv.lock` with `uv lock`, and merge the release commit to `main`. The workflow rejects tags outside `main` and waits for successful CI, CodeQL, and secret-scan runs for the tagged commit.
2. Create an annotated Git tag whose name is exactly `v<project.version>` and push it.
3. Create and publish a GitHub Release for that existing tag. Publishing triggers `.github/workflows/release-cli.yml`; a tag/version mismatch or missing license metadata/file stops publication.
4. Confirm the release contains one `.whl`, one `.tar.gz` source distribution, and `SHA256SUMS`. In the download directory, run `sha256sum --check SHA256SUMS`; the workflow verifies provenance against this repository's release workflow and the exact tag ref before upload.

The upload does not overwrite existing release assets. If an upload is interrupted, inspect and remove only the incomplete assets in the GitHub release before rerunning the workflow. This workflow does not publish to PyPI. Container image publishing remains in [the signed image release workflow](../.github/workflows/release-images.yml).
