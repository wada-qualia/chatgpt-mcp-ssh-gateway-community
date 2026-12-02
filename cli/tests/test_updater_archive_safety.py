import io
import tarfile
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Self

import pytest
from gateway_cli import updater


class FakeArchive:
    def __init__(self, members: list[object]) -> None:
        self.members = members
        self.extracted = False
        self.filter_mode: str | None = None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def infolist(self) -> list[object]:
        return self.members

    def getmembers(self) -> list[object]:
        return self.members

    def __iter__(self) -> Iterator[object]:
        return iter(self.members)

    def extractall(self, _destination: Path, *, filter: str | None = None) -> None:
        self.extracted = True
        self.filter_mode = filter


def test_zip_rejects_member_count_over_limit_before_extraction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    limit = getattr(updater, "MAX_ARCHIVE_MEMBERS", 10_000)
    archive = FakeArchive([zipfile.ZipInfo("bundle/empty.txt")] * (limit + 1))
    monkeypatch.setattr(updater.zipfile, "ZipFile", lambda _path: archive)

    with pytest.raises(updater.UpdateError, match="member count limit"):
        updater.extract_zip(tmp_path / "archive.zip", tmp_path / "unpacked")

    assert archive.extracted is False


def test_tar_rejects_member_count_over_limit_before_extraction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    limit = getattr(updater, "MAX_ARCHIVE_MEMBERS", 10_000)
    archive = FakeArchive([tarfile.TarInfo("bundle/empty.txt")] * (limit + 1))
    monkeypatch.setattr(updater.tarfile, "open", lambda *_args: archive)

    with pytest.raises(updater.UpdateError, match="member count limit"):
        updater.extract_tar(tmp_path / "archive.tar.gz", tmp_path / "unpacked")

    assert archive.extracted is False


def test_zip_rejects_declared_unpacked_size_over_limit_before_extraction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    info = zipfile.ZipInfo("bundle/huge.bin")
    info.file_size = getattr(updater, "MAX_UNPACKED_ARTIFACT_BYTES", 1024 * 1024 * 1024) + 1
    archive = FakeArchive([info])
    monkeypatch.setattr(updater.zipfile, "ZipFile", lambda _path: archive)

    with pytest.raises(updater.UpdateError, match="unpacked size limit"):
        updater.extract_zip(tmp_path / "archive.zip", tmp_path / "unpacked")

    assert archive.extracted is False


def test_tar_rejects_declared_unpacked_size_over_limit_before_extraction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    info = tarfile.TarInfo("bundle/huge.bin")
    info.size = getattr(updater, "MAX_UNPACKED_ARTIFACT_BYTES", 1024 * 1024 * 1024) + 1
    archive = FakeArchive([info])
    monkeypatch.setattr(updater.tarfile, "open", lambda *_args: archive)

    with pytest.raises(updater.UpdateError, match="unpacked size limit"):
        updater.extract_tar(tmp_path / "archive.tar.gz", tmp_path / "unpacked")

    assert archive.extracted is False


def test_tar_rejects_fifo_special_member_before_extraction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    info = tarfile.TarInfo("bundle/pipe")
    info.type = tarfile.FIFOTYPE
    archive = FakeArchive([info])
    monkeypatch.setattr(updater.tarfile, "open", lambda *_args: archive)

    with pytest.raises(updater.UpdateError, match="unsupported|special|Links"):
        updater.extract_tar(tmp_path / "archive.tar.gz", tmp_path / "unpacked")

    assert archive.extracted is False


def test_real_zip_extraction_accepts_regular_files_and_directories(tmp_path: Path) -> None:
    archive_path = tmp_path / "bundle.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("bundle/", b"")
        archive.writestr("bundle/client.py", b"version = 1\n")

    target = tmp_path / "extracted"
    target.mkdir()
    updater.extract_zip(archive_path, target)

    assert (target / "bundle" / "client.py").read_bytes() == b"version = 1\n"


def test_real_tar_extraction_accepts_regular_files_and_directories(tmp_path: Path) -> None:
    archive_path = tmp_path / "bundle.tar.gz"
    payload = b"version = 1\n"
    with tarfile.open(archive_path, "w:gz") as archive:
        directory = tarfile.TarInfo("bundle")
        directory.type = tarfile.DIRTYPE
        directory.mode = 0o755
        archive.addfile(directory)
        info = tarfile.TarInfo("bundle/client.py")
        info.size = len(payload)
        info.mode = 0o644
        archive.addfile(info, io.BytesIO(payload))

    target = tmp_path / "extracted"
    target.mkdir()
    updater.extract_tar(archive_path, target)

    assert (target / "bundle" / "client.py").read_bytes() == payload


def test_tar_extract_uses_safe_data_filter_when_available(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    info = tarfile.TarInfo("bundle")
    info.type = tarfile.DIRTYPE
    archive = FakeArchive([info])
    monkeypatch.setattr(updater.tarfile, "open", lambda *_args: archive)

    updater.extract_tar(tmp_path / "archive.tar.gz", tmp_path / "unpacked")

    assert archive.extracted is True
    assert archive.filter_mode == ("data" if hasattr(tarfile, "data_filter") else None)
