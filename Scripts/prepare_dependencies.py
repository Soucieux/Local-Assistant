#!/usr/bin/env python3
"""Fetch exact source revisions on a connected staging Mac."""

from __future__ import annotations

import json
import pathlib
import shutil
import string
import subprocess
import sys
import tarfile
import tempfile
import urllib.parse
import urllib.request


ARCHIVE_SOCKET_TIMEOUT_SECONDS = 120
REVISION_MARKER_NAME = ".local-assistant-revision"
SQLITE_VEC_SOURCE_DATE = "pinned archive"


def checkout(repository: str, revision: str, destination: pathlib.Path) -> None:
    """Create or reuse one immutable dependency source archive.

    Args:
        repository: HTTPS address of the dependency's GitHub repository.
        revision: Pinned commit revision.
        destination: Vendor directory that holds the dependency.

    Raises:
        RuntimeError: When the directory already holds another revision or
            content this script did not create.
    """
    revision_file = destination / REVISION_MARKER_NAME
    if destination.exists() and (destination / ".git").exists():
        try:
            actual = subprocess.check_output(
                ["git", "rev-parse", "HEAD"],
                cwd=destination,
                text=True,
                stderr=subprocess.DEVNULL,
            ).strip()
        except subprocess.CalledProcessError:
            shutil.rmtree(destination)
        else:
            if actual == revision:
                revision_file.write_text(revision + "\n")
                return
            raise RuntimeError(f"Refusing to overwrite dependency checkout at revision {actual}: {destination}")
    if destination.exists():
        if revision_file.exists() and revision_file.read_text().strip() == revision:
            return
        raise RuntimeError(f"Refusing to overwrite non-managed directory: {destination}")
    download_archive(repository, revision, destination)


def download_archive(repository: str, revision: str, destination: pathlib.Path) -> None:
    """Download and safely unpack an immutable GitHub commit archive.

    Args:
        repository: HTTPS address of the dependency's GitHub repository.
        revision: Pinned commit revision.
        destination: Vendor directory to create.

    Raises:
        RuntimeError: When the repository is not on GitHub over HTTPS or the
            archive has an unexpected or unsafe layout.
    """
    parsed = urllib.parse.urlparse(repository)
    if parsed.scheme != "https" or parsed.netloc != "github.com":
        raise RuntimeError(f"Archive fallback only supports GitHub HTTPS repositories: {repository}")
    repository_path = parsed.path.removesuffix(".git").strip("/")
    if len(repository_path.split("/")) != 2:
        raise RuntimeError(f"Unexpected GitHub repository path: {repository}")
    archive_url = f"https://codeload.github.com/{repository_path}/tar.gz/{revision}"
    request = urllib.request.Request(
        archive_url,
        headers={"User-Agent": "LocalAssistant-Offline-Staging/1"},
    )
    with tempfile.TemporaryDirectory(prefix="local-assistant-dependency-") as temporary:
        temporary_path = pathlib.Path(temporary)
        archive_path = temporary_path / "source.tar.gz"
        with urllib.request.urlopen(
            request,
            timeout=ARCHIVE_SOCKET_TIMEOUT_SECONDS,
        ) as response, archive_path.open("wb") as output:
            shutil.copyfileobj(response, output)
        extraction_root = temporary_path / "source"
        extraction_root.mkdir()
        with tarfile.open(archive_path, mode="r:gz") as archive:
            safe_extract(archive, extraction_root)
        extracted = [path for path in extraction_root.iterdir() if path.is_dir()]
        if len(extracted) != 1:
            raise RuntimeError(f"Unexpected archive layout for {repository}")
        shutil.move(str(extracted[0]), destination)
    (destination / REVISION_MARKER_NAME).write_text(revision + "\n")


def safe_extract(archive: tarfile.TarFile, destination: pathlib.Path) -> None:
    """Extract a trusted-source archive while preventing path traversal.

    Args:
        archive: Open commit archive.
        destination: Empty directory that receives the archive's content.

    Raises:
        RuntimeError: When a member would be written outside the destination.
    """
    destination_resolved = destination.resolve()
    for member in archive.getmembers():
        member_path = (destination / member.name).resolve()
        if destination_resolved not in member_path.parents and member_path != destination_resolved:
            raise RuntimeError(f"Unsafe archive path: {member.name}")
    try:
        archive.extractall(destination, filter="data")
    except TypeError:
        validate_legacy_tar_members(archive)
        archive.extractall(destination)


