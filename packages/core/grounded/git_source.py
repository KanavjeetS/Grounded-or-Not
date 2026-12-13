"""Bounded, read-only ingestion of policy documents from Git repositories."""

from __future__ import annotations

from hashlib import sha256
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tempfile
from typing import Any
from urllib.parse import urlsplit


_SUPPORTED_SUFFIXES = {".txt", ".pdf", ".docx", ".html", ".htm"}
_MAX_DOCUMENTS = 500
_MAX_DOCUMENT_BYTES = 67_108_864
_MAX_TOTAL_BYTES = 536_870_912
_MAX_TREE_BYTES = 33_554_432
_GIT_TIMEOUT_SECONDS = 180
_GIT_LFS_POINTER = b"version https://git-lfs.github.com/spec/v1\n"
_RESERVED_WINDOWS_NAME = re.compile(r"^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?$", re.IGNORECASE)


def download_git_sources(
    repository: str,
    destination: Path,
    *,
    ref: str = "HEAD",
    path_prefix: str = ".",
) -> dict[str, Any]:
    """Fetch a pinned Git ref and stage supported documents without checkout.

    HTTPS credentials are resolved by Git's configured credential helper. Git
    LFS is not smudged; LFS pointer files are rejected instead of being parsed
    as policy documents. Only blobs under the requested path are read.
    """
    _validate_repository(repository)
    normalized_ref = _validate_ref(ref)
    normalized_prefix = _validate_path_prefix(path_prefix)
    git = shutil.which("git")
    if git is None:
        raise RuntimeError("Git is required for repository policy ingestion.")
    if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
        raise ValueError("Git policy staging directory must be empty.")
    destination.mkdir(parents=True, exist_ok=True)
    root = destination.resolve(strict=True)

    environment = os.environ.copy()
    environment["GIT_TERMINAL_PROMPT"] = "0"
    environment["GIT_LFS_SKIP_SMUDGE"] = "1"
    environment["GIT_TRACE"] = "0"
    written: list[Path] = []
    total_size = 0
    try:
        with tempfile.TemporaryDirectory(prefix="grounded-git-policies-") as temporary:
            git_directory = Path(temporary) / "source.git"
            _run_git(git, git_directory, ["init", "--bare", str(git_directory)], environment)
            _run_git(git, git_directory, ["remote", "add", "origin", repository], environment)
            _run_git(
                git, git_directory,
                ["-c", "protocol.version=2", "fetch", "--depth=1", "--filter=blob:none",
                 "--no-tags", "origin", normalized_ref],
                environment,
            )
            commit_bytes = _run_git(
                git, git_directory, ["rev-parse", "--verify", "FETCH_HEAD^{commit}"], environment,
            ).strip()
            commit = commit_bytes.decode("ascii", errors="strict")
            if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit) is None:
                raise RuntimeError("Git returned an invalid commit identity.")

            tree_args = ["ls-tree", "-r", "-z", "--full-tree", commit]
            if normalized_prefix != ".":
                tree_args.extend(["--", normalized_prefix])
            tree = _run_git(
                git, git_directory, tree_args, environment, max_output_bytes=_MAX_TREE_BYTES,
            )
            selected = _selected_blobs(tree, normalized_prefix)
            if not selected:
                raise ValueError("The selected Git path contains no supported policy documents.")
            if len(selected) > _MAX_DOCUMENTS:
                raise ValueError("Git policy source exceeds the 500-document limit.")

            size_input = b"".join(f"{blob_oid}\n".encode("ascii") for _, _, blob_oid in selected)
            size_output = _run_git(
                git, git_directory,
                ["cat-file", "--batch-check=%(objectname) %(objecttype) %(objectsize)"],
                environment, input_bytes=size_input,
            )
            sizes = _parse_blob_sizes(size_output, selected)
            total_size = sum(sizes)
            if any(size <= 0 or size > _MAX_DOCUMENT_BYTES for size in sizes):
                raise ValueError("A Git policy document is empty or exceeds the 64 MiB per-file limit.")
            if total_size > _MAX_TOTAL_BYTES:
                raise ValueError("Git policy sources exceed the 512 MiB total download limit.")

            batch = _run_git(
                git, git_directory, ["cat-file", "--batch"], environment, input_bytes=size_input,
            )
            objects: list[dict[str, Any]] = []
            cursor = 0
            for (document_id, blob_type, blob_oid), expected_size in zip(selected, sizes, strict=True):
                header_end = batch.find(b"\n", cursor)
                if header_end < 0:
                    raise RuntimeError("Git returned a truncated policy object batch.")
                header = batch[cursor:header_end].decode("ascii", errors="strict").split()
                if (len(header) != 3 or header[0] != blob_oid or header[1] != blob_type
                        or header[1] != "blob" or not header[2].isdecimal()
                        or int(header[2]) != expected_size):
                    raise RuntimeError("Git returned an invalid policy object batch.")
                content_start = header_end + 1
                content_end = content_start + expected_size
                if content_end >= len(batch) or batch[content_end:content_end + 1] != b"\n":
                    raise RuntimeError("Git returned a truncated policy object.")
                content = batch[content_start:content_end]
                if content.startswith(_GIT_LFS_POINTER):
                    raise ValueError(
                        f"Git LFS policy document {document_id!r} is a pointer; fetch its content before compiling."
                    )
                target = root.joinpath(*PurePosixPath(document_id).parts)
                if not target.resolve(strict=False).is_relative_to(root):
                    raise ValueError("Git policy path resolves outside the staging directory.")
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as output:
                    output.write(content)
                written.append(target)
                objects.append({
                    "document_id": document_id,
                    "git_blob_oid": blob_oid,
                    "source_sha256": sha256(content).hexdigest(),
                    "size_bytes": expected_size,
                })
                cursor = content_end + 1

            if cursor != len(batch):
                raise RuntimeError("Git returned unexpected trailing policy object data.")
    except (OSError, UnicodeError, subprocess.SubprocessError) as error:
        _remove_written_files(written, root)
        if isinstance(error, subprocess.TimeoutExpired):
            raise RuntimeError("Git policy source operation timed out.") from error
        raise RuntimeError("Unable to read the requested Git policy source.") from error
    except Exception:
        _remove_written_files(written, root)
        raise

    return {
        "type": "git",
        "repository": repository,
        "ref": normalized_ref,
        "commit_sha": commit,
        "path_prefix": normalized_prefix,
        "objects": objects,
    }


