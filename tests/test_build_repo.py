"""Tests of build_repo.py and sign_repo.py with fake release listings and small .deb files from dpkg-deb."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

import pytest

import build_repo
import sign_repo

ROOT: Path = Path(__file__).resolve().parent.parent
SCRIPT: Path = ROOT / "src" / "build_repo.py"
SIGN_SCRIPT: Path = ROOT / "src" / "sign_repo.py"


@dataclass(frozen=True)
class Key:
    private: bytes
    public: str


def make_key(folder: Path, name: str) -> Key:
    """Make a signing key in a gpg home of its own."""
    home: Path = folder / name
    home.mkdir(mode=0o700)
    env: dict[str, str] = {**os.environ, "GNUPGHOME": str(home)}

    def gpg(*arguments: str) -> bytes:
        return subprocess.run(["gpg", "--batch", *arguments], env=env, check=True, capture_output=True).stdout

    gpg("--passphrase", "", "--quick-gen-key", name, "ed25519", "sign", "never")
    key = Key(private=gpg("--armor", "--export-secret-keys"), public=gpg("--armor", "--export").decode())
    subprocess.run(["gpgconf", "--kill", "gpg-agent"], env=env, check=False, capture_output=True)
    return key


@pytest.fixture(scope="session")
def key(tmp_path_factory: pytest.TempPathFactory) -> Key:
    return make_key(tmp_path_factory.mktemp("k"), "test")


@pytest.fixture(scope="session")
def other_key(tmp_path_factory: pytest.TempPathFactory) -> Key:
    return make_key(tmp_path_factory.mktemp("k"), "other")


def write_apt_source(path: Path, site: Path, key: Key) -> Path:
    """Write an apt source in the format of npstash.sources, for a file:// site."""
    block: str = "".join(f" {line or '.'}\n" for line in key.public.splitlines())
    path.write_text(f"Types: deb\nURIs: {site.as_uri()}\nSuites: stable\nComponents: main\nSigned-By:\n{block}")
    return path


def run_sign(site: Path, private_key: bytes) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run([sys.executable, str(SIGN_SCRIPT), "--site", str(site)], input=private_key,
                          capture_output=True, check=False)


def make_deb(folder: Path, package: str, version: str, architecture: str = "all") -> Path:
    """Build a small .deb with one file."""
    tree: Path = folder / f"tree-{package}-{version}-{architecture}"
    (tree / "DEBIAN").mkdir(parents=True)
    (tree / "usr" / "share" / "doc" / package).mkdir(parents=True)
    (tree / "usr" / "share" / "doc" / package / "README").write_text(f"{package} {version}\n")
    (tree / "DEBIAN" / "control").write_text(
        f"Package: {package}\nVersion: {version}\nArchitecture: {architecture}\n"
        f"Maintainer: Test <test@example.invalid>\nDescription: test package {package}\n"
    )
    deb: Path = folder / f"{package}_{version}_{architecture}.deb"
    subprocess.run(["dpkg-deb", "--root-owner-group", "--build", str(tree), str(deb)], check=True, capture_output=True)
    return deb


@dataclass
class FakeReleases:
    """Writes release listings in the format of the GitHub API, with file:// asset URLs."""

    root: Path
    listings: dict[str, list[dict[str, object]]] = field(default_factory=dict)

    def add(
        self,
        repo: str,
        tag: str,
        files: list[Path],
        checksums: dict[str, str] | None = None,
        draft: bool = False,
        prerelease: bool = False,
    ) -> None:
        """Add a release. Without `checksums`, the SHA256SUMS asset has the true hashes of `files`."""
        assets_dir: Path = self.root / "assets" / repo / tag
        assets_dir.mkdir(parents=True)
        sums: dict[str, str] = checksums if checksums is not None else {
            item.name: hashlib.sha256(item.read_bytes()).hexdigest() for item in files
        }
        names: list[Path] = []
        for item in files:
            copy: Path = assets_dir / item.name
            copy.write_bytes(item.read_bytes())
            names.append(copy)
        if sums:
            sums_file: Path = assets_dir / "SHA256SUMS"
            sums_file.write_text("".join(f"{value}  {name}\n" for name, value in sums.items()))
            names.append(sums_file)
        self.listings.setdefault(repo, []).append({
            "tag_name": tag,
            "draft": draft,
            "prerelease": prerelease,
            "assets": [{"name": item.name, "browser_download_url": item.as_uri()} for item in names],
        })

    def write(self) -> Path:
        folder: Path = self.root / "listings"
        for repo, releases in self.listings.items():
            target: Path = folder / f"{repo}.json"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(releases))
        folder.mkdir(parents=True, exist_ok=True)
        return folder


