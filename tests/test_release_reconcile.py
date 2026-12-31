"""Release receipts, shared latest alias and interrupted publication recovery."""
from __future__ import annotations

import importlib.util
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "tools/release/reconcile.py"
SPEC = importlib.util.spec_from_file_location("release_reconcile", MODULE)
assert SPEC and SPEC.loader
R = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = R
SPEC.loader.exec_module(R)

IMAGE = "fixture/angemedia"
TAGS = ["v1.0.0", "v1.0.1", "v1.0.2"]
SHAS = {tag: str(i + 1) * 40 for i, tag in enumerate(TAGS)}
DIGESTS = {tag: "sha256:" + str(i + 1) * 64 for i, tag in enumerate(TAGS)}


class FakeRegistry:
    """Model three immutable releases and one intentionally mutable alias."""

    def __init__(self):
        self.current = TAGS[0]
        self.latest = ""
        self.writes = []
        self.verifications = []
        self.downloads = []
        self.on_write = None
        self.bad_readback = False
        self.mismatch = False

    def command(self, *args):
        if args[:3] == ("gh", "release", "view"):
            tag = self.current if args[3] == "--json" else args[3]
            return json.dumps({
                "tagName": tag, "isDraft": False, "isPrerelease": "-" in tag,
                "body": f"Docker (linux/amd64, linux/arm64): `{IMAGE}:{tag}` · `{IMAGE}@{DIGESTS[tag]}`",
            })
        if args[:2] == ("git", "ls-remote"):
            for tag in TAGS:
                if "refs/tags/" + tag in args:
                    return f"{SHAS[tag]}\trefs/tags/{tag}"
        if args[0] == "bash":
            _, _, mode, image, value, *extra = args
            assert image == IMAGE
            if mode == "lookup":
                if value == "latest":
                    return self.latest
                return ("sha256:" + "f" * 64) if self.mismatch else DIGESTS[value]
            assert mode == "verify"
            sha, tag = extra
            assert sha == SHAS[tag] and value == DIGESTS[tag]
            self.verifications.append(tag)
            return ""
        if args[:5] == ("docker", "buildx", "imagetools", "create", "--tag"):
            assert args[5] == IMAGE + ":latest"
            assert args[6].startswith(IMAGE + "@sha256:")
            if self.on_write:
                self.on_write()
            digest = args[6].split("@")[1]
            self.writes.append(digest)
            self.latest = "" if self.bad_readback else digest
            return ""
        raise AssertionError(f"unexpected command: {args!r}")

    def validate_downloads(self, receipt, sha):
        assert sha == SHAS[receipt.tag] and receipt.digest == DIGESTS[receipt.tag]
        self.downloads.append(receipt.tag)


class ReconcileReleaseTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeRegistry()
        for name in ("command", "validate_downloads"):
            patcher = patch.object(R, name, getattr(self.fake, name))
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_publication_moves_twice_during_old_writer(self):
        f = self.fake
        f.on_write = lambda: setattr(f, "current", TAGS[min(TAGS.index(f.current) + 1, 2)])
        R.reconcile_latest(IMAGE)
        self.assertEqual(f.latest, DIGESTS[TAGS[2]])
        self.assertEqual(f.writes, [DIGESTS[t] for t in TAGS])
        self.assertEqual(f.verifications, TAGS)

    def test_pending_jobs_superseded_and_idempotent(self):
        f = self.fake
        f.current = TAGS[2]  # both earlier pending jobs disappeared
        f.latest = DIGESTS[TAGS[0]]
        R.reconcile_latest(IMAGE)
        R.reconcile_latest(IMAGE)
        self.assertEqual(f.writes, [DIGESTS[TAGS[2]]])

    def test_wrong_latest_readback_is_not_success(self):
        self.fake.bad_readback = True
        with self.assertRaisesRegex(RuntimeError, "rerun the reconciliation"):
            R.reconcile_latest(IMAGE)
        self.assertEqual(len(self.fake.writes), 3)

    def test_version_receipt_mismatch_never_relabels(self):
        self.fake.mismatch = True
        with self.assertRaisesRegex(RuntimeError, "recorded digest differ"):
            R.reconcile_latest(IMAGE)
        self.assertEqual(self.fake.writes, [])
        self.assertEqual(self.fake.downloads, [])

    def test_publication_receipt_loss_readonly_recovery(self):
        tag = TAGS[1]
        R.verify_public(IMAGE, tag, DIGESTS[tag], SHAS[tag])
        self.assertEqual(self.fake.downloads, [tag])
        self.assertEqual(self.fake.writes, [])
        with self.assertRaisesRegex(RuntimeError, "another image"):
            R.verify_public(IMAGE, tag, DIGESTS[TAGS[0]], SHAS[tag])
        with self.assertRaisesRegex(RuntimeError, "checked-out commit"):
            R.verify_public(IMAGE, tag, DIGESTS[tag], SHAS[TAGS[0]])
        self.assertEqual(self.fake.downloads, [tag])
        self.assertEqual(self.fake.writes, [])

    def test_pre_release_never_promotes(self):
        with patch.object(R, "command", return_value=json.dumps({
            "tagName": "v3.0.0-beta.1", "isDraft": False, "isPrerelease": True, "body": "",
        })):
            with self.assertRaisesRegex(RuntimeError, "stable"):
                R.reconcile_latest(IMAGE)
        self.assertEqual(self.fake.writes, [])

    def test_annotated_tag_peels_to_commit(self):
        tag = TAGS[0]
        with patch.object(R, "command", return_value=f"{'a' * 40}\trefs/tags/{tag}\n{'b' * 40}\trefs/tags/{tag}^{{}}"):
            self.assertEqual(R.source_commit(tag), "b" * 40)

    def test_duplicate_receipt_rejected(self):
        with patch.object(R, "command", return_value=json.dumps({
            "tagName": TAGS[0], "isDraft": False, "isPrerelease": False,
            "body": (f"Docker (linux/amd64, linux/arm64): `{IMAGE}:{TAGS[0]}` · `{IMAGE}@{DIGESTS[TAGS[0]]}`\n") * 2,
        })):
            with self.assertRaisesRegex(RuntimeError, "ambiguous"):
                R.reconcile_latest(IMAGE)
        self.assertEqual(self.fake.writes, [])


