from pathlib import Path
import unittest


class CiWorkflowTest(unittest.TestCase):
    workflow = Path(__file__).parents[1] / ".github" / "workflows" / "ci.yml"

    def test_workflow_has_test_build_scan_and_tagged_release_jobs(self):
        content = self.workflow.read_text(encoding="utf-8")
        for required in (
            "python -m unittest discover -s tests -v",
            "docker build",
            "aquasecurity/trivy-action",
            "workflow_dispatch",
            "name: Publish tagged image",
            "docker/build-push-action",
            "packages: write",
        ):
            self.assertIn(required, content)


if __name__ == "__main__":
    unittest.main()