def run_script(
    sources: Path, out: Path, listings: Path, apt_source: Path = build_repo.APT_SOURCE,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--sources", str(sources), "--out", str(out), "--releases-dir", str(listings),
         "--apt-source", str(apt_source)],
        capture_output=True, text=True, check=False, env={**os.environ, "GITHUB_ACTIONS": "false"},
    )


def parse_stanzas(text: str) -> list[dict[str, str]]:
    stanzas: list[dict[str, str]] = []
    for block in text.strip().split("\n\n"):
        if not block.strip():
            continue
        fields: dict[str, str] = {}
        for line in block.splitlines():
            if line.startswith(" "):
                continue
            key, _, value = line.partition(":")
            fields[key] = value.strip()
        stanzas.append(fields)
    return stanzas


def release_hashes(release: str) -> dict[str, str]:
    """Return the SHA256 section of a Release file as {path: hash}."""
    hashes: dict[str, str] = {}
    section: bool = False
    for line in release.splitlines():
        if not line.startswith(" "):
            section = line == "SHA256:"
            continue
        if section:
            value, _size, path = line.split()
            hashes[path] = value
    return hashes


def apt_root(tmp_path: Path, site: Path) -> tuple[Path, dict[str, str]]:
    """Make a private apt root with the apt source of `site`. Return the root and the environment."""
    root: Path = tmp_path / "apt-root"
    for folder in [
        "etc/apt/apt.conf.d", "etc/apt/sources.list.d", "etc/apt/preferences.d", "etc/apt/trusted.gpg.d",
        "var/lib/apt/lists/partial", "var/cache/apt/archives/partial", "var/lib/dpkg", "var/log/apt",
    ]:
        (root / folder).mkdir(parents=True)
    (root / "var/lib/dpkg/status").write_text("")
    source: bytes = (site / build_repo.APT_SOURCE_NAME).read_bytes()
    (root / "etc/apt/sources.list.d" / build_repo.APT_SOURCE_NAME).write_bytes(source)
    config: Path = root / "etc/apt/apt.conf"
    config.write_text(
        f'Dir "{root}/";\n'
        f'Dir::State::status "{root}/var/lib/dpkg/status";\n'
        'APT::Architecture "amd64";\n'
        'APT::Architectures { "amd64"; };\n'
        'Debug::NoLocking "true";\n'
        'Acquire::Languages "none";\n'
    )
    return root, {**os.environ, "APT_CONFIG": str(config)}


@pytest.fixture
def debs(tmp_path: Path) -> Path:
    folder: Path = tmp_path / "debs"
    folder.mkdir()
    for package, version in [("alpha", "1.0.0"), ("alpha", "1.1.0"), ("alpha", "2.0.0"), ("alpha", "3.0.0"),
                             ("alpha", "4.0.0"), ("beta-tool", "0.1.0")]:
        make_deb(folder, package, version)
    make_deb(folder, "alpha", "5.0.0", architecture="amd64")
    return folder


@pytest.fixture
def sources(tmp_path: Path) -> Path:
    path: Path = tmp_path / "sources.txt"
    path.write_text("# test sources\nowner/alpha-repo alpha\n\nowner/beta-repo beta-tool\nowner/empty-repo gamma\n")
    return path


