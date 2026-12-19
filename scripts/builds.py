#!/usr/bin/env python3
"""What the build workflow does between its steps, kept here so it runs the
same on a laptop as on a runner.

  plan     read builds.toml and what GitHub already holds, and write what to
           build and what to publish
  build    run brrito build for one item of the plan, and check what it wrote
  collect  gather the builds of a run into one directory per release, check
           them again, and write checksums.txt and the release notes

It uses the standard library alone, which every runner has. Ubuntu 22.04's
Python is 3.10, which has no tomllib, and the host builds run there: so
build imports nothing newer, and only reading the list needs 3.11.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

# A commit by its whole hash. A short one or a branch could come to name
# other code.
RX_COMMIT = re.compile(r"[0-9a-f]{40}")

# brrito's own patterns for a recipe's name and a variant's name.
RX_RECIPE = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
RX_VARIANT = re.compile(r"[a-z][a-z0-9_]{0,31}")

# brrito also takes + in a version and a variant's value, and ~ in a
# version. GitHub renames an uploaded file whose name holds characters it
# does not like, and the checksum and the manifest would then name a file
# the release does not have. Until a release has shown what GitHub does with
# each, neither is taken here.
RX_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
RX_VALUE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,31}")

# What brrito build takes through --set besides a variant. Neither is a
# variant of a release: the builder is the entry's own key, and patches are
# a user's own.
RESERVED = {"builder", "patches"}

# The builders, and the runner each compiles on per architecture. brrito
# build does not cross-compile.
#
# The container builder's program is static, so the runner's release does
# not matter. The host builder's links the libraries of the release it was
# built on, and runs on a newer one only when those keep their old symbols,
# as glibc, libstdc++ and OpenSSL 3 do. So it builds on the oldest release
# brrito supports with GitHub runners for both architectures, Ubuntu 22.04,
# whose glibc 2.35 is older than Debian 12's 2.36. Whether a recipe's host
# build runs on the other releases is the recipe's to show before its entry
# here names the host builder. GitHub retires its Ubuntu 22.04 runners on
# 2027-04-17: https://github.com/actions/runner-images/issues/14254
CONTAINER = "container"
HOST = "host"
RUNNERS = {
    CONTAINER: {"amd64": "ubuntu-24.04", "arm64": "ubuntu-24.04-arm"},
    HOST: {"amd64": "ubuntu-22.04", "arm64": "ubuntu-22.04-arm"},
}

# The release a host build is compiled on, as brrito names it from
# /etc/os-release, and puts at the end of the build's file names.
HOST_RELEASE = "ubuntu-22.04"

# The newest symbol version a host build may need of each library, the
# newest that every release brrito supports has: glibc 2.35 of Ubuntu
# 22.04, the libstdc++ and libgcc_s of GCC 12 that Ubuntu 22.04 and Debian
# 12 ship, and OpenSSL 3.0. A program linked to a newer one, say from a
# runner image that took GCC from a PPA, fails to load on those releases,
# and a published release cannot be replaced.
OLDEST = {
    "GLIBC": (2, 35),
    "GLIBCXX": (3, 4, 30),
    "CXXABI": (1, 3, 13),
    "GCC": (12, 0, 0),
    "OPENSSL": (3, 0, 0),
}
RX_NEEDED = re.compile(r"\bName: (" + "|".join(OLDEST) + r")_([0-9]+(?:\.[0-9]+)*)\b")

SUFFIXES = (".tar.gz", ".tar.gz.sha256", ".manifest.json")

# A matrix holds 256 jobs at most.
MAX_BUILDS = 256

MAX_NUMBER = 9999


class Refused(Exception):
    """The list, a build or a release is not what it has to be."""


def full(rx, value):
    return isinstance(value, str) and rx.fullmatch(value) is not None


def only_keys(table, allowed, where):
    extra = sorted(set(table) - set(allowed))
    if extra:
        raise Refused(f"{where}: unknown key '{extra[0]}'")


def build_name(recipe, version, variants, arch, release=""):
    """The name brrito build gives the files of a build. A host build's ends
    with the release it was compiled on."""
    parts = [recipe, version]
    for name in sorted(variants):
        parts += [name, variants[name]]
    parts.append(arch)
    if release:
        parts.append(release)
    return "-".join(parts)


def format_variants(variants):
    return " ".join(f"{name}={variants[name]}" for name in sorted(variants))


def load_list(path):
    """Read and check the list. Returns the commit and the releases."""
    # Here and not at the top, see the docstring of the module.
    try:
        import tomllib
    except ImportError as err:
        raise Refused(f"reading {path} needs Python 3.11 or later, for tomllib") from err

    try:
        with open(path, "rb") as handle:
            data = tomllib.load(handle)
    except tomllib.TOMLDecodeError as err:
        raise Refused(f"{path}: {err}") from err

    only_keys(data, {"brrito", "release"}, path)

    brrito = data.get("brrito")
    if not isinstance(brrito, dict):
        raise Refused(f"{path}: no [brrito] table with the commit to build with")
    only_keys(brrito, {"commit"}, "[brrito]")
    commit = brrito.get("commit")
    if not full(RX_COMMIT, commit):
        raise Refused("[brrito]: commit has to be the whole hash of a commit, 40 characters of 0-9 and a-f")

    entries = data.get("release", [])
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        raise Refused(f"{path}: release has to be written as [[release]] tables")

    releases = []
    tags = set()
    for index, entry in enumerate(entries, start=1):
        release = check_entry(entry, f"[[release]] {index}")
        if release["tag"] in tags:
            raise Refused(f"{release['where']}: {release['tag']} is in the list twice")
        tags.add(release["tag"])
        releases.append(release)

    return commit, releases


def check_entry(entry, where):
    only_keys(entry, {"recipe", "version", "number", "variants", "builder"}, where)

    recipe = entry.get("recipe")
    if not full(RX_RECIPE, recipe):
        raise Refused(f"{where}: recipe has to be a recipe's name, lowercase letters, digits and dashes")

    version = entry.get("version")
    # Two dots in a row cannot be in a tag's name.
    if not full(RX_VERSION, version) or ".." in version:
        raise Refused(
            f"{where}: version has to be a whole version of letters, digits and . _ -, "
            "given in quotes. One with ~ or + cannot be published yet"
        )

    number = entry.get("number")
    # A bool is an int in Python, and true is no release number.
    if type(number) is not int or not 1 <= number <= MAX_NUMBER:
        raise Refused(f"{where}: number has to be a whole number from 1, the first release of a version being 1")

    where = f"{where} ({recipe} {version})"

    builder = entry.get("builder", CONTAINER)
    if not isinstance(builder, str) or builder not in RUNNERS:
        raise Refused(f"{where}: builder has to be \"{CONTAINER}\" or \"{HOST}\", and is \"{CONTAINER}\" when left out")
    release = HOST_RELEASE if builder == HOST else ""

    sets = entry.get("variants", [{}])
    if not isinstance(sets, list) or not sets or not all(isinstance(one, dict) for one in sets):
        raise Refused(f"{where}: variants has to be a list of tables, one for each build, such as [{{ libtorrent = \"2.1\" }}]")

    names = set(sets[0])
    seen = set()
    for variants in sets:
        for name, value in variants.items():
            if name in RESERVED:
                raise Refused(f"{where}: '{name}' is not a variant. The builder is the entry's builder key, and a release holds no patches")
            if not full(RX_VARIANT, name):
                raise Refused(f"{where}: '{name}' is not a variant's name")
            if not full(RX_VALUE, value):
                raise Refused(
                    f"{where}: the value of variant '{name}' has to be letters, digits and . _ -, "
                    "given in quotes. One with + cannot be published yet"
                )
        # Every build of a recipe names all of its variants, so two builds of
        # one release that name different ones cannot both be right.
        if set(variants) != names:
            raise Refused(f"{where}: every table in variants has to name the same variants")
        # The name joins names and values with dashes, and a value may hold
        # one, so two different tables can come to the same name.
        key = build_name(recipe, version, variants, "")
        if key in seen:
            raise Refused(f"{where}: variants holds '{format_variants(variants)}' twice, or two tables whose files would have one name")
        seen.add(key)

    tag = f"{recipe}-{version}-{number}"
    builds = []
    for variants in sets:
        for arch, runner in RUNNERS[builder].items():
            name = build_name(recipe, version, variants, arch, release)
            builds.append(
                {
                    "tag": tag,
                    "recipe": recipe,
                    "version": version,
                    "variants": dict(sorted(variants.items())),
                    "arch": arch,
                    "builder": builder,
                    # Empty for a container build, whose program runs on
                    # every release.
                    "release": release,
                    "runner": runner,
                    "name": name,
                    # Two releases of one version have builds of the same
                    # name, so the tag is in the artifact's.
                    "artifact": f"build-{tag}-{name}",
                }
            )

    return {
        "where": where,
        "tag": tag,
        "recipe": recipe,
        "version": version,
        "number": number,
        "builder": builder,
        "builds": builds,
    }


def published(releases_path, tags_path):
    """What GitHub holds: the archives of each published release by tag,
    and every tag."""
    archives = {}
    tags = set()

    if releases_path:
        with open(releases_path, encoding="utf-8") as handle:
            for release in json.load(handle):
                if release.get("draft"):
                    continue
                names = {asset["name"] for asset in release.get("assets", [])}
                archives[release["tag_name"]] = {name for name in names if name.endswith(".tar.gz")}

    if tags_path:
        with open(tags_path, encoding="utf-8") as handle:
            for ref in json.load(handle):
                tags.add(ref["ref"].removeprefix("refs/tags/"))

    return archives, tags


def make_plan(commit, releases, archives, tags):
    plan = {"brrito": commit, "releases": [], "builds": [], "published": []}

    for release in releases:
        tag = release["tag"]
        want = {build["name"] + ".tar.gz" for build in release["builds"]}

        if tag in archives:
            # A release is never replaced. An entry that no longer says what
            # its release holds was edited after it was published.
            if archives[tag] != want:
                raise Refused(
                    f"{release['where']}: release {tag} is published with other builds than the list names "
                    f"({', '.join(sorted(archives[tag])) or 'none'}). A published release is never changed: "
                    "restore the entry, and give a rebuild the next number"
                )
            plan["published"].append(tag)
            continue

        if tag in tags:
            raise Refused(
                f"{release['where']}: the repo has a tag {tag} and no published release of that name. "
                "Remove the tag, or give the entry the next number"
            )

        plan["releases"].append(
            {
                "tag": tag,
                "recipe": release["recipe"],
                "version": release["version"],
                "number": release["number"],
                "builder": release["builder"],
                "builds": [build["name"] for build in release["builds"]],
            }
        )
        plan["builds"] += release["builds"]

    if len(plan["builds"]) > MAX_BUILDS:
        raise Refused(
            f"the list has {len(plan['builds'])} builds that are not published, and one run takes {MAX_BUILDS}: "
            "add the entries in more than one pull request"
        )

    return plan


def command_plan(args):
    commit, releases = load_list(args.list)
    archives, tags = published(args.releases, args.tags)
    plan = make_plan(commit, releases, archives, tags)

    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(plan, handle, sort_keys=True)
        handle.write("\n")

    print(f"brrito at {commit}")
    for tag in plan["published"]:
        print(f"{tag}: published already, left as it is")
    for release in plan["releases"]:
        print(f"{release['tag']}: to build, {len(release['builds'])} builds on the {release['builder']} builder")
        for build in plan["builds"]:
            if build["tag"] == release["tag"]:
                print(f"  {build['name']} on {build['runner']}")
    if not plan["releases"]:
        print("nothing to build")


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def check_set(directory, build, commit):
    """Check the three files of one build against what the plan asked for.
    Returns the archive's sha256."""
    name = build["name"]
    want = sorted(name + suffix for suffix in SUFFIXES)

    have = sorted(os.listdir(directory))
    if have != want:
        raise Refused(f"{name}: expected the files {', '.join(want)} and found {', '.join(have) or 'none'}")
    for file in want:
        path = os.path.join(directory, file)
        if os.path.islink(path) or not os.path.isfile(path):
            raise Refused(f"{name}: {file} is not a regular file")

    archive = name + ".tar.gz"
    digest = sha256_file(os.path.join(directory, archive))

    with open(os.path.join(directory, archive + ".sha256"), encoding="utf-8") as handle:
        line = handle.read()
    if line != f"{digest}  {archive}\n":
        raise Refused(f"{name}: {archive}.sha256 does not hold the sha256 of {archive}, {digest}")

    with open(os.path.join(directory, name + ".manifest.json"), encoding="utf-8") as handle:
        manifest = json.load(handle)
    if not isinstance(manifest, dict):
        raise Refused(f"{name}: the manifest is not a JSON object")

    made = manifest.get("build") if isinstance(manifest.get("build"), dict) else {}
    brrito = manifest.get("brrito") if isinstance(manifest.get("brrito"), dict) else {}
    size = os.path.getsize(os.path.join(directory, archive))

    checks = [
        ("schema", manifest.get("schema"), 1),
        ("recipe", manifest.get("recipe"), build["recipe"]),
        ("version", manifest.get("version"), build["version"]),
        # A recipe's defaults fill in a variant the entry left out, and the
        # release would then hold a build its name does not show.
        ("variants", manifest.get("variants") or {}, build["variants"]),
        ("arch", manifest.get("arch"), build["arch"]),
        ("file", manifest.get("file"), archive),
        ("sha256", manifest.get("sha256"), digest),
        ("size", manifest.get("size"), size),
        ("build.builder", made.get("builder"), build["builder"]),
        # The release a host build was compiled on. A container build names
        # none, and its image in place of it.
        ("build.release", made.get("release") or "", build["release"]),
        ("build.patches", made.get("patches") or [], []),
        ("brrito.commit", brrito.get("commit"), commit),
        # True when the checkout brrito was compiled in had changes.
        ("brrito.modified", brrito.get("modified") or False, False),
    ]
    for field, got, expected in checks:
        if type(got) is not type(expected) or got != expected:
            raise Refused(f"{name}: the manifest's {field} is {json.dumps(got)}, expected {json.dumps(expected)}")

    return digest


