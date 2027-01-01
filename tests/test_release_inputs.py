"""Exercise the release packager with a local git tree and real archives."""

from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "tools/release/release_payload.py"
TAG = "v1.2.3"
DIGEST = "sha256:" + "b" * 64
IMAGE = "example/angemedia-gateway"


class ReleaseInputsTest(unittest.TestCase):
    def setUp(self):
        self.assertTrue(HELPER.is_file())
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.source = self.base / "source"
        self.dist = self.base / "out"
        self.notes = self.base / "notes.md"
        self.source.mkdir()
        self.dist.mkdir()
        self.git("init", "-q")
        for path, content in {
            "scripts/angemedia_gateway/version.py": f'__version__ = "{TAG}"\n',
            "CHANGELOG.md": f"## [{TAG}]\nPortable notes.\n\n## [v1.2.2]\nPrevious release.\n",
            "skill/SKILL.md": "Useful skill\n",
            "README.md": "User guide\n",
            ".env.example": "EXAMPLE=true\n",
        }.items():
            target = self.source / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        self.commit()
        (self.source / "local-private.txt").write_text("not in release", encoding="utf-8")

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid", *args],
            cwd=self.source, text=True,
        ).strip()

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-qm", "fixture")
        self.sha = self.git("rev-parse", "HEAD")

    def helper(self, *args, ok=True):
        r = subprocess.run([sys.executable, str(HELPER), *map(str, args)], cwd=ROOT,
                           capture_output=True, text=True, timeout=25)
        if ok:
            self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        else:
            self.assertNotEqual(r.returncode, 0, f"accepted invalid input: {args}")
        return r

    def sums(self, names):
        return "".join(f"{hashlib.sha256((self.dist / name).read_bytes()).hexdigest()}  {name}\n" for name in names)

    def stage(self):
        self.helper("notes", self.source, TAG, self.notes)
        self.helper("package", self.source, self.sha, TAG, self.dist)

    def receipt(self, mode, image=IMAGE, digest=DIGEST, ok=True):
        return self.helper(mode, self.source, self.sha, TAG, image, digest,
                           self.dist, self.notes, ok=ok)

    def test_caller_reconstructs_public_image_and_checks_downloaded_inputs(self):
        # The Actions runner may withhold any output containing the Docker Hub
        # username; only the immutable digest is transported between jobs.
        self.stage()
        self.receipt("prepare", image="", ok=False)
        self.receipt("prepare", digest="", ok=False)
        self.receipt("prepare")
        self.receipt("verify")
        names = [f"angemedia-{kind}-{TAG}.tar.gz" for kind in ("gateway", "skill")]
        self.assertEqual({p.name for p in self.dist.iterdir()}, {*names, "SHA256SUMS"})
        expected = self.sums(names)
        self.assertEqual((self.dist / "SHA256SUMS").read_bytes(), expected.encode("ascii"))
        self.assertIn(f"`{IMAGE}:{TAG}` · `{IMAGE}@{DIGEST}`", self.notes.read_text(encoding="utf-8"))
        self.assertNotIn("Previous release", self.notes.read_text(encoding="utf-8"))
        for name, expected_member in zip(names, ["README.md", "SKILL.md"]):
            with tarfile.open(self.dist / name) as f:
                members = {m.name.removeprefix("./") for m in f.getmembers()}
                self.assertIn(expected_member, members)
                self.assertNotIn("local-private.txt", members)

        # A stale file in the downloaded asset directory is not a fourth release asset.
        extra = self.dist / "previous-digest.txt"
        extra.write_text("stale", encoding="ascii")
        self.receipt("verify", ok=False)
        extra.unlink()

        # Downloaded archives and SHA256SUMS could be altered together: the
        # commit, not a self-consistent checksum, is the source of truth.
        skill = self.dist / names[1]
        with tarfile.open(skill, "w:gz") as f:
            member = tarfile.TarInfo("SKILL.md")
            data = b"substituted skill\n"
            member.size = len(data)
            f.addfile(member, io.BytesIO(data))
        sums = self.sums(names)
        (self.dist / "SHA256SUMS").write_bytes(sums.encode("ascii"))
        self.receipt("verify", ok=False)

    def test_retry_packages_are_byte_identical(self):
        self.stage()
        self.receipt("prepare")
        names = {p.name for p in self.dist.iterdir()}
        previous = {name: (self.dist / name).read_bytes() for name in names}
        previous_notes = self.notes.read_bytes()
        # Git tree archives default to the wall clock when passed SHA:skill.
        # A new release job must recreate the same bytes after an interrupted
        # upload; comparing inventories alone cannot establish this contract.
        time.sleep(1.1)
        second_dist = self.base / "retry"
        second_notes = self.base / "retry-notes.md"
        self.helper("notes", self.source, TAG, second_notes)
        self.helper("package", self.source, self.sha, TAG, second_dist)
        self.helper("prepare", self.source, self.sha, TAG, IMAGE, DIGEST, second_dist, second_notes)
        self.assertEqual({p.name for p in second_dist.iterdir()}, names)
        self.assertEqual(second_notes.read_bytes(), previous_notes)
        for name in sorted(names):
            with self.subTest(asset=name):
                self.assertEqual(hashlib.sha256((second_dist / name).read_bytes()).digest(),
                                 hashlib.sha256(previous[name]).digest())

    @unittest.skipUnless(sys.platform.startswith("linux"), "publishing runs on Ubuntu")
    def test_interrupted_draft_resumes_and_public_rerun_is_read_only(self):
        self.stage()
        self.receipt("prepare")
        self.git("tag", TAG)
        self.git("remote", "add", "origin", self.source.as_uri())
        remote = self.base / "remote"
        remote.mkdir()
        fake_bin = self.base / "bin"
        fake_bin.mkdir()
        for name in ("docker", "gh"):
            shim = fake_bin / name
            shim.write_text(
                "#!/bin/sh\n" + f'exec "{sys.executable}" "{ROOT / "tests/fixtures/release_api.py"}" "{name}" "$@"\n',
                encoding="utf-8",
            )
            shim.chmod(0o755)
        env = {**os.environ, "PATH": str(fake_bin) + os.pathsep + os.environ["PATH"],
               "TAG": TAG, "SOURCE_COMMIT": self.sha, "IMAGE": IMAGE, "DIGEST": DIGEST,
               "GH_REPO": "example/project", "GH_TOKEN": "offline-fixture", "FAKE_REMOTE": str(remote),
               "GITHUB_API_URL": "https://api.github.com"}
        script = ROOT / "tools/release/publish-draft.sh"

        def publish(ok, **overrides):
            result = subprocess.run(["bash", str(script), str(self.source), str(self.dist), str(self.notes)],
                                    env={**env, **overrides}, cwd=self.source, capture_output=True,
                                    text=True, timeout=40)
            self.assertEqual(result.returncode == 0, ok, result.stderr or result.stdout)
            self.assertNotIn("unexpected fixture invocation", result.stderr)
            self.assertNotIn("ambiguous CLI lookup", result.stderr)
            return (remote / "writes").read_text().splitlines() if (remote / "writes").exists() else []

        # A failed list may contain well-formed earlier pages, or even a
        # misleading 'release not found'. Never convert this into draft create.
        for fault in ("lookup", "invalid-page", "invalid-id", "duplicate"):
            with self.subTest(fault=fault):
                self.assertEqual(publish(False, FAULT=fault), [])
                self.assertFalse((remote / "phase").exists())
        before = publish(False, FAULT="after-first-upload")
        self.assertEqual(len(before), 2)
        self.assertEqual(before[0], "create")
        self.assertTrue(before[1].startswith("upload "))
        for fault in ("duplicate", "wrong-id", "wrong-tag", "duplicate-after-read"):
            with self.subTest(fault=fault):
                self.assertEqual(publish(False, FAULT=fault), before)
        first_asset = remote / "assets" / before[1].removeprefix("upload ")
        original = first_asset.read_bytes()
        first_asset.write_bytes(b"conflict")
        self.assertEqual(publish(False), before)
        first_asset.write_bytes(original)
        after = publish(False, FAULT="bad-download")
        self.assertEqual(len(after), 4)  # remaining uploads succeeded, publication did not
        self.assertEqual((remote / "phase").read_text(), "draft")
        complete = publish(True)
        self.assertEqual(complete, after + ["publish"])
        self.assertEqual((remote / "phase").read_text(), "public")
        self.assertEqual(publish(True), complete)  # public assets were only read back

    def test_packaging_rejects_private_material_in_tracked_input(self):
        # Keep every previously guarded category, including directory children.
        for n, member in enumerate((
            ".env", "uploads/nested/private.bin", "generated/data", "output/file",
            "DEVELOPMENT.md", "AUDIT-LOCAL.md", "HANDOFF-LOCAL.md",
            "Draft-Release-Report.md", "design-qa.md", "docs/assistant/EXECUTION_PLAN.md",
        )):
            with self.subTest(member=member):
                path = self.source / member
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"private fixture")
                self.commit()
                result = self.helper("package", self.source, self.sha, TAG, self.base / f"dist-{n}", ok=False)
                self.assertIn("Forbidden release member", result.stderr)
                path.unlink()


if __name__ == "__main__":
    unittest.main()
