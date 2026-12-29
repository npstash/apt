"""Sign the apt repository that build_repo.py wrote.

The script reads the armored private key from stdin. It writes InRelease and Release.gpg beside each
Release file. Then it verifies them with the public key of npstash.sources in the site.

Usage:
    sign_repo.py --site DIR < private-key.asc
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from build_repo import APT_SOURCE_NAME, SUITE


class SignError(Exception):
    """A problem that stops the signature, e.g. no key or a key that is not the one of the site."""


def public_key(apt_source: str) -> str:
    """Return the armored key of the field Signed-By of a deb822 source."""
    lines: list[str] = []
    in_key: bool = False
    for line in apt_source.splitlines():
        if not line.startswith(" "):
            in_key = line.startswith("Signed-By:")
        elif in_key:
            text: str = line[1:]
            lines.append("" if text == "." else text)
    if not lines:
        raise SignError(f"{APT_SOURCE_NAME} has no key in Signed-By")
    return "\n".join(lines) + "\n"


def run(command: list[str], home: Path, data: bytes | None = None) -> bytes:
    result = subprocess.run(command, input=data if data is not None else b"", capture_output=True, check=False,
                            env={**os.environ, "GNUPGHOME": str(home)})
    if result.returncode != 0:
        raise SignError(f"{command[0]} failed: {result.stderr.decode(errors='replace').strip()}")
    return result.stdout


def sign(site: Path, private_key: bytes) -> None:
    """Write InRelease and Release.gpg. Delete them again if the key of the site does not verify them."""
    if not private_key.strip():
        raise SignError("stdin has no private key")
    suite: Path = site / "dists" / SUITE
    release: Path = suite / "Release"
    in_release: Path = suite / "InRelease"
    detached: Path = suite / "Release.gpg"
    armored: str = public_key((site / APT_SOURCE_NAME).read_text(encoding="utf-8"))
    # A folder of mkdtemp has the mode 0700. It holds the private key until the end of the block.
    with tempfile.TemporaryDirectory(dir=site.parent) as work:
        home: Path = Path(work)
        try:
            run(["gpg", "--batch", "--quiet", "--import"], home, private_key)
            gpg: list[str] = ["gpg", "--batch", "--yes", "--digest-algo", "SHA512"]
            run([*gpg, "--clearsign", "--output", str(in_release), str(release)], home)
            run([*gpg, "--armor", "--detach-sign", "--output", str(detached), str(release)], home)
            ring: Path = home / "site.gpg"
            ring.write_bytes(run(["gpg", "--batch", "--dearmor"], home, armored.encode()))
            run(["gpgv", "--keyring", str(ring), str(in_release)], home)
            run(["gpgv", "--keyring", str(ring), str(detached), str(release)], home)
        except SignError:
            in_release.unlink(missing_ok=True)
            detached.unlink(missing_ok=True)
            raise
        finally:
            subprocess.run(["gpgconf", "--kill", "gpg-agent"], capture_output=True, check=False,
                           env={**os.environ, "GNUPGHOME": str(home)})


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Sign the apt repository in a folder. Give the private key on stdin.")
    parser.add_argument("--site", type=Path, required=True, help="the folder that build_repo.py wrote")
    args = parser.parse_args(argv)
    site: Path = args.site
    try:
        sign(site.resolve(), sys.stdin.buffer.read())
    except (SignError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"signed {site}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