def needed_versions(readelf):
    """The symbol versions an ELF file needs of the libraries in OLDEST, from
    what readelf --version-info prints of it."""
    needed = set()
    section = ""
    for line in readelf.splitlines():
        if line.startswith("Version "):
            section = line
            continue
        # The definitions section names what the file itself provides.
        if "'.gnu.version_r'" not in section:
            continue
        match = RX_NEEDED.search(line)
        if match:
            needed.add((match.group(1), tuple(int(part) for part in match.group(2).split("."))))
    return needed


def check_libraries(archive, readelf="readelf"):
    """Refuse a host build that needs a symbol version some release brrito
    supports does not have."""
    try:
        found = read_libraries(archive, readelf)
    except tarfile.TarError as err:
        raise Refused(f"could not read {os.path.basename(archive)}: {err}") from err
    if not found:
        raise Refused(f"{os.path.basename(archive)} holds no program or library to check")
    print(f"ELF files read: {found}. None needs a symbol version newer than the oldest release has")


def read_libraries(archive, readelf):
    found = 0
    with tempfile.TemporaryDirectory() as tmp, tarfile.open(archive, "r|gz") as tar:
        for member in tar:
            if not member.isfile():
                continue
            source = tar.extractfile(member)
            if source.read(4) != b"\x7fELF":
                continue
            # A file of its own name, so nothing in the archive picks where
            # it is written.
            path = os.path.join(tmp, "elf")
            with open(path, "wb") as handle:
                handle.write(b"\x7fELF")
                shutil.copyfileobj(source, handle)
            done = subprocess.run([readelf, "--version-info", "--wide", path], capture_output=True, text=True, check=False)
            if done.returncode != 0:
                raise Refused(f"readelf could not read {member.name}: {done.stderr.strip()}")
            found += 1
            for library, version in sorted(needed_versions(done.stdout)):
                if version > OLDEST[library]:
                    newest = ".".join(map(str, OLDEST[library]))
                    raise Refused(
                        f"{member.name} needs {library}_{'.'.join(map(str, version))}, and the oldest release brrito "
                        f"supports has {library}_{newest}: the runner's libraries are newer than {HOST_RELEASE}'s"
                    )
    return found


