"""Build the apt repository from the GitHub releases of the source repositories.

The script reads the sources file, takes the .deb assets of each release, verifies them against
the SHA256SUMS asset, and writes the pool, the indexes, the apt source, a manifest and an index page into a folder.
sign_repo.py signs the result.

Usage:
    build_repo.py --sources sources.txt --out DIR [--apt-source FILE] [--releases-dir DIR]

Without --releases-dir, the script lists the releases with `gh api` (set GH_TOKEN).
With --releases-dir, it reads each listing from DIR/<owner>/<repo>.json, in the format of the
GitHub API. The asset URLs can then be file:// URLs.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

SUITE: str = "stable"
COMPONENT: str = "main"
ARCHITECTURES: tuple[str, ...] = ("amd64", "all")
ORIGIN: str = "npstash"
SITE_URL: str = "https://npstash.github.io/apt"
APT_SOURCE_NAME: str = "npstash.sources"
APT_SOURCE: Path = Path(__file__).resolve().parent.parent / APT_SOURCE_NAME
INSTALL_COMMAND: str = f"sudo curl -fsSL -o /etc/apt/sources.list.d/{APT_SOURCE_NAME} {SITE_URL}/{APT_SOURCE_NAME}"
MANIFEST_NAME: str = "manifest.txt"
CHECKSUMS_ASSET: str = "SHA256SUMS"

REPO_PATTERN: re.Pattern[str] = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
PACKAGE_PATTERN: re.Pattern[str] = re.compile(r"[a-z0-9][a-z0-9.+-]+")
# A Debian version without an epoch: the file name of a .deb has no epoch.
VERSION_PATTERN: re.Pattern[str] = re.compile(r"[0-9][A-Za-z0-9.+~-]*")


class BuildError(Exception):
    """A problem that stops the build, e.g. a bad sources file or a failed download."""


@dataclass(frozen=True)
class Source:
    repo: str
    package: str


@dataclass(frozen=True)
class Asset:
    name: str
    url: str


@dataclass(frozen=True)
class Release:
    tag: str
    draft: bool
    prerelease: bool
    assets: tuple[Asset, ...]


@dataclass(frozen=True)
class PoolEntry:
    package: str
    version: str
    path: str
    sha256: str


class ReleaseSource(ABC):
    """Gives the releases of a repository and the content of their assets."""

    @abstractmethod
    def releases(self, repo: str) -> list[Release]:
        """Return all releases of the repository `owner/name`."""

    def read(self, url: str) -> bytes:
        """Return the content of an asset. A failure stops the build."""
        try:
            with urllib.request.urlopen(url, timeout=120) as response:
                data: bytes = response.read()
                return data
        except OSError as error:
            raise BuildError(f"cannot download {url}: {error}") from error


class GitHubReleaseSource(ReleaseSource):
    """Lists the releases with the GitHub CLI. The CLI reads the token from GH_TOKEN."""

    def __init__(self, gh: str = "gh") -> None:
        self._gh: str = gh

    def releases(self, repo: str) -> list[Release]:
        command: list[str] = [
            self._gh, "api", "--paginate", f"repos/{repo}/releases?per_page=100", "--jq", ".[]",
        ]
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        if result.returncode != 0:
            raise BuildError(f"cannot list the releases of {repo}: {result.stderr.strip()}")
        # The filter `.[]` writes each release as one JSON object on one line.
        return [parse_release(json.loads(line)) for line in result.stdout.splitlines() if line.strip()]


class DirectoryReleaseSource(ReleaseSource):
    """Reads each release listing from <folder>/<owner>/<repo>.json. A missing file is no release."""

    def __init__(self, folder: Path) -> None:
        self._folder: Path = folder

    def releases(self, repo: str) -> list[Release]:
        listing: Path = self._folder / f"{repo}.json"
        if not listing.is_file():
            return []
        data: object = json.loads(listing.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            raise BuildError(f"{listing}: the listing is not a JSON array")
        return [parse_release(item) for item in data]


def _field(obj: dict[str, object], key: str, kind: type[str] | type[bool]) -> str | bool:
    value: object = obj.get(key)
    if not isinstance(value, kind):
        raise BuildError(f"release field {key!r} has no value of the type {kind.__name__}")
    return value


def parse_release(obj: object) -> Release:
    """Make a release from one object of the GitHub API."""
    if not isinstance(obj, dict):
        raise BuildError("a release is not a JSON object")
    release: dict[str, object] = {str(key): value for key, value in obj.items()}
    raw_assets: object = release.get("assets", [])
    if not isinstance(raw_assets, list):
        raise BuildError("release field 'assets' is not a list")
    assets: list[Asset] = []
    for raw in raw_assets:
        if not isinstance(raw, dict):
            raise BuildError("a release asset is not a JSON object")
        asset: dict[str, object] = {str(key): value for key, value in raw.items()}
        assets.append(Asset(name=str(_field(asset, "name", str)), url=str(_field(asset, "browser_download_url", str))))
    return Release(
        tag=str(_field(release, "tag_name", str)),
        draft=bool(_field(release, "draft", bool)),
        prerelease=bool(_field(release, "prerelease", bool)),
        assets=tuple(assets),
    )


def read_sources(path: Path) -> list[Source]:
    """Read the lines `<owner/repo> <package>`. Ignore empty lines and lines that start with #."""
    sources: list[Source] = []
    packages: set[str] = set()
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        text: str = line.strip()
        if not text or text.startswith("#"):
            continue
        parts: list[str] = text.split()
        if len(parts) != 2 or not REPO_PATTERN.fullmatch(parts[0]) or not PACKAGE_PATTERN.fullmatch(parts[1]):
            raise BuildError(f"{path}:{number}: write `<owner/repo> <package>`")
        if parts[1] in packages:
            raise BuildError(f"{path}:{number}: the package {parts[1]} has two sources")
        packages.add(parts[1])
        sources.append(Source(repo=parts[0], package=parts[1]))
    return sources


