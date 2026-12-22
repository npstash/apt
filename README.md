# apt

The apt repository of the npstash packages, e.g. `maya-creds`, `maya-creds-vaultkeeper-daemon` and
`gustav-hostops`. GitHub Pages serves it at https://npstash.github.io/apt with the suite `stable`
and the component `main`. The index page of the site shows the packages and their versions.

## Use

Add this source line on a host one time, e.g. in `/etc/apt/sources.list.d/npstash.list`:

```
deb [trusted=yes] https://npstash.github.io/apt stable main
```

Then run `apt-get update` and install a package, e.g. `apt-get install maya-creds`.

The repository is not signed: it has no `InRelease` and no `Release.gpg`. `[trusted=yes]` tells
apt to accept it without a signature. apt does not verify the origin of the packages. HTTPS and
the hashes in `Release` protect only the transport.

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
7. It compares `manifest.txt` with the one of the published site. If the set of packages is the
   same, it does not deploy. A manual start with `force` deploys always.
8. It deploys the site to GitHub Pages.

A failed listing or download stops the run. The published site then stays unchanged.

## Add a package source

A source repository must be public. Each release of it must have:

- the tag `<package>-v<version>`, e.g. `maya-creds-v1.2.0`;
- the asset `<package>_<version>_all.deb` with `Architecture: all`;
- the asset `SHA256SUMS` with a line `<sha256>  <package>_<version>_all.deb`.

Add a line `<owner/repo> <package>` to [sources.txt](sources.txt). The next run publishes the
package. To publish at once, start the workflow manually.

## Settings of the GitHub repository

- Settings > Pages > Build and deployment > Source: select "GitHub Actions".
- Settings > Environments > `github-pages`: let the branch `main` deploy.

## Local build and tests

`run.sh` builds the site into a folder. It needs `gh` with `GH_TOKEN`, `apt-ftparchive` and
`dpkg-deb`:

```
./run.sh --sources sources.txt --out .local_assets/site
```

`--releases-dir DIR` reads the release listings from `DIR/<owner>/<repo>.json` instead of GitHub.

`./run.sh test` runs the tests. The tests build small `.deb` files, a fake release listing and a
site. Then they run `apt-get update` in a private apt root against the site. The tests write only
into `.local_assets/`.
