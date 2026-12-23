import os
import tempfile
import unittest
import time
from pathlib import Path

class WorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory()
        os.environ["PMT_DATA"]=cls.tmp.name
        os.environ["PMT_OWNER_PASSWORD"]="test-only-password"
        os.environ["PMT_ALLOW_SERVER_UPLOADS"]="1"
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

    def test_document_magic_and_verified_page_count(self):
        import io
        from pypdf import PdfWriter
        headers={"Authorization":"Bearer "+self.client.post("/api/v1/customer/session").json()["token"]}
        bad=self.client.post("/api/v1/uploads",headers=headers,
            files={"file":("fake.png",b"not-a-real-png")})
        self.assertEqual(bad.status_code,422)
        writer=PdfWriter()
        writer.add_blank_page(width=595,height=842)
        data=io.BytesIO()
        writer.write(data)
        uploaded=self.client.post("/api/v1/uploads",headers=headers,
            files={"file":("verified.pdf",data.getvalue())})
        self.assertEqual(uploaded.status_code,200)
        fid=uploaded.json()["id"]
        listing=self.client.get("/api/v1/uploads",headers=headers).json()
        item=next(x for x in listing if x["id"]==fid)
        self.assertEqual(item["page_count"],1)
        quote=self.client.post("/api/v1/checkout/quote",headers=headers,
            json={"file_ids":[fid],"pages":99,"copies":1})
        self.assertEqual(quote.status_code,200)
        self.assertEqual(quote.json()["pages"],1)
        self.assertEqual(quote.json()["total"],2)


    def test_customer_session_expiry_and_security_headers(self):
        c=self.client
        token=c.post("/api/v1/customer/session").json()["token"]
        headers={"Authorization":"Bearer "+token}
        self.assertEqual(c.get("/").headers.get("x-frame-options"),"SAMEORIGIN")
        self.assertEqual(c.get("/api/v1/uploads",headers=headers).headers.get("cache-control"),"no-store, private")
        from main import db, digest, CUSTOMER_SESSION_TTL
        with db() as conn:
            conn.execute("UPDATE sessions SET created=? WHERE token=?",
                         (time.time()-CUSTOMER_SESSION_TTL-1,digest(token)))
        self.assertEqual(c.get("/api/v1/uploads",headers=headers).status_code,401)

if __name__=="__main__": unittest.main()
