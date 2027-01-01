"""Release inputs select objects by event or immutable tag, not caller-supplied IDs."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
RESOLVE = ROOT / "tools/release/release-source.sh"
TAG = "v1.2.3"


@unittest.skipUnless(sys.platform.startswith("linux"), "release jobs run on Linux")
class SourceSelectionTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.repo = Path(directory.name)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "ci@example.invalid")
        self.git("config", "user.name", "fixture")
        (self.repo / "tracked.txt").write_text("release", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "release")
        self.old = self.git("rev-parse", "HEAD")
        self.git("tag", "-am", "release", TAG)
        (self.repo / "tracked.txt").write_text("main", encoding="utf-8")
        self.git("commit", "-qam", "main")
        self.main = self.git("rev-parse", "HEAD")
        self.git("update-ref", "refs/remotes/origin/main", self.main)

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, text=True).strip()

    def resolve(self, mode="recover", expected=None, use="resolve", *, event="workflow_dispatch",
                ref="refs/heads/main", event_sha=None, tag=TAG, ok=True):
        result = subprocess.run(
            ["bash", str(RESOLVE), mode, tag, expected or self.old, use],
            cwd=self.repo, env={**os.environ, "DEFAULT_BRANCH": "main", "GITHUB_EVENT_NAME": event,
                                "GITHUB_REF": ref, "GITHUB_SHA": event_sha or self.main},
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode == 0, ok, result.stdout + result.stderr)
        return result.stdout.strip()

    def test_recovery_reads_annotated_tag_as_objects_only(self):
        self.assertEqual(self.resolve(), self.old)
        self.resolve(use="objects")
        self.assertFalse((self.repo / "source/tracked.txt").exists())
        self.assertEqual(self.git("-C", "source", "show", "HEAD:tracked.txt"), "release")
        self.assertEqual(self.git("rev-parse", "HEAD"), self.main)

    def test_event_selected_pr_executes_exact_tree_in_tests_only(self):
        self.resolve("preview", self.main, "tests", event="pull_request", ref="refs/pull/8/merge")
        self.assertEqual((self.repo / "source/tracked.txt").read_text(), "main")
        self.resolve("preview", self.old, event="pull_request", ref="refs/pull/8/merge", ok=False)

    def test_push_checks_lightweight_tag_and_event_commit(self):
        self.git("tag", "-f", TAG, self.main)
        self.assertEqual(self.resolve("release", self.main, event="push", ref=f"refs/tags/{TAG}"), self.main)
        self.resolve("release", self.main, event="push", ref="refs/tags/v0.9.9", ok=False)
        self.resolve("release", self.old, event="push", ref=f"refs/tags/{TAG}", event_sha=self.old, ok=False)

    def test_recovery_requires_tag_main_and_dispatch_snapshot_to_agree(self):
        self.resolve(expected=self.main, ok=False)
        self.resolve(ref="refs/heads/other", ok=False)
        self.resolve(tag="refs/heads/main", ok=False)
        self.git("checkout", "-q", "--detach", self.old)
        self.git("commit", "--allow-empty", "-qm", "side")
        side = self.git("rev-parse", "HEAD")
        self.git("tag", "-f", TAG, side)
        self.git("checkout", "-q", "main")
        self.resolve(expected=side, ok=False)
        # A later default branch update cannot retroactively authorize this run.
        self.git("update-ref", "refs/remotes/origin/main", side)
        self.resolve(expected=side, ok=False)
        self.assertFalse((self.repo / "source").exists())


class SourceJobBoundariesTest(unittest.TestCase):
    def test_historical_tests_cannot_modify_publisher_workspace(self):
        workflow = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())
        release = workflow["jobs"]
        self.assertIn("source_tests", release["build"]["needs"])
        test = release["source_tests"]
        self.assertEqual(test.get("permissions", workflow["permissions"]), {"contents": "read"})
        self.assertTrue(all("secrets." not in str(step) for step in test["steps"]))
        self.assertFalse(any("upload-artifact@" in s.get("uses", "") for s in test["steps"]))
        for name in ("source_tests", "build", "prepare_receipt", "publish_release"):
            with self.subTest(job=name):
                steps = release[name]["steps"]
                checkout, = [s["with"] for s in steps if s.get("uses", "").startswith("actions/checkout@")]
                self.assertNotIn("ref", checkout)
                self.assertEqual(checkout["fetch-depth"], 0)
                self.assertFalse(checkout["persist-credentials"])
                materializer, = [s for s in steps if "release-source.sh" in s.get("run", "")]
                self.assertTrue(materializer["run"].endswith(" tests" if name == "source_tests" else " objects"))
        writer = release["publish_release"]
        self.assertNotIn("GH_TOKEN", writer["env"])
        self.assertEqual([s["name"] for s in writer["steps"] if "GH_TOKEN" in s.get("env", {})],
                         ["Stage, read back and publish verified release"])

    def test_release_has_no_shared_cache_access(self):
        workflow = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())
        self.assertEqual(workflow["cache-mode"], "none")
        self.assertTrue(all("cache-mode" not in job for job in workflow["jobs"].values()))
        docker = yaml.safe_load((ROOT / ".github/workflows/docker.yml").read_text())
        for job in docker["jobs"].values():
            for step in job.get("steps", []):
                if step.get("uses", "").startswith("docker/setup-buildx-action@"):
                    self.assertEqual(step["with"]["cache-binary"], "${{ github.event_name == 'pull_request' }}")
                if step.get("uses", "").startswith("docker/build-push-action@"):
                    for key in ("cache-from", "cache-to"):
                        self.assertIn("github.event_name == 'pull_request' &&", step["with"][key])
                        self.assertIn("|| ''", step["with"][key])