def test_build_takes_valid_releases_only(tmp_path: Path, debs: Path, sources: Path) -> None:
    fake = FakeReleases(tmp_path / "fake")
    fake.add("owner/alpha-repo", "alpha-v1.0.0", [debs / "alpha_1.0.0_all.deb"])
    fake.add("owner/alpha-repo", "alpha-v1.1.0", [debs / "alpha_1.1.0_all.deb"])
    fake.add("owner/alpha-repo", "alpha-v2.0.0", [debs / "alpha_2.0.0_all.deb"], draft=True)
    fake.add("owner/alpha-repo", "alpha-v3.0.0", [debs / "alpha_3.0.0_all.deb"], prerelease=True)
    fake.add("owner/alpha-repo", "alpha-v4.0.0", [debs / "alpha_4.0.0_all.deb"],
             checksums={"alpha_4.0.0_all.deb": "0" * 64})
    fake.add("owner/alpha-repo", "other-v1.0.0", [debs / "alpha_1.0.0_all.deb"])
    fake.add("owner/beta-repo", "beta-tool-v0.1.0", [debs / "beta-tool_0.1.0_all.deb"])
    out: Path = tmp_path / "site"

    result = run_script(sources, out, fake.write())

    assert result.returncode == 0, result.stderr
    assert "alpha_4.0.0_all.deb" in result.stderr
    pool: list[str] = sorted(str(path.relative_to(out)) for path in (out / "pool").rglob("*.deb"))
    assert pool == [
        "pool/main/a/alpha/alpha_1.0.0_all.deb",
        "pool/main/a/alpha/alpha_1.1.0_all.deb",
        "pool/main/b/beta-tool/beta-tool_0.1.0_all.deb",
    ]
    for architecture in ["amd64", "all"]:
        folder: Path = out / "dists/stable/main" / f"binary-{architecture}"
        text: str = (folder / "Packages").read_text()
        assert gzip.decompress((folder / "Packages.gz").read_bytes()).decode() == text
        stanzas = parse_stanzas(text)
        assert sorted((item["Package"], item["Version"], item["Filename"]) for item in stanzas) == [
            ("alpha", "1.0.0", "pool/main/a/alpha/alpha_1.0.0_all.deb"),
            ("alpha", "1.1.0", "pool/main/a/alpha/alpha_1.1.0_all.deb"),
            ("beta-tool", "0.1.0", "pool/main/b/beta-tool/beta-tool_0.1.0_all.deb"),
        ]
        for item in stanzas:
            assert item["SHA256"] == hashlib.sha256((out / item["Filename"]).read_bytes()).hexdigest()

    release: str = (out / "dists/stable/Release").read_text()
    fields = parse_stanzas(release)[0]
    assert fields["Suite"] == "stable"
    assert fields["Codename"] == "stable"
    assert fields["Components"] == "main"
    assert fields["Architectures"] == "amd64 all"
    hashes = release_hashes(release)
    for path in ["main/binary-amd64/Packages", "main/binary-amd64/Packages.gz",
                 "main/binary-all/Packages", "main/binary-all/Packages.gz"]:
        assert hashes[path] == hashlib.sha256((out / "dists/stable" / path).read_bytes()).hexdigest()

    manifest: list[str] = (out / "manifest.txt").read_text().splitlines()
    assert [line.split()[0] for line in manifest] == ["npstash.sources", *pool]
    assert (out / "npstash.sources").read_bytes() == (ROOT / "npstash.sources").read_bytes()
    page: str = (out / "index.html").read_text()
    assert "https://npstash.github.io/apt/npstash.sources" in page and "trusted=yes" not in page
    assert "1.1.0" in page and "beta-tool" in page