def validate_legacy_tar_members(archive: tarfile.TarFile) -> None:
    """Validate paths and link targets before extraction on older Python versions.

    Args:
        archive: Open commit archive whose members have not been extracted.

    Raises:
        RuntimeError: When a member is a device or FIFO, or a path or link
            target leaves the archive root.
    """
    for member in archive.getmembers():
        member_path = pathlib.PurePosixPath(member.name)
        validated_archive_path(member_path, member.name)
        if member.isdev() or member.isfifo():
            raise RuntimeError(f"Unsafe archive member type: {member.name}")
        if member.issym():
            validated_archive_path(member_path.parent / member.linkname, member.name)
        elif member.islnk():
            validated_archive_path(pathlib.PurePosixPath(member.linkname), member.name)


def validated_archive_path(path: pathlib.PurePosixPath, member_name: str) -> None:
    """Reject absolute paths and any parent traversal that leaves the archive root.

    Args:
        path: Member path or resolved link target to check.
        member_name: Archive member named in the error.

    Raises:
        RuntimeError: When the path is absolute or climbs above the root.
    """
    if path.is_absolute():
        raise RuntimeError(f"Unsafe archive path: {member_name}")
    depth = 0
    for component in path.parts:
        if component in ("", "."):
            continue
        if component == "..":
            depth -= 1
            if depth < 0:
                raise RuntimeError(f"Unsafe archive path: {member_name}")
        else:
            depth += 1


def write_sqlite_vec_header(source: pathlib.Path, revision: str, destination: pathlib.Path) -> None:
    """Fill in the version header that sqlite-vec ships only as a template.

    Upstream's Makefile takes the date and commit from a Git checkout. A pinned archive has none,
    so the pinned revision and a fixed label stand in, and every Mac writes the same header.

    Args:
        source: Vendored sqlite-vec directory holding ``VERSION`` and ``sqlite-vec.h.tmpl``.
        revision: Pinned commit revision.
        destination: Header file to write.

    Raises:
        KeyError: When the template names a value this script does not supply.
    """
    version = (source / "VERSION").read_text().strip()
    major, minor, patch = version.split("-", 1)[0].split(".")
    template = string.Template((source / "sqlite-vec.h.tmpl").read_text())
    destination.write_text(
        template.substitute(
            VERSION=version,
            DATE=SQLITE_VEC_SOURCE_DATE,
            SOURCE=revision,
            VERSION_MAJOR=major,
            VERSION_MINOR=minor,
            VERSION_PATCH=patch,
        )
    )


def main() -> int:
    """Fetch dependency pins and generate the sqlite-vec amalgamation and header.

    Returns:
        Zero once every dependency is present, patched, and generated.
    """
    project = pathlib.Path(__file__).resolve().parents[1]
    manifest = json.loads((project / "Config" / "DependencyPins.json").read_text())
    vendor = project / "Vendor"
    vendor.mkdir(parents=True, exist_ok=True)
    directory_names = {
        "llama.cpp": "llama.cpp",
        "WhisperKit": "WhisperKit",
        "ZIPFoundation": "ZIPFoundation",
        "sqlite-vec": "sqlite-vec-source",
    }
    for name, dependency in manifest["dependencies"].items():
        checkout(
            dependency["repository"],
            dependency["revision"],
            vendor / directory_names[name],
        )

    # A refreshed checkout restores upstream sources, so the offline patches that keep
    # vendored code off the network are re-applied and verified on every run.
    subprocess.check_call(
        [sys.executable, str(pathlib.Path(__file__).resolve().parent / "apply_offline_patches.py")]
    )

    sqlite_source = vendor / "sqlite-vec-source"
    generated = subprocess.check_output(
        [sys.executable, str(sqlite_source / "scripts" / "amalgamate.py"), str(sqlite_source / "sqlite-vec.c")]
    )
    destination = project / "LocalAssistant" / "VendorBridge" / "sqlite-vec.c"
    destination.write_bytes(generated)
    shutil.copystat(sqlite_source / "sqlite-vec.c", destination)
    write_sqlite_vec_header(
        sqlite_source,
        manifest["dependencies"]["sqlite-vec"]["revision"],
        destination.with_suffix(".h"),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