def _run_git(
    git: str,
    git_directory: Path,
    arguments: list[str],
    environment: dict[str, str],
    *,
    input_bytes: bytes | None = None,
    max_output_bytes: int | None = None,
) -> bytes:
    command = [git, "-C", str(git_directory), *arguments] if arguments[0] != "init" else [git, *arguments]
    if max_output_bytes is not None:
        try:
            process = subprocess.Popen(
                command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                env=environment,
            )
        except OSError as error:
            raise RuntimeError("Git is required for repository policy ingestion.") from error
        assert process.stdout is not None
        output = bytearray()
        try:
            while chunk := process.stdout.read(1024 * 1024):
                output.extend(chunk)
                if len(output) > max_output_bytes:
                    process.kill()
                    process.wait(timeout=10)
                    raise ValueError("The selected Git policy path contains too many entries.")
            return_code = process.wait(timeout=_GIT_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired as error:
            process.kill()
            process.wait(timeout=10)
            raise RuntimeError("Git policy source operation timed out.") from error
        if return_code != 0:
            raise RuntimeError("Git policy source operation failed.")
        return bytes(output)
    try:
        result = subprocess.run(
            command,
            input=input_bytes,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            env=environment,
            timeout=_GIT_TIMEOUT_SECONDS,
        )
    except FileNotFoundError as error:
        raise RuntimeError("Git is required for repository policy ingestion.") from error
    except subprocess.TimeoutExpired as error:
        raise RuntimeError("Git policy source operation timed out.") from error
    if result.returncode != 0:
        raise RuntimeError("Git policy source operation failed.")
    return result.stdout


def _validate_repository(repository: str) -> None:
    if not isinstance(repository, str) or len(repository) > 2_048:
        raise ValueError("Git repository must be an HTTPS URL or a local file URL.")
    try:
        parsed = urlsplit(repository)
        if parsed.scheme == "https":
            valid = bool(parsed.hostname) and parsed.username is None and parsed.password is None
        elif parsed.scheme == "file":
            valid = parsed.netloc == "" and bool(parsed.path)
        else:
            valid = False
    except ValueError:
        valid = False
    if not valid or parsed.query or parsed.fragment:
        raise ValueError("Git repository must be a credential-free HTTPS URL or local file URL without query or fragment.")


def _validate_ref(ref: str) -> str:
    if not isinstance(ref, str) or not ref or len(ref) > 255 or ref.startswith("-"):
        raise ValueError("Git ref must be a branch, tag, or HEAD.")
    if ref == "HEAD":
        return ref
    git = shutil.which("git")
    if git is None:
        raise RuntimeError("Git is required for repository policy ingestion.")
    try:
        result = subprocess.run(
            [git, "check-ref-format", f"refs/heads/{ref}"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError("Unable to validate the requested Git ref.") from error
    if result.returncode != 0:
        raise ValueError("Git ref must be a valid branch or tag name.")
    return ref


def _validate_path_prefix(path_prefix: str) -> str:
    if not isinstance(path_prefix, str) or not path_prefix or "\\" in path_prefix or "\0" in path_prefix:
        raise ValueError("Git policy path must be a relative repository path using forward slashes.")
    if path_prefix == ".":
        return path_prefix
    candidate = path_prefix.rstrip("/")
    parts = candidate.split("/")
    if (not candidate or candidate.startswith("/") or any(part in {"", ".", ".."} for part in parts)
            or any(":" in part for part in parts)):
        raise ValueError("Git policy path must be a normalized relative repository path.")
    return candidate


def _selected_blobs(tree: bytes, path_prefix: str) -> list[tuple[str, str, str]]:
    selected: list[tuple[str, str, str]] = []
    for record in tree.split(b"\0"):
        if not record:
            continue
        try:
            metadata, raw_path = record.split(b"\t", maxsplit=1)
            mode, object_type, object_id = metadata.decode("ascii").split()
            path = raw_path.decode("utf-8", errors="strict")
        except (UnicodeError, ValueError) as error:
            raise ValueError("Git returned an invalid tree entry.") from error
        if path_prefix != "." and path != path_prefix and not path.startswith(path_prefix + "/"):
            raise ValueError("Git returned a path outside the requested policy path.")
        suffix = PurePosixPath(path).suffix.casefold()
        if suffix not in _SUPPORTED_SUFFIXES:
            continue
        _validate_document_path(path)
        if mode == "120000":
            raise ValueError(f"Git policy path {path!r} is a symbolic link; symbolic links are not followed.")
        if mode not in {"100644", "100755"} or object_type != "blob":
            continue
        if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", object_id) is None:
            raise ValueError("Git returned an invalid blob identity.")
        selected.append((path, object_type, object_id))
    return selected


def _validate_document_path(path: str) -> None:
    parts = PurePosixPath(path).parts
    if (not path or path.startswith("/") or "\\" in path or len(path) > 240
            or any(part in {"", ".", ".."} for part in parts)):
        raise ValueError("Git returned a policy path that cannot be staged safely.")
    for part in parts:
        if (part.endswith((".", " ")) or any(char in part for char in '<>:"|?*')
                or _RESERVED_WINDOWS_NAME.fullmatch(part)):
            raise ValueError("Git returned a policy path that is not portable across supported platforms.")


def _parse_blob_sizes(
    output: bytes,
    selected: list[tuple[str, str, str]],
) -> list[int]:
    lines = output.splitlines()
    if len(lines) != len(selected):
        raise RuntimeError("Git returned an invalid policy object size listing.")
    sizes: list[int] = []
    for line, (_, _, expected_oid) in zip(lines, selected, strict=True):
        try:
            oid, object_type, size_text = line.decode("ascii").split()
            size = int(size_text)
        except (UnicodeError, ValueError) as error:
            raise RuntimeError("Git returned an invalid policy object size.") from error
        if oid != expected_oid or object_type != "blob" or size < 0:
            raise RuntimeError("Git returned an unexpected policy object.")
        sizes.append(size)
    return sizes


def _remove_written_files(paths: list[Path], root: Path) -> None:
    for path in reversed(paths):
        path.unlink(missing_ok=True)
        parent = path.parent
        while parent != root:
            try:
                parent.rmdir()
            except OSError:
                break
            parent = parent.parent