class ArchiveReceiptTest(unittest.TestCase):
    @staticmethod
    def bundle(path, *files):
        with tarfile.open(path, "w:gz") as archive:
            for name, data, mode in files:
                member = tarfile.TarInfo(name)
                member.size = len(data)
                member.mode = mode
                archive.addfile(member, io.BytesIO(data))

    def test_inventory_ignores_tar_header_and_umask_not_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp) / "a", Path(tmp) / "b"
            self.bundle(a, ("skill/hello.md", b"hello", 0o664))
            self.bundle(b, ("./hello.md", b"hello", 0o644))
            self.assertEqual(R.archive_inventory(a, "skill"), R.archive_inventory(b))
            self.bundle(b, ("hello.md", b"edited", 0o644))
            self.assertNotEqual(R.archive_inventory(a, "skill"), R.archive_inventory(b))
            self.bundle(b, ("hello.md", b"hello", 0o755))
            self.assertNotEqual(R.archive_inventory(a, "skill"), R.archive_inventory(b))

    def test_inventory_rejects_duplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "p"
            self.bundle(p, ("hello.md", b"a", 0o644), ("./hello.md", b"b", 0o644))
            with self.assertRaisesRegex(RuntimeError, "Duplicate"):
                R.archive_inventory(p)


class ReleaseWorkflowContractTest(unittest.TestCase):
    def test_single_shared_lock_and_recovery_path(self):
        flow = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text("utf8"))
        # PyYAML follows YAML 1.1 (unquoted "on" parses as True).
        events = flow.get("on", flow.get(True))
        self.assertIn("workflow_dispatch", events)
        jobs = flow["jobs"]
        self.assertEqual(jobs["build"]["if"], "github.event_name == 'push'")
        job = jobs["promote_latest"]
        self.assertEqual(job["concurrency"]["group"], "docker-release-latest-${{ github.repository }}")
        self.assertIs(job["concurrency"]["cancel-in-progress"], False)
        self.assertIn("github.event_name == 'workflow_dispatch'", job["if"])
        self.assertNotIn("DIGEST", job["env"])
        self.assertNotIn("GITHUB_REF_NAME", job["steps"][-1]["run"])
        self.assertEqual(job["steps"][-1]["run"], "python3 tools/release/reconcile.py reconcile")
        for job_name, other in jobs.items():
            if job_name != "promote_latest":
                self.assertFalse(any("tools/release/reconcile.py reconcile" in step.get("run", "") for step in other.get("steps", [])))

    def test_recovery_path_checks_public_receipt_no_staging_or_edit(self):
        jobs = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text("utf8"))["jobs"]
        steps = jobs["publish_release"]["steps"]
        checks = {item.get("name"): item for item in steps}
        self.assertIn("verify-public", checks["Verify existing public release without overwriting"]["run"])
        self.assertEqual(checks["Verify existing public release without overwriting"]["if"], "steps.receipt.outputs.public == 'true'")
        self.assertEqual(checks["Stage release as a draft"]["if"], "steps.receipt.outputs.public == 'false'")
        self.assertEqual(checks["Read back assets before publishing"]["if"], "steps.receipt.outputs.public == 'false'")


if __name__ == "__main__":
    unittest.main()
