import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from builds_test import COMMIT, HEADER, RTORRENT, write_set  # noqa: E402

sys.path.insert(0, os.path.join(ROOT, "scripts"))

import builds  # noqa: E402

TAG = "rtorrent-0.16.29-2"
SHA = "a" * 40


class PublishTest(unittest.TestCase):
    """publish.sh against the stand-in for gh in this directory."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.stub = os.path.join(self.tmp, "stub")
        os.mkdir(self.stub)
        self.save({"releases": [], "tags": [], "next": 100})

        bin_dir = os.path.join(self.tmp, "bin")
        os.mkdir(bin_dir)
        os.symlink(os.path.join(ROOT, "test", "gh"), os.path.join(bin_dir, "gh"))
        self.env = dict(
            os.environ,
            PATH=bin_dir + os.pathsep + os.environ["PATH"],
            GH_STUB=self.stub,
            GITHUB_REPOSITORY="autobrr/brrito-builds",
            GITHUB_SHA=SHA,
        )

        path = os.path.join(self.tmp, "builds.toml")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(HEADER + RTORRENT)
        commit, entries = builds.load_list(path)
        plan = builds.make_plan(commit, entries, {}, set())
        artifacts = os.path.join(self.tmp, "artifacts")
        for build in plan["builds"]:
            write_set(os.path.join(artifacts, build["artifact"]), build, content=build["name"].encode())
        self.releases = os.path.join(self.tmp, "releases")
        subprocess.run(
            [sys.executable, os.path.join(ROOT, "scripts", "builds.py"), "collect", "--plan", json.dumps(plan), "--artifacts", artifacts, "--out", self.releases],
            check=True,
            capture_output=True,
        )
        self.dir = os.path.join(self.releases, TAG)

    def save(self, state):
        with open(os.path.join(self.stub, "state.json"), "w", encoding="utf-8") as handle:
            json.dump(state, handle)

    def state(self):
        with open(os.path.join(self.stub, "state.json"), encoding="utf-8") as handle:
            return json.load(handle)

    def calls(self):
        path = os.path.join(self.stub, "calls.log")
        if not os.path.exists(path):
            return ""
        with open(path, encoding="utf-8") as handle:
            return handle.read()

    def publish(self, **env):
        return subprocess.run(
            [os.path.join(ROOT, "scripts", "publish.sh"), TAG, self.dir],
            env=dict(self.env, **env),
            capture_output=True,
            text=True,
            check=False,
        )

    def test_publish(self):
        done = self.publish()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(f"published https://example.invalid/{TAG}", done.stdout)

        (release,) = self.state()["releases"]
        self.assertFalse(release["draft"])
        self.assertEqual(release["target"], SHA)
        self.assertEqual(
            sorted(asset["name"] for asset in release["assets"]),
            [
                "checksums.txt",
                "rtorrent-0.16.29-amd64.manifest.json",
                "rtorrent-0.16.29-amd64.tar.gz",
                "rtorrent-0.16.29-amd64.tar.gz.sha256",
                "rtorrent-0.16.29-arm64.manifest.json",
                "rtorrent-0.16.29-arm64.tar.gz",
                "rtorrent-0.16.29-arm64.tar.gz.sha256",
            ],
        )

    def assert_untouched(self, before):
        self.assertEqual(self.state(), before)
        self.assertNotIn("release create", self.calls())
        self.assertNotIn("DELETE", self.calls())
        self.assertNotIn("PATCH", self.calls())

    def test_published_release_is_never_replaced(self):
        before = {"releases": [{"id": 1, "tag_name": TAG, "draft": False, "assets": []}], "tags": [TAG], "next": 100}
        self.save(before)
        done = self.publish()
        self.assertEqual(done.returncode, 1)
        self.assertIn("is published already with other files, and a published release is never replaced", done.stderr)
        self.assert_untouched(before)

    def test_second_try_after_this_run_published(self):
        self.assertEqual(self.publish().returncode, 0)
        before = self.state()
        os.remove(os.path.join(self.stub, "calls.log"))
        done = self.publish()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("is published already with the files of this run", done.stdout)
        self.assert_untouched(before)

    def test_published_release_of_another_build(self):
        self.assertEqual(self.publish().returncode, 0)
        before = self.state()
        os.remove(os.path.join(self.stub, "calls.log"))
        for name in ("rtorrent-0.16.29-amd64.tar.gz", "rtorrent-0.16.29-amd64.tar.gz.sha256", "checksums.txt"):
            with self.subTest(name):
                path = os.path.join(self.dir, name)
                with open(path, "rb") as handle:
                    data = handle.read()
                with open(path, "wb") as handle:
                    handle.write(data[::-1])
                done = self.publish()
                with open(path, "wb") as handle:
                    handle.write(data)
                self.assertEqual(done.returncode, 1)
                self.assertIn("never replaced", done.stderr)
                self.assert_untouched(before)

    def test_failed_call_publishes_nothing(self):
        calls = [
            "GET repos/autobrr/brrito-builds/releases",
            "git/matching-refs",
            "release create",
            "/assets",
            "releases/assets/",
            "PATCH",
        ]
        for call in calls:
            with self.subTest(call):
                self.save({"releases": [], "tags": [], "next": 100})
                done = self.publish(GH_STUB_FAIL=call)
                self.assertEqual(done.returncode, 1)
                self.assertNotIn("published", done.stdout)
                self.assertEqual(self.state()["tags"], [])
                self.assertTrue(all(release["draft"] for release in self.state()["releases"]))

    def test_release_that_is_no_draft_after_making_it(self):
        done = self.publish(GH_STUB_NO_DRAFT="1")
        self.assertEqual(done.returncode, 1)
        self.assertNotIn("PATCH", self.calls())

    def test_draft_that_stays_a_draft(self):
        done = self.publish(GH_STUB_NO_PUBLISH="1")
        self.assertEqual(done.returncode, 1)
        self.assertIn("was not published", done.stderr)

    def test_published_release_beside_a_draft(self):
        before = {
            "releases": [
                {"id": 1, "tag_name": TAG, "draft": True, "assets": []},
                {"id": 2, "tag_name": TAG, "draft": False, "assets": []},
            ],
            "tags": [TAG],
            "next": 100,
        }
        self.save(before)
        done = self.publish()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(self.state(), before)

    def test_tag_without_a_release(self):
        self.save({"releases": [], "tags": [TAG], "next": 100})
        done = self.publish()
        self.assertEqual(done.returncode, 1)
        self.assertIn(f"has a tag {TAG} and no release", done.stderr)
        self.assertNotIn("release create", self.calls())

    def test_longer_tag_is_another_tag(self):
        self.save({"releases": [{"id": 1, "tag_name": TAG + "0", "draft": False, "assets": []}], "tags": [TAG + "0"], "next": 100})
        done = self.publish()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(len(self.state()["releases"]), 2)

    def test_draft_of_a_failed_run_is_made_again(self):
        self.save({"releases": [{"id": 1, "tag_name": TAG, "draft": True, "assets": [{"id": 2, "name": "half", "size": 1}]}], "tags": [], "next": 100})
        done = self.publish()
        self.assertEqual(done.returncode, 0, done.stderr)
        (release,) = self.state()["releases"]
        self.assertNotEqual(release["id"], 1)
        self.assertFalse(release["draft"])
        self.assertEqual(len(release["assets"]), 7)

    def test_renamed_file_stays_a_draft(self):
        done = self.publish(GH_STUB_RENAME="0.16.29=0.16.29.x")
        self.assertEqual(done.returncode, 1)
        self.assertIn("are not the ones of this run once uploaded", done.stderr)
        (release,) = self.state()["releases"]
        self.assertTrue(release["draft"])
        self.assertEqual(self.state()["tags"], [])

    def test_file_changed_in_the_upload_stays_a_draft(self):
        for suffix in (".tar.gz", ".tar.gz.sha256", ".manifest.json", "checksums.txt"):
            with self.subTest(suffix):
                self.save({"releases": [], "tags": [], "next": 100})
                done = self.publish(GH_STUB_CORRUPT=suffix)
                self.assertEqual(done.returncode, 1)
                self.assertIn("differs from the one of this run", done.stderr)
                (release,) = self.state()["releases"]
                self.assertTrue(release["draft"])

    def test_not_a_collected_release(self):
        os.remove(os.path.join(self.dir, "checksums.txt"))
        done = self.publish()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(self.calls(), "")


if __name__ == "__main__":
    unittest.main()
