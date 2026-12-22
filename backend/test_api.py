import os
import tempfile
import unittest
from pathlib import Path

class WorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory()
        os.environ["PMT_DATA"]=cls.tmp.name
        os.environ["PMT_OWNER_PASSWORD"]="test-only-password"
        from service import app
        from fastapi.testclient import TestClient
        cls.client=TestClient(app)
    @classmethod
    def tearDownClass(cls):
        cls.client.close()
        # Keep shared imported database alive until process exit.
    def test_isolation_and_approval(self):
        c=self.client
        def session():
            return {"Authorization":"Bearer "+c.post("/api/v1/customer/session").json()["token"]}
        a,b=session(),session()
        f=c.post("/api/v1/uploads",headers=a,files={"file":("sample.txt",b"hello")}).json()
        order={"file_ids":[f["id"]],"pages":3,"copies":2}
        self.assertEqual(c.post("/api/v1/orders",headers=b,json=order).status_code,404)
        r=c.post("/api/v1/orders",headers=a,json=order)
        self.assertEqual(r.status_code,200)
        oid=r.json()["id"]
        self.assertEqual(r.json()["price"]["total"],12)
        self.assertEqual(c.get("/api/v1/orders/"+oid,headers=b).status_code,404)
        self.assertEqual(c.get("/api/v1/owner/orders",headers=a).status_code,401)
        token=c.post("/api/v1/owner/login",json={"password":"test-only-password"}).json()["token"]
        owner={"Authorization":"Bearer "+token}
        self.assertEqual(c.post("/api/v1/owner/orders/"+oid+"/status",headers=owner,json={"status":"Approved"}).status_code,200)
        self.assertEqual(c.post("/api/v1/owner/orders/"+oid+"/status",headers=owner,json={"status":"Queued"}).status_code,409)
        self.assertEqual(c.post("/api/v1/owner/payments",headers=owner,json={"order_id":oid,"method":"Cash","amount_paise":1200}).status_code,200)
        self.assertEqual(c.post("/api/v1/owner/orders/"+oid+"/status",headers=owner,json={"status":"Queued"}).status_code,200)
if __name__=="__main__": unittest.main()