def parse_checksums(text: str) -> dict[str, str]:
    """Read the lines `<sha256>  <file>` of a SHA256SUMS file. A '*' before the name is binary mode."""
    sums: dict[str, str] = {}
    for line in text.splitlines():
        parts: list[str] = line.split(maxsplit=1)
        if len(parts) == 2 and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            sums[parts[1].strip().lstrip("*")] = parts[0].lower()
    return sums


def warn(message: str) -> None:
    """Write a warning. In GitHub Actions, the warning is an annotation of the run."""
    prefix: str = "::warning::" if os.environ.get("GITHUB_ACTIONS") == "true" else "warning: "
    print(f"{prefix}{message}", file=sys.stderr)


def pool_path(package: str, file_name: str) -> str:
    return f"pool/{COMPONENT}/{package[0]}/{package}/{file_name}"


def control_fields(deb: Path) -> dict[str, str]:
    result = subprocess.run(
        ["dpkg-deb", "--field", str(deb), "Package", "Version", "Architecture"],
        capture_output=True, text=True, check=False,
    )
    if result.returncode != 0:
        return {}
    fields: dict[str, str] = {}
    for line in result.stdout.splitlines():
        key, _, value = line.partition(":")
        fields[key.strip()] = value.strip()
    return fields


def collect(source: Source, releases: ReleaseSource, site: Path) -> list[PoolEntry]:
    """Copy each valid .deb of the source into the pool. Skip each invalid asset with a warning."""
    entries: list[PoolEntry] = []
    prefix: str = f"{source.package}-v"
    for release in releases.releases(source.repo):
        if release.draft or release.prerelease or not release.tag.startswith(prefix):
            continue
        version: str = release.tag[len(prefix):]
        where: str = f"{source.repo} {release.tag}"
        if not VERSION_PATTERN.fullmatch(version):
            warn(f"{where}: the version {version!r} is not valid")
            continue
        deb_name: str = f"{source.package}_{version}_all.deb"
        assets: dict[str, Asset] = {asset.name: asset for asset in release.assets}
        if deb_name not in assets:
            warn(f"{where}: no asset {deb_name}")
            continue
        if CHECKSUMS_ASSET not in assets:
            warn(f"{where}: no asset {CHECKSUMS_ASSET}")
            continue
        expected: str | None = parse_checksums(
            releases.read(assets[CHECKSUMS_ASSET].url).decode("utf-8", errors="replace")
        ).get(deb_name)
        if expected is None:
            warn(f"{where}: {CHECKSUMS_ASSET} has no line for {deb_name}")
            continue
        content: bytes = releases.read(assets[deb_name].url)
        actual: str = hashlib.sha256(content).hexdigest()
        if actual != expected:
            warn(f"{where}: the SHA-256 of {deb_name} is {actual}, {CHECKSUMS_ASSET} gives {expected}")
            continue
        relative: str = pool_path(source.package, deb_name)
        target: Path = site / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        wanted: dict[str, str] = {"Package": source.package, "Version": version, "Architecture": "all"}
        if control_fields(target) != wanted:
            warn(f"{where}: the control fields of {deb_name} are not {wanted}")
            target.unlink()
            continue
        entries.append(PoolEntry(package=source.package, version=version, path=relative, sha256=actual))
    return entries


def ftparchive(arguments: list[str], cwd: Path) -> bytes:
    result = subprocess.run(["apt-ftparchive", *arguments], cwd=cwd, capture_output=True, check=False)
    if result.returncode != 0:
        raise BuildError(f"apt-ftparchive {arguments[0]} failed: {result.stderr.decode(errors='replace')}")
    return result.stdout


