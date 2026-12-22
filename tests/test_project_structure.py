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
            "DEPLOYMENT.md",
            "frontend/templates/institutions.html",
            "frontend/templates/member-deletion-requests.html",
            "frontend/static/manifest.webmanifest",
            "frontend/static/service-worker.js",
            "frontend/static/offline.html",
            "frontend/static/pwa.js",
        ):
            self.assertTrue((self.root / relative).is_file(), relative)
        self.assertFalse((self.root / "library_app").exists())

    def test_container_copies_both_application_layers(self):
        dockerfile = (self.root / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("COPY backend ./backend", dockerfile)
        self.assertIn("COPY frontend ./frontend", dockerfile)
        self.assertIn("backend.library_app.serve", dockerfile)

    def test_compose_passes_production_security_settings(self):
        compose = (self.root / "compose.yaml").read_text(encoding="utf-8")
        for setting in (
            "LIBRARY_ENV",
            "LIBRARY_BACKUP_KEY",
            "LIBRARY_TRUSTED_HOSTS",
            "LIBRARY_WEBAUTHN_RP_ID",
            "LIBRARY_WEBAUTHN_ORIGIN",
        ):
            self.assertIn(setting, compose)


if __name__ == "__main__":
    unittest.main()