def command_build(args):
    build = json.loads(args.build)
    directory = os.path.abspath(args.out_dir)

    # Whatever is in the directory would be taken for this build's.
    os.makedirs(directory, exist_ok=True)
    if os.listdir(directory):
        raise Refused(f"{directory} is not empty")

    command = [*args.sudo.split(), args.brrito, "build", build["recipe"], "--version", build["version"]]
    for name, value in build["variants"].items():
        command += ["--set", f"{name}={value}"]
    # brrito build takes the container builder unless told otherwise, and
    # refuses a recipe whose build lists the host builder alone.
    if build["builder"] == HOST:
        command += ["--set", f"builder={HOST}"]
    command += ["--arch", build["arch"], "--out-dir", directory, "--output", "json"]

    print("+ " + " ".join(command), flush=True)

    last = ""
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as process:
        for line in process.stdout:
            print(line, end="", flush=True)
            if line.strip():
                last = line
    if process.returncode != 0:
        raise Refused(f"brrito build failed with exit status {process.returncode}")

    try:
        result = json.loads(last)
    except json.JSONDecodeError as err:
        raise Refused("brrito build did not end with its result as a line of JSON") from err

    # brrito packs a build its store already holds as it is on disk, and has
    # no record to hold that one to. Only a build this run compiled goes out.
    if not isinstance(result, dict) or result.get("compiled") is not True:
        raise Refused("brrito build took the build from its store and did not compile it")

    name = build["name"]
    for key, suffix in zip(("archive", "checksum", "manifest"), SUFFIXES):
        want = os.path.join(directory, name + suffix)
        if result.get(key) != want:
            raise Refused(f"brrito build wrote its {key} to {result.get(key)}, expected {want}")

    digest = check_set(directory, build, args.commit)
    if result.get("sha256") != digest:
        raise Refused(f"brrito build reported the sha256 {result.get('sha256')}, and the archive's is {digest}")

    # A container build is static. A host build links the runner's libraries.
    if build["builder"] == HOST:
        check_libraries(os.path.join(directory, name + ".tar.gz"), args.readelf)

    print(f"{name}.tar.gz {digest}")