def test_apt_get_reads_the_signed_repository(tmp_path: Path, debs: Path, sources: Path, key: Key) -> None:
    fake = FakeReleases(tmp_path / "fake")
    fake.add("owner/alpha-repo", "alpha-v1.0.0", [debs / "alpha_1.0.0_all.deb"])
    fake.add("owner/alpha-repo", "alpha-v1.1.0", [debs / "alpha_1.1.0_all.deb"])
    fake.add("owner/beta-repo", "beta-tool-v0.1.0", [debs / "beta-tool_0.1.0_all.deb"])
    out: Path = tmp_path / "site"
    apt_source: Path = write_apt_source(tmp_path / "npstash.sources", out, key)
    assert run_script(sources, out, fake.write(), apt_source).returncode == 0
    signed = run_sign(out, key.private)
    assert signed.returncode == 0, signed.stderr
    _root, env = apt_root(tmp_path, out)

    update = subprocess.run(["apt-get", "update"], env=env, capture_output=True, text=True, check=False)

    assert update.returncode == 0, update.stdout + update.stderr
    assert "W:" not in update.stdout + update.stderr, update.stdout + update.stderr
    policy = subprocess.run(["apt-cache", "policy", "alpha", "beta-tool"], env=env,
                            capture_output=True, text=True, check=True)
    assert "Candidate: 1.1.0" in policy.stdout
    assert "Candidate: 0.1.0" in policy.stdout
    download = subprocess.run(["apt-get", "download", "alpha=1.0.0"], env=env, cwd=tmp_path,
                              capture_output=True, text=True, check=False)
    assert download.returncode == 0, download.stdout + download.stderr
    assert (tmp_path / "alpha_1.0.0_all.deb").read_bytes() == (debs / "alpha_1.0.0_all.deb").read_bytes()


def test_no_release_gives_an_empty_valid_repository(tmp_path: Path, sources: Path, key: Key) -> None:
    out: Path = tmp_path / "site"
    apt_source: Path = write_apt_source(tmp_path / "npstash.sources", out, key)

    result = run_script(sources, out, FakeReleases(tmp_path / "fake").write(), apt_source)

    assert result.returncode == 0, result.stderr
    assert (out / "dists/stable/main/binary-amd64/Packages").read_text() == ""
    assert [line.split()[0] for line in (out / "manifest.txt").read_text().splitlines()] == ["npstash.sources"]
    assert "No packages." in (out / "index.html").read_text()
    assert run_sign(out, key.private).returncode == 0
    _root, env = apt_root(tmp_path, out)
    update = subprocess.run(["apt-get", "update"], env=env, capture_output=True, text=True, check=False)
    assert update.returncode == 0, update.stdout + update.stderr
    assert "W:" not in update.stdout + update.stderr, update.stdout + update.stderr


def test_wrong_control_fields_are_skipped(tmp_path: Path, debs: Path, sources: Path) -> None:
    # The asset has the name of an "all" package, but its control file gives amd64.
    renamed: Path = tmp_path / "alpha_5.0.0_all.deb"
    renamed.write_bytes((debs / "alpha_5.0.0_amd64.deb").read_bytes())
    fake = FakeReleases(tmp_path / "fake")
    fake.add("owner/alpha-repo", "alpha-v5.0.0", [renamed])
    out: Path = tmp_path / "site"

    result = run_script(sources, out, fake.write())

    assert result.returncode == 0, result.stderr
    assert "control fields" in result.stderr
    assert not list((out / "pool").rglob("*.deb"))


def test_failed_download_stops_the_build(tmp_path: Path, debs: Path, sources: Path) -> None:
    fake = FakeReleases(tmp_path / "fake")
    fake.add("owner/alpha-repo", "alpha-v1.0.0", [debs / "alpha_1.0.0_all.deb"])
    listings: Path = fake.write()
    (tmp_path / "fake/assets/owner/alpha-repo/alpha-v1.0.0/alpha_1.0.0_all.deb").unlink()
    out: Path = tmp_path / "site"

    result = run_script(sources, out, listings)

    assert result.returncode == 1
    assert "cannot download" in result.stderr
    assert not any(out.iterdir())


def test_output_folder_must_be_empty(tmp_path: Path, sources: Path) -> None:
    out: Path = tmp_path / "site"
    out.mkdir()
    (out / "old").write_text("x")

    result = run_script(sources, out, FakeReleases(tmp_path / "fake").write())

    assert result.returncode == 1
    assert "not an empty folder" in result.stderr


