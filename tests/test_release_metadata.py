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
        self.assertIn("angemedia-gateway-${{ github.ref_name }}.tar.gz", release)
        self.assertIn("angemedia-skill-${{ github.ref_name }}.tar.gz", release)
        self.assertIn("softprops/action-gh-release@v2", release)

    def test_release_stages_assets_only_after_the_version_image_is_ready(self) -> None:
        jobs = yaml.safe_load(_text(".github/workflows/release.yml"))["jobs"]
        publisher, = [job for job in jobs.values() if any(
            step.get("uses", "").startswith("softprops/action-gh-release@") for step in job.get("steps", [])
        )]
        image_job, = [name for name, job in jobs.items() if job.get("uses") == "./.github/workflows/docker.yml"]
        self.assertIn(image_job, publisher["needs"])
        draft, = [step for step in publisher["steps"] if step.get("uses", "").startswith("softprops/action-gh-release@")]
        self.assertIs(draft["with"]["draft"], True)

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
