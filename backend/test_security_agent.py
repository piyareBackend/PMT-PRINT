import os, tempfile, unittest
from pathlib import Path

class StaffAgentWorkflowTest(unittest.TestCase):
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
        cls.tmp.cleanup()

    def test_staff_payment_queue_and_agent_workflow(self):
        c=self.c
        customer={"Authorization":"Bearer "+c.post("/api/v1/customer/session").json()["token"]}
        f=c.post("/api/v1/uploads",headers=customer,files={"file":("agent-test.txt",b"print agent test")})
        self.assertEqual(f.status_code,200)
        order=c.post("/api/v1/orders",headers=customer,json={
            "file_ids":[f.json()["id"]],"pages":2,"copies":1,"idempotency_key":"agent-test-order-0001"})
        self.assertEqual(order.status_code,200)
        oid=order.json()["id"]
        # Repeating order creation with the same key returns the same order.
        repeated=c.post("/api/v1/orders",headers=customer,json={
            "file_ids":[f.json()["id"]],"pages":2,"copies":1,"idempotency_key":"agent-test-order-0001"})
        self.assertEqual(repeated.json()["id"],oid)

        owner_token=c.post("/api/v1/owner/login",json={"password":"test-only-password"}).json()["token"]
        owner={"Authorization":"Bearer "+owner_token}
        created=c.post("/api/v1/owner/staff",headers=owner,json={
            "username":"counter1","display_name":"Counter Staff","password":"counter-pass-123",
            "permissions":["orders.read","orders.queue","payments.confirm","payments.credit","jobs.read"]})
        self.assertEqual(created.status_code,200)
        staff_token=c.post("/api/v1/staff/login",json={"username":"counter1","password":"counter-pass-123"}).json()["token"]
        staff={"Authorization":"Bearer "+staff_token}
        self.assertEqual(c.get("/api/v1/owner/reports",headers=staff).status_code,401)
        self.assertEqual(c.post("/api/v1/staff/orders/"+oid+"/queue",headers=staff,json={}).status_code,409)
        payment=c.post("/api/v1/staff/payments",headers=staff,json={
            "order_id":oid,"method":"Cash","amount_paise":400,
            "idempotency_key":"cash-payment-unique-0001"})
        self.assertEqual(payment.status_code,200)
        dup=c.post("/api/v1/staff/payments",headers=staff,json={
            "order_id":oid,"method":"Cash","amount_paise":400,
            "idempotency_key":"cash-payment-unique-0001"})
        self.assertTrue(dup.json()["duplicate"])
        self.assertEqual(c.post("/api/v1/owner/orders/"+oid+"/status",headers=owner,json={"status":"Approved"}).status_code,200)
        refund=c.post("/api/v1/owner/refunds",headers=owner,json={
            "payment_id":payment.json()["id"],"amount_paise":100,
            "reference":"manual cash refund to customer","idempotency_key":"refund-idempotency-0001"})
        self.assertEqual(refund.status_code,200)
        still_due=c.post("/api/v1/staff/orders/"+oid+"/queue",headers=staff,json={})
        self.assertEqual(still_due.status_code,409)
        topup=c.post("/api/v1/staff/payments",headers=staff,json={
            "order_id":oid,"method":"Cash","amount_paise":100,
            "idempotency_key":"cash-payment-topup-0002"})
        self.assertEqual(topup.status_code,200)
        queued=c.post("/api/v1/staff/orders/"+oid+"/queue",headers=staff,json={})
        self.assertEqual(queued.status_code,200)
        self.assertEqual(c.post("/api/v1/staff/orders/"+oid+"/queue",headers=staff,json={}).status_code,409)

        # Converted Office/TXT files are delivered to the agent with their printable PDF name.
        from main import ROOT, db
        converted=ROOT/"agent-converted.pdf"
        converted.write_bytes(b"%PDF-1.4 simulated converted output")
        with db() as conn:
            conn.execute("INSERT OR REPLACE INTO previews VALUES(?,?)",(f.json()["id"],str(converted)))

        pairing=c.post("/api/v1/owner/agents/pairing",headers=owner)
        self.assertEqual(pairing.status_code,200)
        agent=c.post("/api/v1/agent/register",headers={
            "Authorization":"Bearer "+pairing.json()["pairing_code"]},
            json={"name":"Test PC","platform":"linux","printers":["Virtual PDF"]})
        self.assertEqual(agent.status_code,200)
        ah={"Authorization":"Bearer "+agent.json()["token"]}
        self.assertEqual(c.get("/api/v1/agent/me",headers=ah).status_code,200)
        picked=c.get("/api/v1/agent/jobs/next",headers=ah)
        self.assertEqual(picked.status_code,200)
        job=picked.json()["job"]
        while job and job["order_id"]!=oid:
            c.post("/api/v1/agent/jobs/"+job["id"]+"/status",headers=ah,
                json={"state":"unknown","detail":"Older queued job left by earlier isolated test"})
            job=c.get("/api/v1/agent/jobs/next",headers=ah).json()["job"]
        self.assertIsNotNone(job)
        self.assertEqual(job["order_id"],oid)
        self.assertEqual(job["files"][0]["print_name"],"agent-converted.pdf")
        file=c.get("/api/v1/agent/jobs/"+job["id"]+"/files/"+f.json()["id"],headers=ah)
        self.assertEqual(file.status_code,200)
        self.assertEqual(file.content,b"%PDF-1.4 simulated converted output")
        submitted=c.post("/api/v1/agent/jobs/"+job["id"]+"/status",headers=ah,
            json={"state":"submitted","spooler_id":"test-queue-17","detail":"simulated spooler"})
        self.assertEqual(submitted.status_code,200)
        completed=c.post("/api/v1/agent/jobs/"+job["id"]+"/status",headers=ah,
            json={"state":"completed","spooler_id":"test-queue-17","detail":"simulated completion"})
        self.assertEqual(completed.status_code,200)
        self.assertEqual(completed.json()["physical_completion"],"spooler-confirmed")

if __name__=="__main__": unittest.main()