@pytest.mark.parametrize("line", ["owner/repo", "owner repo pkg", "owner/repo Pkg", "a/b x\na/c x"])
def test_bad_sources_file(tmp_path: Path, line: str) -> None:
    path: Path = tmp_path / "sources.txt"
    path.write_text(line + "\n")
    with pytest.raises(build_repo.BuildError):
        build_repo.read_sources(path)


def test_github_source_reads_paginated_lines(tmp_path: Path) -> None:
    # A fake gh writes each release as one JSON line, like `gh api --paginate --jq '.[]'`.
    release: dict[str, object] = {
        "tag_name": "alpha-v1.0.0", "draft": False, "prerelease": False,
        "assets": [{"name": "SHA256SUMS", "browser_download_url": "https://example.invalid/SHA256SUMS"}],
    }
    gh: Path = tmp_path / "gh"
    gh.write_text(f"#!/bin/sh\necho \"$*\" > {tmp_path / 'args'}\ncat <<'END'\n{json.dumps(release)}\n"
                  f"{json.dumps({**release, 'tag_name': 'alpha-v1.1.0', 'assets': []})}\nEND\n")
    gh.chmod(0o755)

    releases = build_repo.GitHubReleaseSource(gh=str(gh)).releases("owner/alpha-repo")

    assert [item.tag for item in releases] == ["alpha-v1.0.0", "alpha-v1.1.0"]
    assert releases[0].assets == (build_repo.Asset("SHA256SUMS", "https://example.invalid/SHA256SUMS"),)
    assert (tmp_path / "args").read_text().split() == [
        "api", "--paginate", "repos/owner/alpha-repo/releases?per_page=100", "--jq", ".[]",
    ]


def test_github_source_failure_stops_the_build(tmp_path: Path) -> None:
    gh: Path = tmp_path / "gh"
    gh.write_text("#!/bin/sh\necho 'HTTP 404: Not Found' >&2\nexit 1\n")
    gh.chmod(0o755)
    with pytest.raises(build_repo.BuildError, match="404"):
        build_repo.GitHubReleaseSource(gh=str(gh)).releases("owner/missing")


@pytest.mark.parametrize("change", ["unsigned", "changed"])
def test_apt_get_refuses_a_repository_without_a_valid_signature(
    tmp_path: Path, sources: Path, key: Key, change: str,
) -> None:
    out: Path = tmp_path / "site"
    apt_source: Path = write_apt_source(tmp_path / "npstash.sources", out, key)
    assert run_script(sources, out, FakeReleases(tmp_path / "fake").write(), apt_source).returncode == 0
    if change == "changed":
        assert run_sign(out, key.private).returncode == 0
        in_release: Path = out / "dists/stable/InRelease"
        in_release.write_text(in_release.read_text().replace("Origin: npstash", "Origin: changed"))
    _root, env = apt_root(tmp_path, out)

    update = subprocess.run(["apt-get", "update"], env=env, capture_output=True, text=True, check=False)

    assert update.returncode != 0, update.stdout + update.stderr


def test_a_key_that_is_not_the_one_of_the_site_is_refused(
    tmp_path: Path, sources: Path, key: Key, other_key: Key,
) -> None:
    out: Path = tmp_path / "site"
    apt_source: Path = write_apt_source(tmp_path / "npstash.sources", out, key)
    assert run_script(sources, out, FakeReleases(tmp_path / "fake").write(), apt_source).returncode == 0

    for private in (other_key.private, b"\n"):
        result = run_sign(out, private)
        assert result.returncode == 1
        assert not (out / "dists/stable/InRelease").exists()
        assert not (out / "dists/stable/Release.gpg").exists()


def test_the_apt_source_of_the_repository_has_the_site_and_a_public_key() -> None:
    text: str = build_repo.APT_SOURCE.read_text()
    assert parse_stanzas(text.split("\n", 1)[1])[0] == {
        "Types": "deb", "URIs": build_repo.SITE_URL, "Suites": "stable", "Components": "main", "Signed-By": "",
    }
    armored: str = sign_repo.public_key(text)
    assert armored.startswith("-----BEGIN PGP PUBLIC KEY BLOCK-----\n\n")
    assert "PRIVATE" not in text