def command_collect(args):
    plan = json.loads(args.plan)
    commit = plan["brrito"]
    builds = {build["artifact"]: build for build in plan["builds"]}

    have = set(os.listdir(args.artifacts)) if os.path.isdir(args.artifacts) else set()
    if have != set(builds):
        missing = sorted(set(builds) - have)
        extra = sorted(have - set(builds))
        raise Refused(
            "the builds of this run are not the ones the plan names: "
            f"missing {', '.join(missing) or 'none'}, not in the plan {', '.join(extra) or 'none'}"
        )

    if args.list:
        check_still_listed(plan, args.list)

    os.makedirs(args.out, exist_ok=True)
    if os.listdir(args.out):
        raise Refused(f"{args.out} is not empty")

    for release in plan["releases"]:
        tag = release["tag"]
        directory = os.path.join(args.out, tag)
        os.mkdir(directory)

        sums = {}
        for build in (build for build in plan["builds"] if build["tag"] == tag):
            source = os.path.join(args.artifacts, build["artifact"])
            digest = check_set(source, build, commit)
            for suffix in SUFFIXES:
                shutil.copyfile(os.path.join(source, build["name"] + suffix), os.path.join(directory, build["name"] + suffix))
            sums[build["name"] + ".tar.gz"] = digest
            manifest = build["name"] + ".manifest.json"
            sums[manifest] = sha256_file(os.path.join(directory, manifest))

        with open(os.path.join(directory, "checksums.txt"), "w", encoding="utf-8") as handle:
            for name in sorted(sums):
                handle.write(f"{sums[name]}  {name}\n")

        with open(os.path.join(directory, "notes.md"), "w", encoding="utf-8") as handle:
            handle.write(notes(release, plan, sums))

        print(f"{tag}: {len(release['builds'])} builds collected")


