from pathlib import Path
import unittest


class ProjectStructureTest(unittest.TestCase):
    root = Path(__file__).parents[1]

    def test_frontend_and_backend_boundaries_exist(self):
        for relative in (
            "backend/library_app/app.py",
            "backend/requirements.txt",
            "frontend/static/styles.css",
            "frontend/templates/login.html",
            "frontend/playwright.config.js",
            "frontend/tests/e2e/library.spec.js",
        ):
            self.assertTrue((self.root / relative).is_file(), relative)
        self.assertFalse((self.root / "library_app").exists())

    def test_container_copies_both_application_layers(self):
        dockerfile = (self.root / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("COPY backend ./backend", dockerfile)
        self.assertIn("COPY frontend ./frontend", dockerfile)
        self.assertIn("backend.library_app.serve", dockerfile)


if __name__ == "__main__":
    unittest.main()
