import hashlib
import io
import struct
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import builds  # noqa: E402

COMMIT = "0123456789abcdef0123456789abcdef01234567"

HEADER = f'[brrito]\ncommit = "{COMMIT}"\n'

QBITTORRENT = """
[[release]]
recipe   = "qbittorrent"
version  = "5.3.1"
number   = 1
variants = [{ libtorrent = "1.2" }, { libtorrent = "2.1" }]
"""

RTORRENT = """
[[release]]
recipe  = "rtorrent"
version = "0.16.29"
number  = 2
"""

DELUGE = """
[[release]]
recipe   = "deluge"
version  = "2.2.0"
number   = 1
builder  = "host"
variants = [{ libtorrent = "1.2" }, { libtorrent = "2.1" }]
"""

DELUGE_NAMES = [
    "deluge-2.2.0-libtorrent-1.2-amd64-ubuntu-22.04",
    "deluge-2.2.0-libtorrent-1.2-arm64-ubuntu-22.04",
    "deluge-2.2.0-libtorrent-2.1-amd64-ubuntu-22.04",
    "deluge-2.2.0-libtorrent-2.1-arm64-ubuntu-22.04",
]


def make_elf(needs, machine=62, ident=b"\x02\x01"):
    """A 64-bit little-endian ELF file of the machine with a .gnu.version_r
    that needs the versions of each library in needs."""
    strings = bytearray(b"\0")

    def add(text):
        at = len(strings)
        strings.extend(text.encode() + b"\0")
        return at

    verneed = bytearray()
    libraries = list(needs.items())
    for index, (library, versions) in enumerate(libraries):
        file_at = add(library)
        aux = bytearray()
        for number, version in enumerate(versions):
            following = 16 if number < len(versions) - 1 else 0
            aux += struct.pack("<IHHII", 0, 0, number + 2, add(version), following)
        following = 16 + len(aux) if index < len(libraries) - 1 else 0
        verneed += struct.pack("<HHIII", 1, len(versions), file_at, 16, following) + aux

    strings_at = 64
    verneed_at = strings_at + len(strings)
    shoff = verneed_at + len(verneed)
    header = b"\x7fELF" + ident + bytes(10) + struct.pack("<HHIQQQIHHHHHH", 3, machine, 1, 0, 0, shoff, 0, 64, 0, 0, 64, 3, 0)
    sections = bytes(64)
    sections += struct.pack("<IIQQQQIIQQ", 0, 3, 0, 0, strings_at, len(strings), 0, 0, 1, 0)
    sections += struct.pack("<IIQQQQIIQQ", 0, 0x6FFFFFFE, 0, 0, verneed_at, len(verneed), 1, len(libraries), 4, 0)
    return header + bytes(strings) + bytes(verneed) + sections


NEEDS = {"libstdc++.so.6": ["GLIBCXX_3.4.30", "CXXABI_1.3"], "libc.so.6": ["GLIBC_2.34", "GLIBC_PRIVATE"]}
ELF = make_elf(NEEDS)


def tar_gz(files):
    """A .tar.gz of the files, by name."""
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as tar:
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    return data.getvalue()


def write_set(directory, build, commit=COMMIT, content=b"archive", **change):
    """Write the three files brrito build writes for a build."""
    os.makedirs(directory, exist_ok=True)
    name = build["name"]
    archive = name + ".tar.gz"
    with open(os.path.join(directory, archive), "wb") as handle:
        handle.write(content)
    digest = hashlib.sha256(content).hexdigest()
    with open(os.path.join(directory, archive + ".sha256"), "w", encoding="utf-8") as handle:
        handle.write(change.pop("checksum", f"{digest}  {archive}\n"))
    manifest = {
        "schema": 1,
        "recipe": build["recipe"],
        "version": build["version"],
        "arch": build["arch"],
        "file": archive,
        "sha256": digest,
        "size": len(content),
        "build": {"builder": build["builder"]},
        "brrito": {"version": "dev", "commit": commit},
    }
    if build["variants"]:
        manifest["variants"] = build["variants"]
    if build["release"]:
        manifest["build"]["release"] = build["release"]
    for path, value in change.items():
        target = manifest
        *parents, last = path.split("__")
        for parent in parents:
            target = target[parent]
        target[last] = value
    with open(os.path.join(directory, name + ".manifest.json"), "w", encoding="utf-8") as handle:
        json.dump(manifest, handle)
    return digest