def check_still_listed(plan, path):
    """Refuse a plan the list no longer backs. A run that is started again
    days later carries the plan of its first try, and the list may have
    changed since."""
    commit, entries = load_list(path)
    listed = {release["tag"]: sorted(build["name"] for build in release["builds"]) for release in entries}

    if commit != plan["brrito"]:
        raise Refused(f"the list now builds with brrito at {commit}, and this run built with {plan['brrito']}: start a new run")
    for release in plan["releases"]:
        if listed.get(release["tag"]) != sorted(release["builds"]):
            raise Refused(f"the list no longer names {release['tag']} with the builds of this run: start a new run")


def notes(release, plan, sums):
    commit = plan["brrito"]
    if release["builder"] == HOST:
        builder = f"the host builder on {HOST_RELEASE}"
        names = "the release it was compiled on"
    else:
        builder = "the container builder"
        names = "the builder image"
    lines = [
        f"{release['recipe']} {release['version']}, release {release['number']}.",
        "",
        f"Compiled by `brrito build` on {builder}, from [autobrr/brrito@{commit[:12]}]"
        f"(https://github.com/autobrr/brrito/commit/{commit}). "
        f"Each archive has a `.sha256` and a `.manifest.json` that names its sources and {names}.",
        "",
        "| Variants | Architecture | Archive | sha256 |",
        "|---|---|---|---|",
    ]
    for build in plan["builds"]:
        if build["tag"] != release["tag"]:
            continue
        archive = build["name"] + ".tar.gz"
        lines.append(f"| {format_variants(build['variants']) or 'none'} | {build['arch']} | `{archive}` | `{sums[archive]}` |")
    return "\n".join(lines) + "\n"


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)

    plan = commands.add_parser("plan", help="work out what to build and publish")
    plan.add_argument("--list", default="builds.toml")
    plan.add_argument("--releases", help="the repo's releases, as GitHub's API lists them")
    plan.add_argument("--tags", help="the repo's tags, as GitHub's API lists the refs")
    plan.add_argument("--out", required=True, help="where to write the plan, as JSON")
    plan.set_defaults(run=command_plan)

    build = commands.add_parser("build", help="run and check one build of the plan")
    build.add_argument("--build", required=True, help="one of the plan's builds, as JSON")
    build.add_argument("--commit", required=True, help="the commit brrito was compiled from")
    build.add_argument("--brrito", required=True, help="the brrito to run")
    build.add_argument("--out-dir", required=True)
    build.add_argument("--sudo", default="sudo", help="what to run brrito through, empty when already root")
    build.add_argument("--readelf", default="readelf", help="the readelf that reads a host build's programs")
    build.set_defaults(run=command_build)

    collect = commands.add_parser("collect", help="gather a run's builds into a directory per release")
    collect.add_argument("--plan", required=True, help="the plan, as JSON")
    collect.add_argument("--artifacts", required=True, help="a directory holding one directory per build")
    collect.add_argument("--list", help="the list as it is now, which has to name the plan's releases still")
    collect.add_argument("--out", required=True)
    collect.set_defaults(run=command_collect)

    args = parser.parse_args(argv)
    try:
        args.run(args)
    except Refused as err:
        print(f"Error: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
