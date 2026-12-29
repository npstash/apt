#!/usr/bin/env bash
# Launcher. Makes or updates the runtime in .venv/.
#   run.sh test [pytest args]   install the test dependencies and run the tests
#   run.sh sign [args]          sign the built repository, see src/sign_repo.py; the private key comes on stdin
#   run.sh [args]               build the apt repository, see src/build_repo.py
set -euo pipefail
dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if ! cmp -s "$dir/requirements.txt" "$dir/.venv/requirements.txt" 2>/dev/null; then
    [[ -x "$dir/.venv/bin/python" ]] || python3 -m venv "$dir/.venv"
    "$dir/.venv/bin/python" -m pip install --quiet -r "$dir/requirements.txt"
    cp "$dir/requirements.txt" "$dir/.venv/requirements.txt"
fi
# The bytecode caches of each Python of the runtime go into .local_assets/.
"$dir/.venv/bin/python" -c 'import pathlib, sys, sysconfig; pathlib.Path(sysconfig.get_paths()["purelib"], "local-assets-pycache.pth").write_text(f"import sys; sys.pycache_prefix = {sys.argv[1]!r}\n")' "$dir/.local_assets/pycache"
if [[ "${1:-}" == "test" ]]; then
    shift
    "$dir/.venv/bin/python" -m pip install --quiet -r "$dir/requirements-dev.txt"
    # The tests need apt-ftparchive. A CI runner does not have it.
    if [[ -n "${CI:-}" ]] && ! command -v apt-ftparchive >/dev/null; then
        sudo apt-get update -q
        sudo apt-get install -y -q --no-install-recommends apt-utils
    fi
    exec "$dir/.venv/bin/python" -m pytest "$dir/tests" "$@"
fi
if [[ "${1:-}" == "sign" ]]; then
    shift
    exec "$dir/.venv/bin/python" "$dir/src/sign_repo.py" "$@"
fi
exec "$dir/.venv/bin/python" "$dir/src/build_repo.py" "$@"
