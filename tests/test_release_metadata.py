"""Release guards for version-aligned public/package metadata."""
from __future__ import annotations

import re
import unittest

import yaml
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _text(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


class ReleaseMetadataTest(unittest.TestCase):
    def test_current_release_version_is_consistent(self) -> None:
        runtime = _text("scripts/angemedia_gateway/version.py")
        match = re.search(r'__version__\s*=\s*"v(?P<version>\d+\.\d+\.\d+)"', runtime)
        self.assertIsNotNone(match)
        version = match.group("version")
        tag = f"v{version}"

        manifest = _text("packaging/fnos/AngeMedia/manifest")
        self.assertEqual(re.findall(r"(?m)^version\s*=\s*(\S+)\s*$", manifest), [version])
        self.assertIn(f"API · {tag}", _text("app/www/api_docs.html"))
        for path in ("SKILL.md", "skill/SKILL.md"):
            text = _text(path)
            self.assertEqual(re.findall(r"(?m)^version:\s*(\S+)\s*$", text), [tag], path)
        changelog_versions = re.findall(r"(?m)^## \[v(\d+\.\d+\.\d+)\]", _text("CHANGELOG.md"))
        self.assertTrue(changelog_versions)
        self.assertEqual(changelog_versions[0], version)
        self.assertEqual(len(changelog_versions), len(set(changelog_versions)))
        self.assertIn(f"**Source version: {tag}**", _text("README.md"))
        self.assertIn(f"**源码版本：{tag}**", _text("README_CN.md"))
        self.assertIn(f"# Pinned Python dependencies for AngeMedia {tag}.", _text("requirements.lock"))

        for locale in ("en-US", "zh-CN"):
            locale_file = _text(f"packaging/fnos/AngeMedia/i18n/{locale}")
            self.assertEqual(re.findall(r'(?m)^changelog="(v\d+\.\d+\.\d+)[:：]', locale_file), [tag], locale)

        for path, names in (
            ("docker-compose.yml", {"api", "worker", "dispatcher"}),
            ("templates/docker-compose.yml", {"angemedia-gateway"}),
        ):
            services = yaml.safe_load(_text(path))["services"]
            images = {name: service["image"] for name, service in services.items()
                      if service.get("image", "").startswith("${ANGEMEDIA_IMAGE")}
            self.assertEqual(images, {
                name: f"${{ANGEMEDIA_IMAGE:-angemedia-gateway:{tag}-local}}"
                for name in names
            }, path)

    def test_shipping_install_paths_use_locked_dependencies(self) -> None:
        dockerfile = _text("Dockerfile")
        ci = _text(".github/workflows/ci.yml")
        release = _text(".github/workflows/release.yml")
        docker_workflow = _text(".github/workflows/docker.yml")

        self.assertIn("COPY requirements.lock", dockerfile)
        self.assertIn("pip install -r requirements.lock", dockerfile)
        self.assertNotIn("pip install -r requirements.txt", dockerfile)
        self.assertIn("COPY --chown=app:app docs ./docs", dockerfile)
        self.assertIn("pip install -r requirements.lock", ci)
        self.assertIn("pip install -r requirements.lock", release)
        self.assertIn("python -m unittest discover -s tools/agent_lab -p 'test_*.py' -v", ci)
        self.assertIn("python -m unittest discover -s tools/agent_lab -p 'test_*.py' -v", release)
        self.assertIn('"requirements.lock"', docker_workflow)
        self.assertIn('"requirements.txt"', docker_workflow)

    def test_release_workflow_publishes_source_without_building_fnos_fpk(self) -> None:
        release = _text(".github/workflows/release.yml")
        for forbidden in (
            "FNPACK_VERSION",
            "FNPACK_LINUX_AMD64_SHA256",
            "static2.fnnas.com/fnpack/",
            "python packaging/fnos/AngeMedia/build.py",
            "dist/fnos/*.fpk",
            ".fpk.sha256",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, release)
        packager = _text("tools/release/release_payload.py")
        # The shared packager, also exercised with real archives in
        # test_release_inputs, is the only source of release payloads.
        self.assertIn("angemedia-", packager)
        self.assertIn("SHA256SUMS", packager)
        self.assertNotIn("softprops/action-gh-release@", release)

    def test_release_stages_assets_only_after_the_version_image_is_ready(self) -> None:
        flow = yaml.safe_load(_text(".github/workflows/release.yml"))
        jobs = flow["jobs"]
        self.assertIn("pull_request", flow.get("on", flow.get(True)))
        image_job, = [name for name, job in jobs.items() if job.get("uses") == "./.github/workflows/docker.yml"]
        self.assertIn(image_job, jobs["prepare_receipt"]["needs"])
        self.assertIn("prepare_receipt", jobs["publish_release"]["needs"])
        self.assertIn("prepare_receipt", jobs["preview_release"]["needs"])
        self.assertIn("needs.target.outputs.mode == 'preview'", jobs["preview_release"]["if"])
        self.assertIn("github.event_name != 'pull_request'", jobs["publish_release"]["if"])
        def artifact(step, action, name):
            return step.get("uses", "").startswith(f"actions/{action}-artifact@") and step.get("with", {}).get("name") == name
        self.assertTrue(any(artifact(step, "upload", "release-inputs") for step in jobs["build"]["steps"]))
        steps = jobs["prepare_receipt"]["steps"]
        self.assertTrue(any(artifact(step, "download", "release-inputs") for step in steps))
        self.assertTrue(any(artifact(step, "upload", "prepared-release") for step in steps))
        for key in ("preview_release", "publish_release"):
            steps = jobs[key]["steps"]
            self.assertTrue(any(artifact(step, "download", "prepared-release") for step in steps))
        self.assertNotEqual(jobs["preview_release"].get("permissions", {}).get("contents"), "write")
        self.assertEqual(jobs["publish_release"]["permissions"]["contents"], "write")
        self.assertFalse(any("publish-draft.sh" in step.get("run", "") for step in jobs["preview_release"]["steps"]))
        self.assertTrue(any("release_payload.py verify" in step.get("run", "") for step in jobs["preview_release"]["steps"]))

    def test_fnos_fresh_install_uses_local_queue_without_redis_app_dependency(self) -> None:
        manifest = _text("packaging/fnos/AngeMedia/manifest")
        install = _text("packaging/fnos/AngeMedia/cmd/install_callback")
        upgrade = _text("packaging/fnos/AngeMedia/cmd/upgrade_callback")
        self.assertRegex(manifest, r"(?m)^install_dep_apps\s*=\s*python312\s*$")
        self.assertNotRegex(manifest, r"(?m)^install_dep_apps\s*=.*\bredis\b")
        self.assertIn('write_env_value QUEUE_BACKEND "local"', install)
        self.assertIn('write_env_value QUEUE_ENABLED "true"', install)
        self.assertNotIn("REDIS_URL", install)
        self.assertNotIn("set_env_value QUEUE_BACKEND", upgrade)


if __name__ == "__main__":
    unittest.main()