class ListTest(unittest.TestCase):
    def plan(self, text, releases=None, tags=None):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "builds.toml")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text)
            commit, entries = builds.load_list(path)
            archives = {tag: set(names) for tag, names in (releases or {}).items()}
            return builds.make_plan(commit, entries, archives, set(tags or []))

    def refused(self, text, message, **state):
        with self.assertRaises(builds.Refused) as raised:
            self.plan(text, **state)
        self.assertIn(message, str(raised.exception))

    def test_empty_list(self):
        plan = self.plan(HEADER)
        self.assertEqual(plan, {"brrito": COMMIT, "releases": [], "builds": [], "published": []})

    def test_the_repo_list(self):
        commit, _ = builds.load_list(os.path.join(ROOT, "builds.toml"))
        self.assertRegex(commit, r"^[0-9a-f]{40}$")

    def test_variants_and_architectures(self):
        plan = self.plan(HEADER + QBITTORRENT)
        self.assertEqual([release["tag"] for release in plan["releases"]], ["qbittorrent-5.3.1-1"])
        self.assertEqual(
            [build["name"] for build in plan["builds"]],
            [
                "qbittorrent-5.3.1-libtorrent-1.2-amd64",
                "qbittorrent-5.3.1-libtorrent-1.2-arm64",
                "qbittorrent-5.3.1-libtorrent-2.1-amd64",
                "qbittorrent-5.3.1-libtorrent-2.1-arm64",
            ],
        )
        self.assertEqual(plan["builds"][1]["runner"], "ubuntu-24.04-arm")
        self.assertEqual(plan["builds"][1]["artifact"], "build-qbittorrent-5.3.1-1-qbittorrent-5.3.1-libtorrent-1.2-arm64")
        self.assertEqual(plan["builds"][1]["variants"], {"libtorrent": "1.2"})

    def test_no_variants(self):
        plan = self.plan(HEADER + RTORRENT)
        self.assertEqual([build["name"] for build in plan["builds"]], ["rtorrent-0.16.29-amd64", "rtorrent-0.16.29-arm64"])
        self.assertEqual(plan["releases"][0]["tag"], "rtorrent-0.16.29-2")

    def test_variant_names_are_sorted_in_a_name(self):
        text = HEADER + '[[release]]\nrecipe = "a"\nversion = "1"\nnumber = 1\nvariants = [{ zlib = "ng", crypto = "openssl" }]\n'
        self.assertEqual(self.plan(text)["builds"][0]["name"], "a-1-crypto-openssl-zlib-ng-amd64")

    def test_host_builder(self):
        plan = self.plan(HEADER + DELUGE)
        self.assertEqual(plan["releases"][0]["builder"], "host")
        self.assertEqual(plan["releases"][0]["builds"], DELUGE_NAMES)
        self.assertEqual([build["name"] for build in plan["builds"]], DELUGE_NAMES)
        self.assertEqual([build["runner"] for build in plan["builds"]], ["ubuntu-22.04", "ubuntu-22.04-arm"] * 2)
        self.assertTrue(all(build["builder"] == "host" and build["release"] == "ubuntu-22.04" for build in plan["builds"]))
        self.assertEqual(plan["builds"][1]["artifact"], "build-deluge-2.2.0-1-deluge-2.2.0-libtorrent-1.2-arm64-ubuntu-22.04")

    def test_container_builder_by_default(self):
        plan = self.plan(HEADER + RTORRENT + RTORRENT.replace("number  = 2", 'number  = 3\nbuilder = "container"'))
        self.assertEqual([build["runner"] for build in plan["builds"]], ["ubuntu-24.04", "ubuntu-24.04-arm"] * 2)
        self.assertEqual([build["name"] for build in plan["builds"]], ["rtorrent-0.16.29-amd64", "rtorrent-0.16.29-arm64"] * 2)
        self.assertTrue(all(build["builder"] == "container" and build["release"] == "" for build in plan["builds"]))

    def test_published_host_release_is_left(self):
        published = {"deluge-2.2.0-1": [name + ".tar.gz" for name in DELUGE_NAMES]}
        plan = self.plan(HEADER + DELUGE, releases=published, tags=["deluge-2.2.0-1"])
        self.assertEqual(plan["published"], ["deluge-2.2.0-1"])
        self.assertEqual(plan["builds"], [])

    def test_builder_changed_after_its_release(self):
        published = {"deluge-2.2.0-1": [name + ".tar.gz" for name in DELUGE_NAMES]}
        self.refused(HEADER + DELUGE.replace('builder  = "host"\n', ""), "A published release is never changed", releases=published)
        published = {"rtorrent-0.16.29-2": ["rtorrent-0.16.29-amd64.tar.gz", "rtorrent-0.16.29-arm64.tar.gz"]}
        self.refused(HEADER + RTORRENT + 'builder = "host"\n', "A published release is never changed", releases=published)

    def test_published_release_is_left(self):
        published = {"rtorrent-0.16.29-2": ["rtorrent-0.16.29-amd64.tar.gz", "rtorrent-0.16.29-arm64.tar.gz"]}
        plan = self.plan(HEADER + RTORRENT + QBITTORRENT, releases=published, tags=["rtorrent-0.16.29-2"])
        self.assertEqual(plan["published"], ["rtorrent-0.16.29-2"])
        self.assertEqual([release["tag"] for release in plan["releases"]], ["qbittorrent-5.3.1-1"])
        self.assertTrue(all(build["tag"] == "qbittorrent-5.3.1-1" for build in plan["builds"]))

    def test_everything_published(self):
        published = {"rtorrent-0.16.29-2": ["rtorrent-0.16.29-amd64.tar.gz", "rtorrent-0.16.29-arm64.tar.gz"]}
        plan = self.plan(HEADER + RTORRENT, releases=published)
        self.assertEqual(plan["builds"], [])

    def test_entry_changed_after_its_release(self):
        published = {"qbittorrent-5.3.1-1": ["qbittorrent-5.3.1-libtorrent-2.1-amd64.tar.gz", "qbittorrent-5.3.1-libtorrent-2.1-arm64.tar.gz"]}
        self.refused(HEADER + QBITTORRENT, "A published release is never changed", releases=published)

    def test_tag_without_a_release(self):
        self.refused(HEADER + RTORRENT, "has a tag rtorrent-0.16.29-2 and no published release", tags=["rtorrent-0.16.29-2"])

    def test_refusals(self):
        entry = '[[release]]\nrecipe = "a"\nversion = "1.0"\nnumber = 1\n'
        cases = {
            "no commit": ("", "no [brrito] table"),
            "short commit": ('[brrito]\ncommit = "0123456"\n', "whole hash"),
            "branch for a commit": ('[brrito]\ncommit = "main"\n', "whole hash"),
            "uppercase commit": (f'[brrito]\ncommit = "{COMMIT.upper()}"\n', "whole hash"),
            "commit with a line break": (f'[brrito]\ncommit = "{COMMIT}\\n"\n', "whole hash"),
            "unknown top key": (HEADER + "\n[other]\n", "unknown key 'other'"),
            "unknown entry key": (HEADER + entry + 'arch = "amd64"\n', "unknown key 'arch'"),
            "bad toml": (HEADER + "[[release]\n", "builds.toml"),
            "release as a table": (HEADER + "[release]\n", "[[release]] tables"),
            "twice": (HEADER + entry + entry, "a-1.0-1 is in the list twice"),
            "recipe with a slash": (HEADER + entry.replace('"a"', '"a/b"'), "recipe has to be"),
            "recipe as an option": (HEADER + entry.replace('"a"', '"--help"'), "recipe has to be"),
            "recipe with a space": (HEADER + entry.replace('"a"', '"a b"'), "recipe has to be"),
            "version with a tilde": (HEADER + entry.replace('"1.0"', '"1.0~rc1"'), "cannot be published yet"),
            "version with a plus": (HEADER + entry.replace('"1.0"', '"1.0+1"'), "cannot be published yet"),
            "version with a command": (HEADER + entry.replace('"1.0"', '"1$(id)"'), "version has to be"),
            "version with two dots": (HEADER + entry.replace('"1.0"', '"1..0"'), "version has to be"),
            "version as a number": (HEADER + entry.replace('"1.0"', "1.0"), "version has to be"),
            "version as an option": (HEADER + entry.replace('"1.0"', '"-1"'), "version has to be"),
            "number zero": (HEADER + entry.replace("number = 1", "number = 0"), "number has to be"),
            "number as text": (HEADER + entry.replace("number = 1", 'number = "1"'), "number has to be"),
            "number as a bool": (HEADER + entry.replace("number = 1", "number = true"), "number has to be"),
            "no number": (HEADER + entry.replace("number = 1\n", ""), "number has to be"),
            "variants as a table": (HEADER + entry + 'variants = { a = "1" }\n', "list of tables"),
            "variants empty": (HEADER + entry + "variants = []\n", "list of tables"),
            "builder": (HEADER + entry + 'variants = [{ builder = "host" }]\n', "'builder' is not a variant"),
            "unknown builder": (HEADER + entry + 'builder = "podman"\n', "builder has to be"),
            "builder in capitals": (HEADER + entry + 'builder = "Host"\n', "builder has to be"),
            "builder as a bool": (HEADER + entry + "builder = true\n", "builder has to be"),
            "builder as a list": (HEADER + entry + 'builder = ["host"]\n', "builder has to be"),
            "patches": (HEADER + entry + 'variants = [{ patches = "x" }]\n', "'patches' is not a variant"),
            "variant name": (HEADER + entry + 'variants = [{ "a b" = "1" }]\n', "not a variant's name"),
            "variant value": (HEADER + entry + 'variants = [{ a = "1 --set builder=host" }]\n', "the value of variant 'a'"),
            "variant value with a plus": (HEADER + entry + 'variants = [{ a = "1+2" }]\n', "cannot be published yet"),
            "variant value as a number": (HEADER + entry + "variants = [{ a = 1 }]\n", "the value of variant 'a'"),
            "variant value with a space": (HEADER + entry + 'variants = [{ a = "1 2" }]\n', "the value of variant 'a'"),
            "variant value as an option": (HEADER + entry + 'variants = [{ a = "-x" }]\n', "the value of variant 'a'"),
            "variant name as an option": (HEADER + entry + 'variants = [{ "-a" = "1" }]\n', "not a variant's name"),
            "variant name with an equals sign": (HEADER + entry + 'variants = [{ "a=b" = "1" }]\n', "not a variant's name"),
            "two tables with one name": (HEADER + entry + 'variants = [{ a = "x-b-y", b = "z" }, { a = "x", b = "y-b-z" }]\n', "would have one name"),
            "unknown brrito key": (HEADER + 'branch = "main"\n', "unknown key 'branch'"),
            "number too large": (HEADER + entry.replace("number = 1", "number = 10000"), "number has to be"),
            "variant twice": (HEADER + entry + 'variants = [{ a = "1" }, { a = "1" }]\n', "twice"),
            "variants that differ": (HEADER + entry + 'variants = [{ a = "1" }, { b = "1" }]\n', "the same variants"),
        }
        for name, (text, message) in cases.items():
            with self.subTest(name):
                self.refused(text, message)

    def test_published_release_with_more_builds(self):
        published = {"rtorrent-0.16.29-2": ["rtorrent-0.16.29-amd64.tar.gz", "rtorrent-0.16.29-arm64.tar.gz", "rtorrent-0.16.29-x-1-amd64.tar.gz"]}
        self.refused(HEADER + RTORRENT, "A published release is never changed", releases=published)

    def test_largest_number_and_run(self):
        entry = '[[release]]\nrecipe = "a"\nversion = "{n}"\nnumber = 9999\n'
        plan = self.plan(HEADER + "".join(entry.format(n=n) for n in range(128)))
        self.assertEqual(len(plan["builds"]), 256)
        self.assertEqual(plan["releases"][0]["tag"], "a-0-9999")

    def test_too_many_builds(self):
        text = HEADER + "".join(f'[[release]]\nrecipe = "a"\nversion = "{n}"\nnumber = 1\n' for n in range(129))
        self.refused(text, "one run takes 256")


