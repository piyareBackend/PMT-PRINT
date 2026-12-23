import os
import tempfile
import unittest


class SheetsMirrorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        os.environ["PMT_DATA"] = cls.tmp.name
        os.environ["PMT_OWNER_PASSWORD"] = "test-only-password"
        from fastapi.testclient import TestClient
        from service import app
        cls.c = TestClient(app)

    @classmethod
    def tearDownClass(cls):
        cls.c.close()
        cls.tmp.cleanup()

    def test_sheets_config_and_snapshot_are_metadata_only(self):
        c = self.c
        login = c.post("/api/v1/owner/login",
            json={"password": "test-only-password"})
        self.assertEqual(login.status_code, 200)
        headers = {"Authorization": "Bearer " + login.json()["token"]}

        invalid = c.put("/api/v1/owner/sheets", headers=headers, json={
            "webhook_url": "https://example.com/macros/s/abc/exec",
            "shared_secret": "x" * 40
        })
        self.assertEqual(invalid.status_code, 422)

        saved = c.put("/api/v1/owner/sheets", headers=headers, json={
            "webhook_url": "https://script.google.com/macros/s/deployment-id/exec",
            "shared_secret": "s" * 40
        })
        self.assertEqual(saved.status_code, 200)
        status = c.get("/api/v1/owner/sheets", headers=headers)
        self.assertTrue(status.json()["configured"])

        from sheets_sync import _records
        data = _records()
        required = {"Overview", "Orders", "Customers", "Files",
                    "Payments", "Udhar", "Refunds", "Expenses", "Order History"}
        self.assertTrue(required.issubset(data.keys()))
        for name, table in data.items():
            self.assertEqual(len(table["rows"][0]) if table["rows"] else
                             len(table["headers"]), len(table["headers"]), name)
            for row in table["rows"]:
                self.assertEqual(len(row), len(table["headers"]), name)
        customer_rows = data["Customers"]["rows"]
        self.assertTrue(any("+919876543210" in row for row in customer_rows))
        serialized = str(data)
        self.assertNotIn("file_bytes", serialized)
        self.assertNotIn("direct://", serialized)

if __name__ == "__main__":
    unittest.main()
