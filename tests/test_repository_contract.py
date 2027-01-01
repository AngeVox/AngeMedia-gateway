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
        # Runtime and private development paths are tested against actual
        # git archives in test_release_inputs, not a duplicated grep pattern.
        flow = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
        self.assertIn("release_payload.py package", flow)
        self.assertIn("release_payload.py verify", flow)
        self.assertNotIn("git archive", flow)

    def test_docker_workflow_uses_both_native_architectures(self) -> None:
        text = (ROOT / ".github/workflows/docker.yml").read_text(encoding="utf-8")
        self.assertNotIn("setup-qemu-action", text)
        workflow = yaml.safe_load(text)
        jobs = workflow["jobs"]
        native = jobs["native"]
        matrix = native["strategy"]["matrix"]["include"]
        self.assertEqual({(item["arch"], item["runner"], item["machine"]) for item in matrix}, {
            ("amd64", "ubuntu-24.04", "x86_64"), ("arm64", "ubuntu-24.04-arm", "aarch64"),
        })
        self.assertIn("matrix.runner", native["runs-on"])
        runs = "\n".join(step.get("run", "") for step in native["steps"])
        self.assertIn("uname -m", runs)
        self.assertIn("image-index.sh smoke", runs)
        self.assertIn("image-index.sh", runs)
        self.assertIn("verify-child", runs)
        builds = [step for step in native["steps"] if step.get("uses", "").startswith("docker/build-push-action@")]
        self.assertEqual(len(builds), 1)
        build, = builds
        self.assertEqual(build["with"]["platforms"], "linux/${{ matrix.arch }}")
        self.assertEqual(build["with"]["load"], "${{ env.MODE == 'check' }}")
        self.assertNotIn("push", build["with"])
        self.assertIn("github.event_name != 'pull_request' && env.MODE != 'check'", build["with"]["outputs"])
        self.assertIn("|| ''", build["with"]["outputs"])
        # Credentials are unavailable for PR and local checks.
        for job in (jobs["prepare"], native):
            for login in [step for step in job["steps"] if step.get("uses", "").startswith("docker/login-action@")]:
                self.assertIn("github.event_name != 'pull_request'", login["if"])
        self.assertIn("github.event_name != 'pull_request'", jobs["publish"]["if"])
        self.assertIn("native", jobs["publish"]["needs"])
        self.assertIn("prepare", jobs["publish"]["needs"])
        self.assertIn("docker", jobs)
        events = workflow.get("on", workflow.get(True))
        self.assertEqual(set(events["workflow_call"]["outputs"]), {"digest"})
        release_jobs = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8"))["jobs"]
        self.assertIn("vars.DOCKERHUB_REPOSITORY", release_jobs["prepare_receipt"]["env"]["IMAGE"])
        self.assertEqual(release_jobs["publish_release"]["env"]["IMAGE"], "${{ vars.DOCKERHUB_REPOSITORY }}")
        self.assertNotIn("outputs.image", (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8"))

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