def write_indexes(site: Path) -> None:
    """Write the Packages files of each architecture and the Release file of the suite."""
    (site / "pool" / COMPONENT).mkdir(parents=True, exist_ok=True)
    packages: bytes = ftparchive(["packages", f"pool/{COMPONENT}"], site)
    for architecture in ARCHITECTURES:
        folder: Path = site / "dists" / SUITE / COMPONENT / f"binary-{architecture}"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "Packages").write_bytes(packages)
        # mtime 0 makes the same content give the same file.
        with gzip.GzipFile(folder / "Packages.gz", "wb", mtime=0) as compressed:
            compressed.write(packages)
    options: dict[str, str] = {
        "Origin": ORIGIN,
        "Label": ORIGIN,
        "Suite": SUITE,
        "Codename": SUITE,
        "Architectures": " ".join(ARCHITECTURES),
        "Components": COMPONENT,
        "Description": "The apt repository of npstash",
    }
    arguments: list[str] = []
    for key, value in options.items():
        arguments += ["-o", f"APT::FTPArchive::Release::{key}={value}"]
    release: bytes = ftparchive([*arguments, "release", f"dists/{SUITE}"], site)
    (site / "dists" / SUITE / "Release").write_bytes(release)


def write_manifest(site: Path, entries: list[PoolEntry]) -> None:
    """Write one line `<path> <sha256>` for the apt source and each .deb. The workflow compares it with the last deploy."""
    source_hash: str = hashlib.sha256((site / APT_SOURCE_NAME).read_bytes()).hexdigest()
    lines: list[str] = [f"{APT_SOURCE_NAME} {source_hash}", *sorted(f"{entry.path} {entry.sha256}" for entry in entries)]
    (site / MANIFEST_NAME).write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")


def write_index_page(site: Path, entries: list[PoolEntry]) -> None:
    rows: list[str] = [
        f"<tr><td>{html.escape(entry.package)}</td><td>{html.escape(entry.version)}</td>"
        f'<td><a href="{html.escape(entry.path)}">{html.escape(entry.path.rsplit("/", 1)[-1])}</a></td></tr>'
        for entry in sorted(entries, key=lambda item: (item.package, item.path))
    ]
    table: str = "\n".join(rows) if rows else '<tr><td colspan="3">No packages.</td></tr>'
    page: str = f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>npstash apt repository</title></head>
<body>
<h1>npstash apt repository</h1>
<p>This apt repository is signed. Each package installs the apt source <a href="{APT_SOURCE_NAME}">{APT_SOURCE_NAME}</a>.
On a host without an npstash package, install the source first:</p>
<pre>{html.escape(INSTALL_COMMAND)}
sudo apt update</pre>
<h2>Packages</h2>
<table>
<tr><th>Package</th><th>Version</th><th>File</th></tr>
{table}
</table>
</body>
</html>
"""
    (site / "index.html").write_text(page, encoding="utf-8")


def build(sources: list[Source], releases: ReleaseSource, site: Path, apt_source: Path) -> list[PoolEntry]:
    """Write the full apt repository into the folder `site`. The folder must be empty or absent."""
    if site.exists() and any(site.iterdir()):
        raise BuildError(f"{site} is not empty")
    site.mkdir(parents=True, exist_ok=True)
    entries: list[PoolEntry] = []
    for source in sources:
        entries += collect(source, releases, site)
    write_indexes(site)
    shutil.copyfile(apt_source, site / APT_SOURCE_NAME)
    write_manifest(site, entries)
    write_index_page(site, entries)
    return entries


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Build the apt repository into a folder.")
    parser.add_argument("--sources", type=Path, required=True, help="the sources file")
    parser.add_argument("--out", type=Path, required=True, help="an empty or absent folder for the site")
    parser.add_argument("--apt-source", type=Path, default=APT_SOURCE, help="the apt source with the public key")
    parser.add_argument("--releases-dir", type=Path, help="read the listings from DIR/<owner>/<repo>.json")
    args = parser.parse_args(argv)
    sources_file: Path = args.sources
    out: Path = args.out
    apt_source: Path = args.apt_source
    releases_dir: Path | None = args.releases_dir
    releases: ReleaseSource = GitHubReleaseSource() if releases_dir is None else DirectoryReleaseSource(releases_dir)
    try:
        if out.exists() and (not out.is_dir() or any(out.iterdir())):
            raise BuildError(f"{out} is not an empty folder")
        out.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=out.parent) as work:
            # Build in a work folder, then move: a failed build leaves no half site in `out`.
            site: Path = Path(work) / "site"
            entries: list[PoolEntry] = build(read_sources(sources_file), releases, site, apt_source)
            out.rmdir()
            shutil.move(str(site), str(out))
    except BuildError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"{len(entries)} packages in {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
