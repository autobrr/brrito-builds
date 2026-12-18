# brrito-builds

Builds of the apps [brrito](https://github.com/autobrr/brrito) installs, published as GitHub Releases.

Some apps have no upstream binary that runs on every release brrito supports. For those, brrito's recipe holds a build definition, and this repo runs it. A workflow compiles each app with [`brrito build`](https://github.com/autobrr/brrito/blob/main/docs/build-command.md), the same command a user runs, on amd64 and arm64. brrito's lock then pins the published archives by URL and sha256, like any other download.

Nothing here decides how an app is built. The build script, its sources and the builder image live in the recipe in `autobrr/brrito`. This repo holds a list of what to publish and the workflow that publishes it.

## The list

[`builds.toml`](builds.toml) names the brrito commit to build with and one `[[release]]` per GitHub Release.

```toml
[brrito]
commit = "<the whole hash of a commit on brrito's main>"

[[release]]
recipe   = "qbittorrent"
version  = "5.3.1"
number   = 1
variants = [{ libtorrent = "1.2" }, { libtorrent = "2.1" }]
```

| Key | Meaning |
|---|---|
| `brrito.commit` | The commit of `autobrr/brrito` that compiles every build. 40 characters, and on brrito's `main` |
| `recipe` | The recipe's name |
| `version` | A version the recipe's lock has build sources for. In quotes |
| `number` | Which release of that version this is, from 1 |
| `variants` | One table per build, each naming every variant of the recipe. Leave the key out for a recipe without variants |

Each entry becomes a release tagged `<recipe>-<version>-<number>`, such as `qbittorrent-5.3.1-1`. Every table in `variants` is built for amd64 and arm64, so the entry above is four builds.

## What a release holds

For each build, the three files `brrito build` writes.

```text
qbittorrent-5.3.1-libtorrent-2.1-amd64.tar.gz
qbittorrent-5.3.1-libtorrent-2.1-amd64.tar.gz.sha256
qbittorrent-5.3.1-libtorrent-2.1-amd64.manifest.json
```

The manifest names the sources, the builder image by digest and the brrito commit. A release also has one `checksums.txt` over every archive and manifest in it.

```sh
sha256sum --check --ignore-missing checksums.txt
```

Every build runs on brrito's container builder, never on the host builder, whose programs run on one release alone. A recipe's container build is the one written to run on every release brrito supports.

## Adding a release

1. The recipe, with its `[source.build]` and the version's `[[version.build]]` in the lock, has to be on brrito's `main`.
2. Open a pull request here that adds a `[[release]]` to `builds.toml`. If the recipe or the version is newer than `brrito.commit`, move the commit forward in the same pull request.
3. The pull request compiles every entry that has no release yet, on both architectures, and publishes nothing. A build that fails keeps its log as an artifact of the run.
4. Once merged, the push to `main` compiles the entry again and publishes the release.

`make plan` checks the list on your machine and prints what it would build. It needs Python 3.11 or later and nothing else.

Moving `brrito.commit` rebuilds nothing. Releases that are published stay as they are, and their manifests say which commit made them.

## A release is never replaced

A release that is published is done. The workflow skips an entry whose release exists, and refuses the list when an entry no longer names the builds its release holds.

To rebuild a version, say after the recipe's build script changed, add a new entry with the next `number`. Keep the old entry in the list. The old release stays, since a lock somewhere pins its sha256.

A version or a variant value with `~` or `+` in it is refused for now. GitHub renames uploaded files that hold some characters, and the checksum and the manifest would then name a file the release does not have.

## Pointing brrito's lock at a release

In the recipe, the `prebuilt` source reads the archive as `tar.gz`, with the `bins` the manifest lists.

```toml
[source.prebuilt]
format = "tar.gz"
bins   = ["bin/qbittorrent-nox"]
```

In the recipe's `versions.lock`, each archive is a `[[version.prebuilt]]` of its version, with the sha256 from `checksums.txt`.

```toml
[[version.prebuilt]]
arch     = "amd64"
variants = { libtorrent = "2.1" }
url      = "https://github.com/autobrr/brrito-builds/releases/download/qbittorrent-5.3.1-1/qbittorrent-5.3.1-libtorrent-2.1-amd64.tar.gz"
sha256   = "<the archive's line in checksums.txt>"
```

That is a pull request to `autobrr/brrito` like any other pin. The version's `[[version.build]]` stays beside it, so the lock offers the download and the build it came from.

## How a run works

[`build.yml`](.github/workflows/build.yml) runs on a pull request, on a push to `main` that changes `builds.toml`, and by hand.

1. **plan** checks the list, asks GitHub which releases exist, and checks that the commit is on brrito's `main`. An empty list, or one whose releases all exist, ends the run here, green.
2. **build** runs once per build, on `ubuntu-24.04` or `ubuntu-24.04-arm`. It compiles brrito at the pinned commit and runs `brrito build`. Then it checks the three files against the entry, the checksum and the commit, and that brrito compiled the build in this run.
3. **publish** runs only on `main`, and only when every build passed. It checks that the list on `main` still names the releases of the run. Then it makes each release as a draft, uploads the files, downloads every one again to compare it with the file it uploaded, and publishes the draft.

A run on a pull request, or one started by hand on another branch, stops after **build**. Only **publish** can write to the repo.

When a build fails, nothing is published from that run. Run the failed jobs again from the run's page.

A run that failed while it published may have published some of its releases, and left a draft of the one it failed on. Run the failed job again. It passes over a release that already holds the files of this run, removes the draft, and makes the rest. It removes any draft under a tag it is about to publish, so don't keep one of your own there.

## Development

```sh
make test   # the tests of scripts/
make lint   # actionlint and shellcheck, which have to be installed
```

The steps of the workflow are in [`scripts/`](scripts), so they run the same on a laptop. `scripts/builds.py build` needs root, Podman 4.4 or later and a brrito compiled from a clean checkout.
