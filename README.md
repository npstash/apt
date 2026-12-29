# apt

The apt repository of the npstash packages, e.g. `maya-creds`, `maya-creds-vaultkeeper-daemon` and
`maya-hostops`. GitHub Pages serves it at https://npstash.github.io/apt with the suite `stable`
and the component `main`. The index page of the site shows the packages and their versions.

## Use

Each package writes the apt source `/etc/apt/sources.list.d/npstash.sources` at its installation and at each
upgrade. The source holds the public key of the repository. When you purge the last npstash package, it deletes
the source.

On a host without an npstash package, install the source first:

```bash
sudo curl -fsSL -o /etc/apt/sources.list.d/npstash.sources https://npstash.github.io/apt/npstash.sources
sudo apt update
sudo apt install maya-creds
```

Or install the `.deb` of a GitHub release: `sudo apt install ./<package>_<version>_all.deb`.

A host with the old source `/etc/apt/sources.list.d/npstash.list` must delete that file. With only the old
source, apt does not get new versions. With the two sources, `apt update` fails.

## Signature

The repository is signed: `InRelease` and `Release.gpg`. The fingerprint of the key is
`6D177EE0D5F7CC4813458BA547C90D721304B627`. To see the key of a host, run:

```bash
sed -n 's/^ \.\{0,1\}//p' /etc/apt/sources.list.d/npstash.sources | gpg --show-keys
```

To replace the key:

1. Write one block with the old and the new public key into [npstash.sources](npstash.sources) and into
   `packaging/npstash.sources` of each source repository: `gpg --armor --export <old> <new>`.
2. Release each package. The old key still signs the repository. Upgrade each host.
3. Write the new private key into the secret `APT_SIGNING_KEY`. Start the workflow with `force`.
4. Remove the old public key from each `npstash.sources`. Release each package again.

## Publication

The workflow [publish.yml](.github/workflows/publish.yml) pulls the packages. It runs each hour and
on a manual start. The source repositories hold no secret.

1. It reads [sources.txt](sources.txt).
2. For each source, it lists the GitHub releases. It ignores drafts and pre-releases.
3. It takes each asset `<package>_<version>_all.deb` of a release with the tag `<package>-v<version>`.
4. It verifies each `.deb` against the `SHA256SUMS` asset of the release and against its control fields.
   It skips an asset that fails, with a warning.
5. It keeps all versions in `pool/main/<first letter>/<package>/`.
6. It writes `Packages` and `Packages.gz` for `binary-amd64` and `binary-all`, and `dists/stable/Release`.
7. It compares `manifest.txt` with the one of the published site. If the packages and `npstash.sources`
   are the same, it does not deploy. A manual start with `force` deploys always.
8. It signs `Release` with the secret `APT_SIGNING_KEY`, and verifies the signature with the key of
   `npstash.sources`.
9. It deploys the site to GitHub Pages.

A failed listing, download or signature stops the run. The published site then stays unchanged.

## Add a package source

A source repository must be public. Each release of it must have:

- the tag `<package>-v<version>`, e.g. `maya-creds-v1.2.0`;
- the asset `<package>_<version>_all.deb` with `Architecture: all`;
- the asset `SHA256SUMS` with a line `<sha256>  <package>_<version>_all.deb`.

The package must install [npstash.sources](npstash.sources) in the same way as the other packages, e.g. `maya-creds`.

Add a line `<owner/repo> <package>` to [sources.txt](sources.txt). The next run publishes the
package. To publish at once, start the workflow manually.

## Settings of the GitHub repository

- Settings > Pages > Build and deployment > Source: select "GitHub Actions".
- Settings > Environments > `github-pages`: let only the branch `main` deploy. Add the
  secret `APT_SIGNING_KEY`: the armored private key.

## Local build and tests

`run.sh` builds the site into a folder. It needs `gh` with `GH_TOKEN`, `apt-ftparchive` and
`dpkg-deb`:

```
./run.sh --sources sources.txt --out .local_assets/site
```

`run.sh sign --site .local_assets/site` signs the site. It reads the armored private key from stdin, and it needs
`gpg` and `gpgv`.

`--releases-dir DIR` reads the release listings from `DIR/<owner>/<repo>.json` instead of GitHub.

`./run.sh test` runs the tests. The tests build small `.deb` files, a fake release listing, a key
and a signed site. Then they run `apt-get update` in a private apt root against the site. The tests write only
into `.local_assets/`.
