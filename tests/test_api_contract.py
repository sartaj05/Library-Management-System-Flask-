import tempfile
import unittest
from pathlib import Path

from backend.library_app.app import create_app
from backend.library_app.database import create_tables


class ApiContractTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.database = Path(self.directory.name) / "library.db"
        create_tables(self.database)
        self.app = create_app({
            "TESTING": True,
            "DATABASE": self.database,
            "SECRET_KEY": "contract-test-secret",
        })
        self.client = self.app.test_client()

    def tearDown(self):
        self.directory.cleanup()

    def test_public_v1_catalog_contract(self):
        response = self.client.get("/api/v1/catalog")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["version"], "v1")
        self.assertIsInstance(response.json["items"], list)

    def test_staff_v1_resources_require_authentication(self):
        response = self.client.get("/api/v1/stats")
        self.assertEqual(response.status_code, 401)
        self.assertIn("error", response.json)

    def test_openapi_lists_versioned_resources(self):
        response = self.client.get("/openapi.json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["openapi"], "3.0.3")
        self.assertIn("/api/v1/catalog", response.json["paths"])
        self.assertIn("/api/v1/stats", response.json["paths"])

    def test_api_accept_header_gets_json_errors(self):
        response = self.client.get("/api/v1/not-a-resource", headers={"Accept": "application/json"})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json["status"], 404)
        self.assertIn("request_id", response.json)


if __name__ == "__main__":
    unittest.main()

