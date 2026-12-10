from pathlib import Path

import pytest

from grounded.atomic_io import create_new_file_atomic, replace_file_atomic


def test_create_new_file_atomically_writes_content(tmp_path: Path) -> None:
    output = tmp_path / "publication.json"

    create_new_file_atomic(output, b'{"status":"published"}\n')

    assert output.read_bytes() == b'{"status":"published"}\n'
    assert list(tmp_path.iterdir()) == [output]


def test_create_new_file_preserves_existing_content(tmp_path: Path) -> None:
    output = tmp_path / "publication.json"
    output.write_bytes(b"existing")

    with pytest.raises(FileExistsError):
        create_new_file_atomic(output, b"replacement")

    assert output.read_bytes() == b"existing"
    assert list(tmp_path.iterdir()) == [output]


def test_replace_file_atomically_updates_derived_cache(tmp_path: Path) -> None:
    output = tmp_path / "current.json"
    output.write_bytes(b"old")

    replace_file_atomic(output, b"new complete content")

    assert output.read_bytes() == b"new complete content"
    assert list(tmp_path.iterdir()) == [output]
