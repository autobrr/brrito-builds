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
| `builder` | `"container"` or `"host"`. Leave it out for the container builder. See [Builders](#builders) |

Each entry becomes a release tagged `<recipe>-<version>-<number>`, such as `qbittorrent-5.3.1-1`. Every table in `variants` is built for amd64 and arm64, so the entry above is four builds.

## What a release holds

For each build, the three files `brrito build` writes.

```text
qbittorrent-5.3.1-libtorrent-2.1-amd64.tar.gz
qbittorrent-5.3.1-libtorrent-2.1-amd64.tar.gz.sha256
qbittorrent-5.3.1-libtorrent-2.1-amd64.manifest.json
```

A host build's names end with the release it was compiled on:

```text
deluge-2.2.0-libtorrent-2.1-amd64-ubuntu-22.04.tar.gz
```

The manifest names the sources, the builder image by digest or the release of a host build, and the brrito commit. A release also has one `checksums.txt` over every archive and manifest in it.

```sh
sha256sum --check --ignore-missing checksums.txt
```

## Builders

An entry builds on brrito's container builder unless it sets `builder = "host"`.

| Builder | Runners | Program |
|---|---|---|
| `container` | `ubuntu-24.04`, `ubuntu-24.04-arm` | Static. Runs on every release brrito supports |
| `host` | `ubuntu-22.04`, `ubuntu-22.04-arm` | Linked to Ubuntu 22.04's libraries |

Use the container builder when the recipe has one. The host builder is for a recipe that builds on the host alone, such as Deluge, whose bundled Python needs glibc. Its program links the libraries of the release it was built on, and a newer release keeps the old symbols of glibc, libstdc++ and OpenSSL 3. So it builds on Ubuntu 22.04, whose glibc, 2.35, is the oldest of the releases brrito supports. Before an entry names the host builder, show that the recipe's host build from Ubuntu 22.04 runs on the other releases. The program may need packages of the release at run time, such as Deluge's OpenSSL, which the recipe's `[apt]` has to name for its `prebuilt` source.

```toml
[[release]]
recipe   = "deluge"
version  = "2.2.0"
number   = 1
builder  = "host"
variants = [{ libtorrent = "1.2" }, { libtorrent = "2.1" }]
```

The build job reads every program and library in a host build's archive, and refuses one that needs a newer symbol version of glibc, libstdc++, libgcc_s or OpenSSL than the oldest supported release has. That catches a runner image whose libraries moved past Ubuntu 22.04's. For the same reason the job hides the runner's own tools in `/usr/local` from the build, so it compiles with the release's packages, as `brrito install --source build` does on a fresh machine.

GitHub retires the `ubuntu-22.04` and `ubuntu-22.04-arm` runners on 2027-04-17, and fails their jobs during brownouts in March and April 2027 ([runner-images#14254](https://github.com/actions/runner-images/issues/14254)). After that the host builder needs another place to run that is still Ubuntu 22.04, since the release is in the names of published files.

## Adding a release

1. The recipe, with its `[source.build]` and the version's `[[version.build]]` in the lock, has to be on brrito's `main`.
2. Open a pull request here that adds a `[[release]]` to `builds.toml`. If the recipe or the version is newer than `brrito.commit`, move the commit forward in the same pull request.
3. The pull request compiles every entry that has no release yet, on both architectures, and publishes nothing. A build that fails keeps its log as an artifact of the run.
4. Once merged, the push to `main` compiles the entry again and publishes the release.

`make plan` checks the list on your machine and prints what it would build, and on which runner. It needs Python 3.11 or later and nothing else.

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
2. **build** runs once per build, on the runners of the entry's builder: `ubuntu-24.04` and `ubuntu-24.04-arm` for the container builder, `ubuntu-22.04` and `ubuntu-22.04-arm` for the host builder. It compiles brrito at the pinned commit and runs `brrito build`, with `--set builder=host` for the host builder. Then it checks the three files against the entry, the builder and its release, the checksum and the commit, and that brrito compiled the build in this run. For a host build it also checks which library versions the programs need.
3. **publish** runs only on `main`, and only when every build passed. It checks that the list on `main` still names the releases of the run. Then it makes each release as a draft, uploads the files, downloads every one again to compare it with the file it uploaded, and publishes the draft.

A run on a pull request, or one started by hand on another branch, stops after **build**. Only **publish** can write to the repo.

When a build fails, nothing is published from that run. Run the failed jobs again from the run's page.

A run that failed while it published may have published some of its releases, and left a draft of the one it failed on. Run the failed job again. It passes over a release that already holds the files of this run, removes the draft, and makes the rest. It removes any draft under a tag it is about to publish, so don't keep one of your own there.

## Development

```sh
make test   # the tests of scripts/
make lint   # actionlint and shellcheck, which have to be installed
```

The steps of the workflow are in [`scripts/`](scripts), so they run the same on a laptop. `scripts/builds.py build` needs root and a brrito compiled from a clean checkout. A container build also needs Podman 4.4 or later, and a host build a machine of the release it names, with systemd and apt. The build command runs on Python 3.10, Ubuntu 22.04's. Reading the list needs 3.11.