class PlanCommandTest(unittest.TestCase):
    """The plan command against what GitHub's API answers."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name

    def plan(self, text, releases, refs):
        paths = {name: os.path.join(self.tmp, name) for name in ("builds.toml", "releases.json", "tags.json", "plan.json")}
        with open(paths["builds.toml"], "w", encoding="utf-8") as handle:
            handle.write(text)
        with open(paths["releases.json"], "w", encoding="utf-8") as handle:
            json.dump(releases, handle)
        with open(paths["tags.json"], "w", encoding="utf-8") as handle:
            json.dump([{"ref": ref} for ref in refs], handle)
        done = subprocess.run(
            [sys.executable, os.path.join(ROOT, "scripts", "builds.py"), "plan", "--list", paths["builds.toml"],
             "--releases", paths["releases.json"], "--tags", paths["tags.json"], "--out", paths["plan.json"]],
            capture_output=True,
            text=True,
            check=False,
        )
        plan = None
        if done.returncode == 0:
            with open(paths["plan.json"], encoding="utf-8") as handle:
                plan = json.load(handle)
        return done, plan

    def release(self, draft=False, extra=()):
        names = ["rtorrent-0.16.29-amd64", "rtorrent-0.16.29-arm64"]
        assets = [{"name": name + suffix} for name in names for suffix in builds.SUFFIXES]
        assets += [{"name": "checksums.txt"}] + [{"name": name} for name in extra]
        return {"tag_name": "rtorrent-0.16.29-2", "draft": draft, "assets": assets}

    def test_published(self):
        done, plan = self.plan(HEADER + RTORRENT, [self.release()], ["refs/tags/rtorrent-0.16.29-2"])
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(plan["published"], ["rtorrent-0.16.29-2"])
        self.assertEqual(plan["builds"], [])
        self.assertIn("published already", done.stdout)

    def test_draft_is_not_published(self):
        done, plan = self.plan(HEADER + RTORRENT, [self.release(draft=True)], [])
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(plan["published"], [])
        self.assertEqual(len(plan["builds"]), 2)

    def test_tag_without_a_release(self):
        done, _ = self.plan(HEADER + RTORRENT, [], ["refs/tags/rtorrent-0.16.29-2"])
        self.assertEqual(done.returncode, 1)
        self.assertIn("has a tag rtorrent-0.16.29-2", done.stderr)

    def test_other_tags_and_releases(self):
        other = dict(self.release(), tag_name="rtorrent-0.16.29-1")
        done, plan = self.plan(HEADER + RTORRENT, [other], ["refs/tags/rtorrent-0.16.29-1", "refs/tags/rtorrent-0.16.29-20"])
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(len(plan["builds"]), 2)

    def test_published_with_another_archive(self):
        done, _ = self.plan(HEADER + RTORRENT, [self.release(extra=["rtorrent-0.16.29-x-1-amd64.tar.gz"])], [])
        self.assertEqual(done.returncode, 1)
        self.assertIn("A published release is never changed", done.stderr)

    def test_host_build_published(self):
        assets = [{"name": name + suffix} for name in DELUGE_NAMES for suffix in builds.SUFFIXES] + [{"name": "checksums.txt"}]
        done, plan = self.plan(HEADER + DELUGE, [{"tag_name": "deluge-2.2.0-1", "draft": False, "assets": assets}], ["refs/tags/deluge-2.2.0-1"])
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(plan["published"], ["deluge-2.2.0-1"])

    def test_prints_the_runner(self):
        done, _ = self.plan(HEADER + DELUGE, [], [])
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("deluge-2.2.0-1: to build, 4 builds on the host builder", done.stdout)
        self.assertIn("  deluge-2.2.0-libtorrent-1.2-arm64-ubuntu-22.04 on ubuntu-22.04-arm", done.stdout)

    def test_nothing_published(self):
        done, plan = self.plan(HEADER, [], [])
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(plan["builds"], [])
        self.assertIn("nothing to build", done.stdout)


class SetTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = os.path.join(tmp.name, "out")
        with tempfile.TemporaryDirectory() as other:
            path = os.path.join(other, "builds.toml")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(HEADER + QBITTORRENT)
            commit, entries = builds.load_list(path)
        self.plan = builds.make_plan(commit, entries, {}, set())
        self.build = self.plan["builds"][0]

    def test_good_set(self):
        digest = write_set(self.dir, self.build)
        self.assertEqual(builds.check_set(self.dir, self.build, COMMIT), digest)

    def refused(self, message):
        with self.assertRaises(builds.Refused) as raised:
            builds.check_set(self.dir, self.build, COMMIT)
        self.assertIn(message, str(raised.exception))

    def test_manifest_fields(self):
        cases = {
            "schema": 2,
            "recipe": "other",
            "version": "5.3.0",
            "variants": {"libtorrent": "2.1"},
            "arch": "arm64",
            "file": "other.tar.gz",
            "sha256": "0" * 64,
            "size": 1,
            "build__builder": "host",
            "build__patches": [{"source": "qbittorrent", "file": "a.patch", "sha256": "0" * 64}],
            "brrito__commit": "f" * 40,
            "brrito__modified": True,
        }
        for field, value in cases.items():
            with self.subTest(field):
                write_set(self.dir, self.build, **{field: value})
                self.refused("the manifest's " + field.replace("__", "."))

    def test_host_build(self):
        plan = builds.make_plan(COMMIT, [builds.check_entry({"recipe": "deluge", "version": "2.2.0", "number": 1, "builder": "host"}, "x")], {}, set())
        build = plan["builds"][0]
        digest = write_set(self.dir, build)
        self.assertEqual(builds.check_set(self.dir, build, COMMIT), digest)

        cases = {
            "build__builder": ("container", "build.builder"),
            "build__release": ("ubuntu-24.04", "build.release"),
        }
        for field, (value, message) in cases.items():
            with self.subTest(field):
                write_set(self.dir, build, **{field: value})
                with self.assertRaises(builds.Refused) as raised:
                    builds.check_set(self.dir, build, COMMIT)
                self.assertIn("the manifest's " + message, str(raised.exception))

        with self.subTest("no release"):
            write_set(self.dir, build)
            path = os.path.join(self.dir, build["name"] + ".manifest.json")
            with open(path, encoding="utf-8") as handle:
                manifest = json.load(handle)
            del manifest["build"]["release"]
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(manifest, handle)
            with self.assertRaises(builds.Refused) as raised:
                builds.check_set(self.dir, build, COMMIT)
            self.assertIn("the manifest's build.release", str(raised.exception))

    def test_container_build_with_a_release(self):
        write_set(self.dir, self.build, build__release="ubuntu-22.04")
        self.refused("the manifest's build.release")

    def test_variant_the_entry_left_out(self):
        build = dict(self.build, variants={})
        build["name"] = "qbittorrent-5.3.1-amd64"
        write_set(self.dir, build, variants={"libtorrent": "2.1"})
        with self.assertRaises(builds.Refused) as raised:
            builds.check_set(self.dir, build, COMMIT)
        self.assertIn("the manifest's variants", str(raised.exception))

    def test_checksum_of_another_archive(self):
        write_set(self.dir, self.build, checksum="0" * 64 + "  " + self.build["name"] + ".tar.gz\n")
        self.refused("does not hold the sha256")

    def test_checksum_naming_another_file(self):
        digest = hashlib.sha256(b"archive").hexdigest()
        write_set(self.dir, self.build, checksum=f"{digest}  other.tar.gz\n")
        self.refused("does not hold the sha256")

    def test_file_missing(self):
        write_set(self.dir, self.build)
        os.remove(os.path.join(self.dir, self.build["name"] + ".manifest.json"))
        self.refused("expected the files")

    def test_file_too_many(self):
        write_set(self.dir, self.build)
        with open(os.path.join(self.dir, "extra"), "w", encoding="utf-8"):
            pass
        self.refused("expected the files")

    def test_symlink_for_a_file(self):
        write_set(self.dir, self.build)
        archive = os.path.join(self.dir, self.build["name"] + ".tar.gz")
        real = os.path.join(os.path.dirname(self.dir), "real")
        os.rename(archive, real)
        os.symlink(real, archive)
        self.refused("not a regular file")


class LibrariesTest(unittest.TestCase):
    """What a host build may need of the release's libraries."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = os.path.join(tmp.name, "a.tar.gz")

    def check(self, files, arch="amd64"):
        with open(self.archive, "wb") as handle:
            handle.write(tar_gz(files))
        builds.check_libraries(self.archive, arch)

    def refused(self, message, files, arch="amd64"):
        with self.assertRaises(builds.Refused) as raised:
            self.check(files, arch)
        self.assertIn(message, str(raised.exception))

    def test_needed_versions(self):
        self.assertEqual(builds.needed_versions(ELF), (62, {("GLIBCXX", (3, 4, 30)), ("CXXABI", (1, 3)), ("GLIBC", (2, 34))}))

    def test_oldest_release_has_them(self):
        self.check({"bin/a": ELF, "README": b"text", "lib/b.so": make_elf({"libgcc_s.so.1": ["GCC_12.0.0"], "libssl.so.3": ["OPENSSL_3.0.0"]})})
        self.check({"bin/a": make_elf(NEEDS, machine=183), "lib/b.so": make_elf({"libgcc_s.so.1": ["GCC_11.0"]}, machine=183)}, arch="arm64")

    def test_newer_than_the_oldest_release(self):
        cases = {
            "GLIBCXX_3.4.31": "needs GLIBCXX_3.4.31, and the oldest release brrito supports has GLIBCXX_3.4.30 on amd64",
            "GLIBCXX_3.5": "needs GLIBCXX_3.5,",
            "GLIBC_2.36": "needs GLIBC_2.36, and the oldest release brrito supports has GLIBC_2.35",
            "CXXABI_1.3.14": "needs CXXABI_1.3.14",
            "GCC_13.0.0": "needs GCC_13.0.0",
            "OPENSSL_3.2.0": "needs OPENSSL_3.2.0",
        }
        for version, message in cases.items():
            with self.subTest(version):
                self.refused(message, {"lib/libdemo.so": make_elf({"libc.so.6": ["GLIBC_2.2.5", version]})})

    def test_arm64_has_no_gcc_12(self):
        self.refused("needs GCC_12.0.0, and the oldest release brrito supports has GCC_11.0 on arm64", {"lib/a.so": make_elf({"libgcc_s.so.1": ["GCC_12.0.0"]}, machine=183)}, arch="arm64")

    def test_names_the_file(self):
        files = {"bin/sh": b"#!/bin/sh\n", "bin/a": ELF, "lib/libdemo.so": make_elf({"libc.so.6": ["GLIBC_2.38"]})}
        self.refused("lib/libdemo.so needs GLIBC_2.38", files)

    # A library's name is whatever the file says, and is not taken for a
    # version.
    def test_library_named_as_a_version(self):
        self.check({"bin/a": make_elf({"GLIBC_2.99": ["GLIBC_2.2.5"], "liby\u00ff.so": ["GLIBCXX_3.4"]})})

    def test_another_machine(self):
        self.refused("bin/a is an ELF file for machine 183, not for amd64", {"bin/a": make_elf(NEEDS, machine=183)})

    def test_unreadable_elf(self):
        cases = {
            "32-bit": (make_elf(NEEDS, ident=b"\x01\x01"), "not a 64-bit little-endian ELF file"),
            "big-endian": (make_elf(NEEDS, ident=b"\x02\x02"), "not a 64-bit little-endian ELF file"),
            "truncated": (ELF[:-20], "could not read the ELF file bin/a"),
            "header alone": (ELF[:20], "could not read the ELF file bin/a"),
            "no sections": (ELF[:0x3C] + b"\0\0" + ELF[0x3E:], "it has no section headers"),
        }
        for name, (data, message) in cases.items():
            with self.subTest(name):
                self.refused(message, {"bin/a": data})

    def test_entries_that_loop(self):
        elf = bytearray(make_elf({"libc.so.6": ["GLIBC_2.34"]}))
        verneed_at = 64 + len(b"\0libc.so.6\0GLIBC_2.34\0")
        # sh_info counts 2^32-1 entries, and the one entry says it is the
        # last.
        assert struct.unpack_from("<I", elf, verneed_at + 12) == (0,)
        struct.pack_into("<I", elf, len(elf) - 64 + 44, 0xFFFFFFFF)
        self.check({"bin/a": bytes(elf)})

    def test_links_and_directories_are_not_read(self):
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode="w:gz") as tar:
            for name, kind in (("lib", tarfile.DIRTYPE), ("lib/a.so", tarfile.SYMTYPE), ("lib/b.so", tarfile.LNKTYPE)):
                info = tarfile.TarInfo(name)
                info.type = kind
                info.linkname = "/usr/lib/x86_64-linux-gnu/libc.so.6"
                tar.addfile(info)
            info = tarfile.TarInfo("bin/a")
            info.size = len(ELF)
            tar.addfile(info, io.BytesIO(ELF))
        with open(self.archive, "wb") as handle:
            handle.write(data.getvalue())
        builds.check_libraries(self.archive, "amd64")

    def test_nothing_to_check(self):
        self.refused("holds no program or library to check", {"bin/a": b"#!/bin/sh\n"})

    def test_not_an_archive(self):
        with open(self.archive, "wb") as handle:
            handle.write(b"archive")
        with self.assertRaises(builds.Refused) as raised:
            builds.check_libraries(self.archive, "amd64")
        self.assertIn("could not read a.tar.gz", str(raised.exception))


class CollectTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.artifacts = os.path.join(self.tmp, "artifacts")
        self.out = os.path.join(self.tmp, "releases")
        path = os.path.join(self.tmp, "builds.toml")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(HEADER + QBITTORRENT + RTORRENT + DELUGE)
        commit, entries = builds.load_list(path)
        self.plan = builds.make_plan(commit, entries, {}, set())
        os.mkdir(self.artifacts)

    def write_all(self, skip=()):
        for build in self.plan["builds"]:
            if build["artifact"] not in skip:
                write_set(os.path.join(self.artifacts, build["artifact"]), build, content=build["name"].encode())

    def collect(self, current=HEADER + QBITTORRENT + RTORRENT + DELUGE):
        path = os.path.join(self.tmp, "current.toml")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(current)
        return subprocess.run(
            [sys.executable, os.path.join(ROOT, "scripts", "builds.py"), "collect", "--plan", json.dumps(self.plan), "--list", path, "--artifacts", self.artifacts, "--out", self.out],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_collect(self):
        self.write_all()
        done = self.collect()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(sorted(os.listdir(self.out)), ["deluge-2.2.0-1", "qbittorrent-5.3.1-1", "rtorrent-0.16.29-2"])

        release = os.path.join(self.out, "rtorrent-0.16.29-2")
        self.assertEqual(
            sorted(os.listdir(release)),
            [
                "checksums.txt",
                "notes.md",
                "rtorrent-0.16.29-amd64.manifest.json",
                "rtorrent-0.16.29-amd64.tar.gz",
                "rtorrent-0.16.29-amd64.tar.gz.sha256",
                "rtorrent-0.16.29-arm64.manifest.json",
                "rtorrent-0.16.29-arm64.tar.gz",
                "rtorrent-0.16.29-arm64.tar.gz.sha256",
            ],
        )
        with open(os.path.join(release, "checksums.txt"), encoding="utf-8") as handle:
            lines = handle.read().splitlines()
        self.assertEqual([line.split("  ")[1] for line in lines], [
            "rtorrent-0.16.29-amd64.manifest.json",
            "rtorrent-0.16.29-amd64.tar.gz",
            "rtorrent-0.16.29-arm64.manifest.json",
            "rtorrent-0.16.29-arm64.tar.gz",
        ])
        check = subprocess.run(["sha256sum", "--check", "--strict", "checksums.txt"], cwd=release, capture_output=True, check=False)
        self.assertEqual(check.returncode, 0, check.stderr)
        for name in os.listdir(release):
            if name.endswith(".sha256"):
                check = subprocess.run(["sha256sum", "--check", "--strict", name], cwd=release, capture_output=True, check=False)
                self.assertEqual(check.returncode, 0, check.stderr)

        with open(os.path.join(self.out, "qbittorrent-5.3.1-1", "notes.md"), encoding="utf-8") as handle:
            notes = handle.read()
        self.assertIn("qbittorrent 5.3.1, release 1.", notes)
        self.assertIn("| libtorrent=1.2 | arm64 | `qbittorrent-5.3.1-libtorrent-1.2-arm64.tar.gz` |", notes)
        self.assertIn(COMMIT, notes)
        self.assertIn("on the container builder", notes)

        release = os.path.join(self.out, "deluge-2.2.0-1")
        self.assertEqual(
            sorted(os.listdir(release)),
            sorted(["checksums.txt", "notes.md"] + [name + suffix for name in DELUGE_NAMES for suffix in builds.SUFFIXES]),
        )
        with open(os.path.join(release, "checksums.txt"), encoding="utf-8") as handle:
            lines = handle.read().splitlines()
        self.assertEqual(
            [line.split("  ")[1] for line in lines],
            sorted(name + suffix for name in DELUGE_NAMES for suffix in (".manifest.json", ".tar.gz")),
        )
        check = subprocess.run(["sha256sum", "--check", "--strict", "checksums.txt"], cwd=release, capture_output=True, check=False)
        self.assertEqual(check.returncode, 0, check.stderr)
        with open(os.path.join(release, "notes.md"), encoding="utf-8") as handle:
            notes = handle.read()
        self.assertIn("on the host builder on ubuntu-22.04", notes)
        self.assertIn("| libtorrent=2.1 | arm64 | `deluge-2.2.0-libtorrent-2.1-arm64-ubuntu-22.04.tar.gz` |", notes)

    def test_list_changed_since_the_plan(self):
        self.write_all()
        cases = {
            "entry gone": (HEADER + QBITTORRENT + DELUGE, "no longer names rtorrent-0.16.29-2"),
            "builder dropped": (HEADER + QBITTORRENT + RTORRENT + DELUGE.replace('builder  = "host"\n', ""), "no longer names deluge-2.2.0-1"),
            "variant added": (HEADER + RTORRENT + DELUGE + QBITTORRENT.replace("}]\n", '}, { libtorrent = "2.2" }]\n'), "no longer names qbittorrent-5.3.1-1"),
            "commit moved": (HEADER.replace(COMMIT, "f" * 40) + QBITTORRENT + RTORRENT + DELUGE, "now builds with brrito at"),
        }
        for name, (current, message) in cases.items():
            with self.subTest(name):
                done = self.collect(current)
                self.assertEqual(done.returncode, 1)
                self.assertIn(message, done.stderr)
                self.assertFalse(os.path.exists(self.out))

    def test_list_with_more_entries(self):
        self.write_all()
        more = '[[release]]\nrecipe = "a"\nversion = "1"\nnumber = 1\n'
        done = self.collect(HEADER + QBITTORRENT + RTORRENT + DELUGE + more)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_one_architecture_missing(self):
        self.write_all(skip={"build-rtorrent-0.16.29-2-rtorrent-0.16.29-arm64"})
        done = self.collect()
        self.assertEqual(done.returncode, 1)
        self.assertIn("missing build-rtorrent-0.16.29-2-rtorrent-0.16.29-arm64", done.stderr)
        self.assertFalse(os.path.exists(self.out))

    def test_build_not_in_the_plan(self):
        self.write_all()
        os.mkdir(os.path.join(self.artifacts, "build-other"))
        done = self.collect()
        self.assertEqual(done.returncode, 1)
        self.assertIn("not in the plan build-other", done.stderr)

    def test_build_of_another_commit(self):
        self.write_all()
        build = self.plan["builds"][0]
        write_set(os.path.join(self.artifacts, build["artifact"]), build, commit="f" * 40)
        done = self.collect()
        self.assertEqual(done.returncode, 1)
        self.assertIn("the manifest's brrito.commit", done.stderr)

    def test_archive_changed_after_its_build(self):
        self.write_all()
        build = self.plan["builds"][0]
        with open(os.path.join(self.artifacts, build["artifact"], build["name"] + ".tar.gz"), "ab") as handle:
            handle.write(b"more")
        done = self.collect()
        self.assertEqual(done.returncode, 1)
        self.assertIn("does not hold the sha256", done.stderr)


class BuildTest(unittest.TestCase):
    """The build command against a stand-in for brrito."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.out = os.path.join(self.tmp, "out")
        self.build = {
            "tag": "a-1.0-1",
            "recipe": "a",
            "version": "1.0",
            "variants": {"x": "1"},
            "arch": "amd64",
            "builder": "container",
            "release": "",
            "runner": "ubuntu-24.04",
            "name": "a-1.0-x-1-amd64",
            "artifact": "build-a-1.0-1-a-1.0-x-1-amd64",
        }

    def run_build(self, script, env=None):
        brrito = os.path.join(self.tmp, "brrito")
        with open(brrito, "w", encoding="utf-8") as handle:
            handle.write("#!/usr/bin/env python3\nimport json, os, sys\nargs = sys.argv[1:]\nout = args[args.index('--out-dir') + 1]\n" + script)
        os.chmod(brrito, 0o755)
        return subprocess.run(
            [sys.executable, os.path.join(ROOT, "scripts", "builds.py"), "build", "--build", json.dumps(self.build), "--commit", COMMIT, "--brrito", brrito, "--out-dir", self.out, "--sudo", ""],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )

    def writer(self, compiled=True, result="", **change):
        return (
            f"sys.path.insert(0, {os.path.dirname(os.path.abspath(__file__))!r})\n"
            "from builds_test import write_set\n"
            f"build = {self.build!r}\n"
            f"digest = write_set(out, build, **{change!r})\n"
            "name = os.path.join(out, build['name'])\n"
            "print(json.dumps({'type': 'build'}))\n"
            f"result = {{'id': 'x', 'compiled': {compiled!r}, 'archive': name + '.tar.gz', 'checksum': name + '.tar.gz.sha256', "
            "'manifest': name + '.manifest.json', 'sha256': digest, 'size': 7}\n"
            f"{result}\n"
            "print(json.dumps(result))\n"
        )

    def test_arguments(self):
        done = self.run_build("print(json.dumps(args))\nsys.exit(3)\n")
        self.assertEqual(done.returncode, 1)
        self.assertIn("exit status 3", done.stderr)
        args = json.loads(done.stdout.splitlines()[-1])
        self.assertEqual(args, ["build", "a", "--version", "1.0", "--set", "x=1", "--arch", "amd64", "--out-dir", self.out, "--output", "json"])

    def host(self):
        self.build.update(builder="host", release="ubuntu-22.04", runner="ubuntu-22.04", name="a-1.0-x-1-amd64-ubuntu-22.04")
        self.build["artifact"] = "build-a-1.0-1-" + self.build["name"]

    def test_host_arguments(self):
        self.host()
        done = self.run_build("print(json.dumps(args))\nsys.exit(3)\n")
        args = json.loads(done.stdout.splitlines()[-1])
        self.assertEqual(
            args,
            ["build", "a", "--version", "1.0", "--set", "x=1", "--set", "builder=host", "--arch", "amd64", "--out-dir", self.out, "--output", "json"],
        )

    def test_host_compiled(self):
        self.host()
        done = self.run_build(self.writer(content=tar_gz({"bin/a": ELF})))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("ELF files read: 1. None needs", done.stdout)

    def test_host_build_with_newer_libraries(self):
        self.host()
        done = self.run_build(self.writer(content=tar_gz({"bin/a": make_elf({"libstdc++.so.6": ["GLIBCXX_3.4.32"]})})))
        self.assertEqual(done.returncode, 1)
        self.assertIn("bin/a needs GLIBCXX_3.4.32", done.stderr)

    def test_host_build_named_as_a_container_one(self):
        self.host()
        done = self.run_build(self.writer(content=tar_gz({"bin/a": ELF}), build__release=""))
        self.assertEqual(done.returncode, 1)
        self.assertIn("the manifest's build.release", done.stderr)

    # A container build's archive is not read: here it is no tar at all.
    def test_container_build_is_not_read(self):
        done = self.run_build(self.writer())
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn("ELF files read", done.stdout)

    # The host builds run on Ubuntu 22.04, whose Python is 3.10 and has no
    # tomllib.
    def test_without_tomllib(self):
        blocked = os.path.join(self.tmp, "blocked")
        os.mkdir(blocked)
        with open(os.path.join(blocked, "tomllib.py"), "w", encoding="utf-8") as handle:
            handle.write("raise ImportError('no tomllib before Python 3.11')\n")
        self.host()
        env = dict(os.environ, PYTHONPATH=blocked)
        done = subprocess.run(
            [sys.executable, os.path.join(ROOT, "scripts", "builds.py"), "plan", "--out", os.devnull, "--list", os.path.join(ROOT, "builds.toml")],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        self.assertEqual(done.returncode, 1)
        self.assertIn("needs Python 3.11 or later", done.stderr)

        done = self.run_build(self.writer(content=tar_gz({"bin/a": ELF})), env=env)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_compiled(self):
        done = self.run_build(self.writer())
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_taken_from_the_store(self):
        done = self.run_build(self.writer(compiled=False))
        self.assertEqual(done.returncode, 1)
        self.assertIn("did not compile", done.stderr)

    def test_result_without_compiled(self):
        done = self.run_build(self.writer(result="del result['compiled']"))
        self.assertEqual(done.returncode, 1)
        self.assertIn("did not compile", done.stderr)

    def test_result_naming_another_file(self):
        done = self.run_build(self.writer(result="result['archive'] = '/tmp/other.tar.gz'"))
        self.assertEqual(done.returncode, 1)
        self.assertIn("wrote its archive to /tmp/other.tar.gz", done.stderr)

    def test_result_with_another_sha256(self):
        done = self.run_build(self.writer(result="result['sha256'] = '0' * 64"))
        self.assertEqual(done.returncode, 1)
        self.assertIn("reported the sha256", done.stderr)

    def test_modified_brrito(self):
        done = self.run_build(self.writer(brrito__modified=True))
        self.assertEqual(done.returncode, 1)
        self.assertIn("brrito.modified", done.stderr)

    def test_no_result(self):
        done = self.run_build("print('built')\n")
        self.assertEqual(done.returncode, 1)
        self.assertIn("did not end with its result", done.stderr)

    def test_directory_in_use(self):
        os.mkdir(self.out)
        with open(os.path.join(self.out, "old"), "w", encoding="utf-8"):
            pass
        done = self.run_build(self.writer())
        self.assertEqual(done.returncode, 1)
        self.assertIn("is not empty", done.stderr)


if __name__ == "__main__":
    unittest.main()
