import os, tempfile, unittest
class ManagementTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory()
        os.environ["PMT_DATA"]=cls.tmp.name
        os.environ["PMT_OWNER_PASSWORD"]="test-only-password"
        from fastapi.testclient import TestClient
        from service import app
        cls.c=TestClient(app)
    @classmethod
    def tearDownClass(cls):
        cls.c.close()
        # Database module may be shared with other tests.
    def test_owner_management(self):
        c=self.c
        self.assertEqual(c.get("/").status_code,200)
        self.assertEqual(c.get("/owner").status_code,200)
        self.assertEqual(c.get("/api/v1/owner/reports").status_code,401)
        token=c.post("/api/v1/owner/login",json={"password":"test-only-password"}).json()["token"]
        h={"Authorization":"Bearer "+token}
        self.assertEqual(c.get("/api/v1/owner/reports",headers=h).status_code,200)
        self.assertEqual(c.post("/api/v1/owner/backups",headers=h).status_code,200)
        self.assertGreaterEqual(len(c.get("/api/v1/owner/backups",headers=h).json()),1)
if __name__=="__main__": unittest.main()
