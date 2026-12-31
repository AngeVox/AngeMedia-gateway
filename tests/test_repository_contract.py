from __future__ import annotations

import re
import unittest

import yaml
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class RepositoryContractTest(unittest.TestCase):
    def test_env_example_uses_runtime_variable_names(self) -> None:
        text = (ROOT / ".env.example").read_text(encoding="utf-8")
        for forbidden in ["POLLINATIONS_ENABLED", "AGNES_AI_API_KEY", "ADMIN_API_KEY"]:
            self.assertNotRegex(text, rf"(?m)^{re.escape(forbidden)}=")

        required_keys = [
            "SILICONFLOW_API_KEY",
            "MODELSCOPE_API_KEY",
            "POLLINATIONS_API_KEY",
            "AGNES_API_KEY",
            "OPENAI_IMAGE_API_KEY",
            "OPENAI_IMAGE_BASE_URL",
            "OPENAI_IMAGE_MODEL",
            "IMAGE_PROVIDER_TIMEOUT",
            "VIDEO_PROVIDER_TIMEOUT",
            "GATEWAY_API_KEY",
            "ANGE_LLM_API_KEY",
            "ANGE_LLM_BASE_URL",
            "ANGE_LLM_MODEL",
            "BUILTIN_PROVIDER_POLLINATIONS_ENABLED",
            "BUILTIN_PROVIDER_AGNES_VIDEO_ENABLED",
        ]
        for key in required_keys:
            with self.subTest(key=key):
                self.assertRegex(text, rf"(?m)^{re.escape(key)}=")
        self.assertNotRegex(text, r"(?m)^AGNES_VIDEO_SUBMIT_TIMEOUT=")
        self.assertNotRegex(text, r"(?m)^ANGE_LLM_MODEL=gpt-4o-mini$")

    def test_release_workflow_excludes_runtime_and_development_files(self) -> None:
        text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        self.assertIn('git archive --format=tar.gz --output="$gateway" "$GITHUB_SHA"', text)
        guard = re.search(r"""tar tzf "\$gateway" \| grep -E '([^']+)'""", text)
        self.assertIsNotNone(guard)
        for path in [
            ".env", "generated/", "uploads/", "output/", "DEVELOPMENT.md",
            "AUDIT-LOCAL.md", "HANDOFF-LOCAL.md", "Draft-Release-Report.md",
            "design-qa.md", "docs/assistant/EXECUTION_PLAN.md",
        ]:
            with self.subTest(path=path):
                self.assertRegex(path, guard.group(1))
        self.assertNotRegex(".env.example", guard.group(1))

    def test_docker_workflow_builds_multi_arch_images_with_qemu(self) -> None:
        text = (ROOT / ".github" / "workflows" / "docker.yml").read_text(encoding="utf-8")
        required = [
            "docker/setup-qemu-action@v3",
            "platforms: arm64",
            "docker/setup-buildx-action@v3",
            "docker/build-push-action@v6",
            "platforms: linux/amd64,linux/arm64",
        ]
        for value in required:
            with self.subTest(value=value):
                self.assertIn(value, text)

        self.assertLess(text.index("docker/setup-qemu-action@v3"), text.index("docker/setup-buildx-action@v3"))
        self.assertLess(text.index("docker/setup-buildx-action@v3"), text.index("docker/build-push-action@v6"))

        # The immutable release path publishes only a digest until both
        # architecture checks have completed. Manual publication stays on edge.
        workflow = yaml.safe_load(text)
        steps = workflow["jobs"]["docker"]["steps"]
        build, = [step for step in steps if step.get("id") == "build"]
        self.assertNotIn("load", build["with"])
        self.assertIn("github.event_name != 'pull_request'", build["if"])
        self.assertEqual(build["with"]["platforms"], "linux/amd64,linux/arm64")
        self.assertEqual(build["with"]["push"], "${{ github.event_name != 'push' && env.PUBLISH_IMAGE == 'true' }}")
        self.assertEqual(build["with"]["tags"], "${{ github.event_name != 'push' && steps.meta.outputs.tags || '' }}")
        self.assertEqual(build["with"]["outputs"], "${{ github.event_name == 'push' && format('type=image,name={0},push-by-digest=true,name-canonical=true,push=true', env.IMAGE_NAME) || '' }}")
        pr_builds = [step for step in steps if step.get("uses") == "docker/build-push-action@v6" and step.get("id") != "build"]
        self.assertEqual({step["with"]["platforms"] for step in pr_builds}, {"linux/amd64", "linux/arm64"})
        self.assertEqual(len(pr_builds), 2)
        for step in pr_builds:
            self.assertEqual(step["if"], "github.event_name == 'pull_request'")
            self.assertIs(step["with"]["load"], True)
            self.assertIs(step["with"]["push"], False)
            self.assertEqual(step["with"]["tags"], "local/angemedia-smoke:" + step["with"]["platforms"].split("/")[1])
        smoke, = [step for step in steps if step.get("name") == "Smoke test both PR images"]
        self.assertEqual(smoke["if"], "github.event_name == 'pull_request'")
        self.assertIn("for arch in amd64 arm64", smoke["run"])
        self.assertIn('image-index.sh smoke "local/angemedia-smoke:$arch"', smoke["run"])
        self.assertTrue(all(steps.index(step) < steps.index(smoke) for step in pr_builds))
        metadata, = [step for step in steps if step.get("id") == "meta"]
        self.assertIn("type=raw,value=edge", metadata["with"]["tags"])
        self.assertNotIn("value=latest", metadata["with"]["tags"])
        publish, = [step for step in steps if step.get("id") == "verified"]
        self.assertEqual(publish["if"], "github.event_name == 'push'")
        self.assertLess(publish["run"].index("image-index.sh verify"), publish["run"].index("imagetools create"))
        self.assertIn('[[ "$published" == "$INDEX_DIGEST" ]]', publish["run"])

    def test_public_repository_has_no_development_handoff_docs(self) -> None:
        forbidden = []
        for path in ROOT.glob("*.md"):
            name = path.name
            if (
                name == "DEVELOPMENT.md"
                or name.startswith("AUDIT")
                or name.startswith("HANDOFF")
                or "Release-Report" in name
            ):
                forbidden.append(name)
        self.assertEqual(forbidden, [])

    def test_public_docs_do_not_reference_removed_entrypoints(self) -> None:
        docs = [
            ROOT / "README.md",
            ROOT / "README_CN.md",
            ROOT / "SKILL.md",
            ROOT / "skill" / "SKILL.md",
            *list((ROOT / "docs").glob("*.md")),
            *list((ROOT / "skill" / "docs").glob("*.md")),
        ]
        forbidden = ["scripts/image-gateway", "image-gateway/gateway.py", "`gateway.py`"]
        for path in docs:
            text = path.read_text(encoding="utf-8")
            for value in forbidden:
                with self.subTest(path=path.name, value=value):
                    self.assertNotIn(value, text)


if __name__ == "__main__":
    unittest.main()
