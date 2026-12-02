from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import __version__

DEFAULT_RELEASE_BASE_URL = ""
RELEASE_NAMESPACE = "gateway-thin-client-release"
RELEASE_IDENTITY = "gateway-thin-client"
RELEASE_ARTIFACT = "chatgpt-gateway-thin-client"
SEMVER_PATTERN = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$")
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
SOURCE_COMMIT_PATTERN = re.compile(r"^[0-9a-f]{40}$")
MAX_MANIFEST_BYTES = 1024 * 1024
MAX_SIGNATURE_BYTES = 64 * 1024
MAX_ARTIFACT_BYTES = 512 * 1024 * 1024
MAX_UNPACKED_ARTIFACT_BYTES = 1024 * 1024 * 1024
MAX_ARCHIVE_MEMBERS = 10_000
DOWNLOAD_CHUNK_BYTES = 64 * 1024


class UpdateError(RuntimeError):
    pass


def trusted_public_key_path() -> Path:
    return Path(__file__).with_name("release-signing-key.pub")


def _validated_release_url(value: str, *, label: str) -> str:
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        _ = parsed.port
    except ValueError as exc:
        raise UpdateError(f"{label} URL is invalid.") from exc
    if parsed.username is not None or parsed.password is not None:
        raise UpdateError(f"{label} URL must not contain userinfo.")
    if parsed.fragment:
        raise UpdateError(f"{label} URL must not contain fragments.")
    local_http = parsed.scheme == "http" and host in {"localhost", "127.0.0.1"}
    if parsed.scheme != "https" and not local_http:
        raise UpdateError(f"{label} must use HTTPS. HTTP is accepted only for localhost.")
    if not parsed.netloc or host is None:
        raise UpdateError(f"{label} URL must include a host.")
    return value


def _is_local_or_private_host(host: str | None) -> bool:
    if host is None or host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return not ipaddress.ip_address(host).is_global
    except ValueError:
        return False


class SafeReleaseRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req: Request, fp: object, code: int, msg: str, headers: object, newurl: str) -> Request | None:
        _validated_release_url(newurl, label="Redirect")
        original = urlsplit(req.full_url)
        target = urlsplit(newurl)
        if original.scheme == "https" and target.scheme != "https":
            raise UpdateError("HTTPS release redirects must remain HTTPS.")
        if not _is_local_or_private_host(original.hostname) and _is_local_or_private_host(target.hostname):
            raise UpdateError("Public release redirects must not target private or local hosts.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open_release_response(url: str, *, timeout: float) -> object:
    _validated_release_url(url, label="Download")
    request = Request(url, headers={"User-Agent": f"gateway-cli/{__version__}"})
    return build_opener(SafeReleaseRedirectHandler()).open(request, timeout=timeout)


def release_base_url(value: str | None = None) -> str:
    candidate = (value or os.environ.get("GATEWAY_RELEASE_BASE_URL") or DEFAULT_RELEASE_BASE_URL).strip().rstrip("/")
    if not candidate:
        raise UpdateError("No release channel configured; set GATEWAY_RELEASE_BASE_URL explicitly.")
    return _validated_release_url(candidate, label="Release")


def parse_semver(value: str) -> tuple[int, int, int, tuple[str, ...] | None]:
    match = SEMVER_PATTERN.fullmatch(value.strip())
    if match is None:
        raise UpdateError(f"Invalid semantic version: {value!r}")
    prerelease = tuple(match.group(4).split(".")) if match.group(4) else None
    return int(match.group(1)), int(match.group(2)), int(match.group(3)), prerelease


def compare_versions(left: str, right: str) -> int:
    left_major, left_minor, left_patch, left_pre = parse_semver(left)
    right_major, right_minor, right_patch, right_pre = parse_semver(right)
    left_core = (left_major, left_minor, left_patch)
    right_core = (right_major, right_minor, right_patch)
    if left_core < right_core:
        return -1
    if left_core > right_core:
        return 1
    if left_pre is None and right_pre is None:
        return 0
    if left_pre is None:
        return 1
    if right_pre is None:
        return -1
    for left_part, right_part in zip(left_pre, right_pre):
        if left_part == right_part:
            continue
        left_numeric = left_part.isdigit()
        right_numeric = right_part.isdigit()
        if left_numeric and right_numeric:
            return -1 if int(left_part) < int(right_part) else 1
        if left_numeric != right_numeric:
            return -1 if left_numeric else 1
        return -1 if left_part < right_part else 1
    if len(left_pre) == len(right_pre):
        return 0
    return -1 if len(left_pre) < len(right_pre) else 1


def fetch_bytes(url: str, *, timeout: float = 30.0, max_bytes: int = MAX_MANIFEST_BYTES) -> bytes:
    if max_bytes < 1:
        raise UpdateError("Release download byte limit must be positive.")
    result = bytearray()
    try:
        with _open_release_response(url, timeout=timeout) as response:
            while True:
                remaining = max_bytes - len(result)
                chunk = response.read(min(DOWNLOAD_CHUNK_BYTES, remaining + 1))
                if not chunk:
                    break
                if len(chunk) > remaining:
                    raise UpdateError("Release download exceeds the allowed byte limit.")
                result.extend(chunk)
    except (HTTPError, URLError, TimeoutError, OSError):
        raise UpdateError("Unable to download release data.") from None
    return bytes(result)

def verify_release_manifest(
    manifest_bytes: bytes,
    signature_bytes: bytes,
    *,
    public_key_path: Path | None = None,
) -> None:
    ssh_keygen = shutil.which("ssh-keygen")
    if ssh_keygen is None:
        raise UpdateError("ssh-keygen is required to verify thin-client releases.")
    public_key = (public_key_path or trusted_public_key_path()).resolve()
    if not public_key.is_file():
        raise UpdateError(f"Trusted release public key is missing: {public_key}")
    with tempfile.TemporaryDirectory(prefix="gateway-cli-release-verify-") as temporary_directory:
        root = Path(temporary_directory)
        signature_path = root / "release-manifest.json.sig"
        allowed_signers_path = root / "allowed_signers"
        signature_path.write_bytes(signature_bytes)
        key_text = public_key.read_text(encoding="utf-8").strip()
        allowed_signers_path.write_text(f"{RELEASE_IDENTITY} {key_text}\n", encoding="utf-8")
        result = subprocess.run(
            [
                ssh_keygen,
                "-Y",
                "verify",
                "-f",
                str(allowed_signers_path),
                "-I",
                RELEASE_IDENTITY,
                "-n",
                RELEASE_NAMESPACE,
                "-s",
                str(signature_path),
            ],
            input=manifest_bytes,
            capture_output=True,
            check=False,
        )
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise UpdateError(f"Thin-client release signature verification failed: {detail or 'invalid signature'}")


def validate_artifact_entry(entry: object, *, name: str) -> dict[str, object]:
    if not isinstance(entry, dict):
        raise UpdateError(f"Release manifest artifact {name!r} is invalid.")
    url = str(entry.get("url", "")).strip()
    digest = str(entry.get("sha256", "")).strip().lower()
    try:
        size = int(entry.get("size", -1))
    except (TypeError, ValueError) as exc:
        raise UpdateError(f"Release manifest artifact {name!r} has an invalid size.") from exc
    _validated_release_url(url, label=f"Release artifact {name!r}")
    if SHA256_PATTERN.fullmatch(digest) is None:
        raise UpdateError(f"Release artifact {name!r} has an invalid SHA-256 digest.")
    if size < 1:
        raise UpdateError(f"Release artifact {name!r} has an invalid size.")
    if size > MAX_ARTIFACT_BYTES:
        raise UpdateError(f"Release artifact {name!r} exceeds the signed artifact size limit.")
    return {"url": url, "sha256": digest, "size": size}


def parse_release_manifest(manifest_bytes: bytes) -> dict[str, object]:
    try:
        payload = json.loads(manifest_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UpdateError("Release manifest is not valid UTF-8 JSON.") from exc
    if not isinstance(payload, dict):
        raise UpdateError("Release manifest root must be an object.")
    if payload.get("schema_version") != 1:
        raise UpdateError("Unsupported release manifest schema version.")
    if payload.get("artifact") != RELEASE_ARTIFACT:
        raise UpdateError("Release manifest artifact identity does not match gateway-cli.")
    if payload.get("channel") != "stable":
        raise UpdateError("Only the stable thin-client release channel is supported.")
    version = str(payload.get("version", "")).strip()
    parse_semver(version)
    source_commit = str(payload.get("source_commit", "")).strip().lower()
    if SOURCE_COMMIT_PATTERN.fullmatch(source_commit) is None:
        raise UpdateError("Release manifest source_commit must be a full Git SHA-1.")
    minimum_python = str(payload.get("minimum_python", "")).strip()
    if minimum_python != "3.11":
        raise UpdateError("Release manifest minimum_python is unsupported.")
    artifacts = payload.get("artifacts")
    if not isinstance(artifacts, dict):
        raise UpdateError("Release manifest artifacts must be an object.")
    validated_artifacts = {
        "zip": validate_artifact_entry(artifacts.get("zip"), name="zip"),
        "tar_gz": validate_artifact_entry(artifacts.get("tar_gz"), name="tar_gz"),
    }
    return {
        "schema_version": 1,
        "artifact": RELEASE_ARTIFACT,
        "channel": "stable",
        "version": version,
        "source_commit": source_commit,
        "minimum_python": minimum_python,
        "published_at": str(payload.get("published_at", "")).strip(),
        "artifacts": validated_artifacts,
    }


def fetch_verified_release(base_url: str | None = None) -> dict[str, object]:
    base = release_base_url(base_url)
    manifest_bytes = fetch_bytes(urljoin(f"{base}/", "release-manifest.json"), max_bytes=MAX_MANIFEST_BYTES)
    signature_bytes = fetch_bytes(urljoin(f"{base}/", "release-manifest.json.sig"), max_bytes=MAX_SIGNATURE_BYTES)
    verify_release_manifest(manifest_bytes, signature_bytes)
    return parse_release_manifest(manifest_bytes)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download_artifact(entry: dict[str, object], destination: Path) -> None:
    verified = validate_artifact_entry(entry, name="download")
    expected_size = int(verified["size"])
    expected_digest = str(verified["sha256"])
    received = 0
    digest = hashlib.sha256()
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(prefix=f".{destination.name}.", suffix=".part", dir=destination.parent, delete=False) as temporary:
            temporary_path = Path(temporary.name)
            with _open_release_response(str(verified["url"]), timeout=120.0) as response:
                while True:
                    remaining = expected_size - received
                    chunk = response.read(min(DOWNLOAD_CHUNK_BYTES, remaining + 1))
                    if not chunk:
                        break
                    if len(chunk) > remaining:
                        raise UpdateError("Downloaded release artifact size does not match the signed manifest.")
                    temporary.write(chunk)
                    digest.update(chunk)
                    received += len(chunk)
        if received != expected_size:
            raise UpdateError("Downloaded release artifact size does not match the signed manifest.")
        if digest.hexdigest() != expected_digest:
            raise UpdateError("Downloaded release artifact SHA-256 does not match the signed manifest.")
        os.replace(temporary_path, destination)
    except (HTTPError, URLError, TimeoutError, OSError):
        raise UpdateError("Unable to download or stage the release artifact.") from None
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)

def safe_archive_path(root: Path, member_name: str) -> Path:
    if not member_name or member_name.startswith(("/", "\\")):
        raise UpdateError(f"Unsafe archive member: {member_name!r}")
    candidate = (root / member_name).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError as exc:
        raise UpdateError(f"Unsafe archive member: {member_name!r}") from exc
    return candidate


def extract_zip(path: Path, destination: Path) -> None:
    with zipfile.ZipFile(path) as archive:
        total_unpacked = 0
        members = archive.infolist()
        if len(members) > MAX_ARCHIVE_MEMBERS:
            raise UpdateError("Release archive exceeds the allowed member count limit.")
        for info in members:
            safe_archive_path(destination, info.filename)
            mode = (info.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(mode):
                raise UpdateError(f"Symlinks are not allowed in release archives: {info.filename}")
            if info.file_size < 0 or info.file_size > MAX_UNPACKED_ARTIFACT_BYTES - total_unpacked:
                raise UpdateError("Release archive exceeds the allowed unpacked size limit.")
            total_unpacked += info.file_size
        archive.extractall(destination)


def extract_tar(path: Path, destination: Path) -> None:
    with tarfile.open(path, "r:gz") as archive:
        total_unpacked = 0
        for member_count, member in enumerate(archive, start=1):
            if member_count > MAX_ARCHIVE_MEMBERS:
                raise UpdateError("Release archive exceeds the allowed member count limit.")
            safe_archive_path(destination, member.name)
            if not member.isfile() and not member.isdir():
                raise UpdateError(f"Unsupported special entry in release archive: {member.name}")
            if member.size < 0 or member.size > MAX_UNPACKED_ARTIFACT_BYTES - total_unpacked:
                raise UpdateError("Release archive exceeds the allowed unpacked size limit.")
            total_unpacked += member.size
        if hasattr(tarfile, "data_filter"):
            archive.extractall(destination, filter="data")
        else:
            archive.extractall(destination)


def managed_install_paths() -> tuple[Path, Path]:
    install_root = os.environ.get("GATEWAY_CLIENT_INSTALL_ROOT", "").strip()
    bin_dir = os.environ.get("GATEWAY_CLIENT_BIN_DIR", "").strip()
    if not install_root or not bin_dir:
        raise UpdateError(
            "This gateway-cli installation is not managed by the public installer. Run the current bootstrap installer once before using self-update."
        )
    return Path(install_root).expanduser().resolve(), Path(bin_dir).expanduser().resolve()


def invoke_bundle_installer(bundle_root: Path, *, install_root: Path, bin_dir: Path, skip_browser: bool) -> None:
    environment = os.environ.copy()
    if os.name == "nt":
        installer = bundle_root / "install.ps1"
        powershell = shutil.which("powershell.exe") or shutil.which("pwsh.exe") or shutil.which("pwsh")
        if powershell is None:
            raise UpdateError("PowerShell is required to install the thin-client update.")
        command = [
            powershell,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(installer),
            "-Action",
            "Update",
            "-InstallRoot",
            str(install_root),
            "-BinDir",
            str(bin_dir),
        ]
        if skip_browser:
            command.append("-SkipBrowser")
    else:
        installer = bundle_root / "install.sh"
        command = [
            "sh",
            str(installer),
            "update",
            "--install-root",
            str(install_root),
            "--bin-dir",
            str(bin_dir),
        ]
        if skip_browser:
            command.append("--skip-browser")
    if not installer.is_file():
        raise UpdateError(f"Release installer is missing: {installer}")
    result = subprocess.run(command, env=environment, check=False)
    if result.returncode != 0:
        raise UpdateError(f"Release installer failed with exit code {result.returncode}.")


def update_client(*, base_url: str | None = None, check_only: bool = False, force: bool = False, skip_browser: bool = False) -> int:
    release = fetch_verified_release(base_url)
    latest = str(release["version"])
    comparison = compare_versions(__version__, latest)
    update_available = comparison < 0
    if check_only:
        print(
            json.dumps(
                {
                    "current_version": __version__,
                    "latest_version": latest,
                    "update_available": update_available,
                    "channel": "stable",
                },
                indent=2,
                sort_keys=True,
            )
        )
        return 0
    if comparison > 0 and not force:
        raise UpdateError(
            f"Installed gateway-cli {__version__} is newer than published stable {latest}; use --force only for an intentional downgrade."
        )
    if comparison == 0 and not force:
        print(f"gateway-cli {__version__} is already the latest stable release.")
        return 0
    install_root, bin_dir = managed_install_paths()
    with _rollback_lock(install_root):
        journal_path = install_root / ".rollback-pending.json"
        if journal_path.exists() or journal_path.is_symlink():
            raise UpdateError("A pending rollback must be recovered before updating gateway-cli.")
        artifact_key = "zip" if os.name == "nt" else "tar_gz"
        artifact = release["artifacts"][artifact_key]
        suffix = ".zip" if artifact_key == "zip" else ".tar.gz"
        with tempfile.TemporaryDirectory(prefix="gateway-cli-update-") as temporary_directory:
            root = Path(temporary_directory)
            archive_path = root / f"release{suffix}"
            extracted = root / "extracted"
            extracted.mkdir()
            download_artifact(artifact, archive_path)
            if artifact_key == "zip":
                extract_zip(archive_path, extracted)
            else:
                extract_tar(archive_path, extracted)
            bundles = [path for path in extracted.iterdir() if path.is_dir()]
            if len(bundles) != 1:
                raise UpdateError("Release archive must contain exactly one top-level bundle directory.")
            invoke_bundle_installer(
                bundles[0],
                install_root=install_root,
                bin_dir=bin_dir,
                skip_browser=skip_browser,
            )
    print(f"Updated gateway-cli {__version__} -> {latest}.")
    print("Any already-running gateway-cli process continues using its previous runtime until restarted.")
    return 0


def _sync_install_directory(root: Path) -> None:
    if os.name == "nt":
        return
    fd = os.open(root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write_pointer(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=path.parent,
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            temporary.write(f"{value}\n")
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(temporary_path, path)
        _sync_install_directory(path.parent)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


@contextmanager
def _rollback_lock(install_root: Path) -> Iterator[None]:
    lock_path = install_root / ".rollback.lock"
    if lock_path.is_symlink():
        raise UpdateError("Rollback lock must not be a symbolic link.")
    with lock_path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise UpdateError("Thin-client rollback is already in progress.") from exc
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise UpdateError("Thin-client rollback is already in progress.") from exc
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _read_rollback_version(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise UpdateError("Managed thin-client version pointer is missing or unsafe.")
    version = path.read_text(encoding="utf-8").strip()
    parse_semver(version)
    if "/" in version or "\\" in version:
        raise UpdateError("Managed thin-client version pointer contains a path separator.")
    return version


def _verify_rollback_runtime(install_root: Path, version: str) -> None:
    release = install_root / "releases" / version
    relative_executable = "Scripts/gateway-cli.exe" if os.name == "nt" else "bin/gateway-cli"
    executable = release / "venv" / relative_executable
    if not executable.is_file() or executable.is_symlink():
        raise UpdateError(f"Previous thin-client runtime is incomplete: {release}")


def _read_rollback_journal(path: Path) -> tuple[str, str]:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 4096:
        raise UpdateError("Pending thin-client rollback journal is missing or unsafe.")
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise UpdateError("Pending thin-client rollback journal is invalid.") from exc
    if (
        not isinstance(record, dict)
        or set(record) != {"schema_version", "from", "to"}
        or type(record["schema_version"]) is not int
        or record["schema_version"] != 1
        or not isinstance(record["from"], str)
        or not isinstance(record["to"], str)
    ):
        raise UpdateError("Pending thin-client rollback journal has an unsupported schema.")
    source, target = record["from"], record["to"]
    if source == target:
        raise UpdateError("Pending thin-client rollback journal has no distinct target.")
    for version in (source, target):
        parse_semver(version)
        if "/" in version or "\\" in version:
            raise UpdateError("Pending thin-client rollback journal contains unsafe versions.")
    return source, target


def _complete_rollback(install_root: Path, source: str, target: str) -> None:
    current_path = install_root / "current"
    previous_path = install_root / "previous"
    current = _read_rollback_version(current_path)
    previous = _read_rollback_version(previous_path)
    if current not in {source, target} or previous not in {source, target}:
        raise UpdateError("Managed thin-client pointers conflict with the pending rollback.")
    _verify_rollback_runtime(install_root, target)
    if previous != source:
        atomic_write_pointer(previous_path, source)
    if current != target:
        atomic_write_pointer(current_path, target)
    if _read_rollback_version(current_path) != target or _read_rollback_version(previous_path) != source:
        raise UpdateError("Unable to verify the completed thin-client rollback.")


def rollback_client() -> int:
    install_root, _ = managed_install_paths()
    with _rollback_lock(install_root):
        journal_path = install_root / ".rollback-pending.json"
        if journal_path.exists() or journal_path.is_symlink():
            source, target = _read_rollback_journal(journal_path)
            _complete_rollback(install_root, source, target)
            journal_path.unlink()
            _sync_install_directory(install_root)
            print(f"Recovered interrupted gateway-cli rollback {source} -> {target}.")
            return 0
        current_path = install_root / "current"
        previous_path = install_root / "previous"
        if not current_path.is_file() or not previous_path.is_file():
            raise UpdateError("No managed previous thin-client release is available for rollback.")
        current = _read_rollback_version(current_path)
        previous = _read_rollback_version(previous_path)
        if current == previous:
            raise UpdateError("No distinct previous thin-client release is available for rollback.")
        _verify_rollback_runtime(install_root, previous)
        atomic_write_pointer(
            journal_path,
            json.dumps({"schema_version": 1, "from": current, "to": previous}, separators=(",", ":")),
        )
        _complete_rollback(install_root, current, previous)
        journal_path.unlink()
        _sync_install_directory(install_root)
    print(f"Rolled back gateway-cli {current} -> {previous}.")
    print("Any already-running gateway-cli process continues using its current runtime until restarted.")
    return 0
