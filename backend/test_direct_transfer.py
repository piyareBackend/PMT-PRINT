import hashlib
import os
import tempfile
import unittest


class DirectTransferWorkflowTest(unittest.TestCase):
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

    def test_signalling_local_completion_print_and_remote_delete(self):
        c = self.c
        from main import db
        # These tests share one imported app/database; isolate older queued jobs.
        with db() as connection:
            connection.execute("UPDATE jobs SET status='Cancelled' WHERE status='Queued'")
            connection.execute("UPDATE print_agents SET enabled=0")
        customer_token = c.post("/api/v1/customer/session").json()["token"]
        customer = {"Authorization": "Bearer " + customer_token}
        owner_token = c.post("/api/v1/owner/login",
            json={"password": "test-only-password"}).json()["token"]
        owner = {"Authorization": "Bearer " + owner_token}

        pairing = c.post("/api/v1/owner/agents/pairing", headers=owner)
        self.assertEqual(pairing.status_code, 200)
        registered = c.post("/api/v1/agent/register",
            headers={"Authorization": "Bearer " + pairing.json()["pairing_code"]},
            json={"name": "Direct PC", "platform": "test", "printers": ["Virtual PDF"]})
        self.assertEqual(registered.status_code, 200)
        self.addCleanup(lambda: c.post(f"/api/v1/owner/agents/{registered.json()['agent_id']}/disable", headers=owner))
        agent = {"Authorization": "Bearer " + registered.json()["token"]}

        started = c.post("/api/v1/direct-transfers", headers=customer,
            json={"name": "sample.txt", "size": 5})
        self.assertEqual(started.status_code, 200)
        transfer_id = started.json()["id"]

        offer = c.post(f"/api/v1/direct-transfers/{transfer_id}/signals",
            headers=customer, json={"type": "offer", "sdp": "offer-sdp"})
        self.assertEqual(offer.status_code, 200)
        incoming = c.get(f"/api/v1/agent/direct-transfers/{transfer_id}/signals",
            headers=agent).json()
        self.assertEqual(incoming[0]["message"]["sdp"], "offer-sdp")

        answer = c.post(f"/api/v1/agent/direct-transfers/{transfer_id}/signals",
            headers=agent, json={"type": "answer", "sdp": "answer-sdp"})
        self.assertEqual(answer.status_code, 200)
        returned = c.get(f"/api/v1/direct-transfers/{transfer_id}/signals",
            headers=customer).json()
        self.assertEqual(returned[0]["message"]["sdp"], "answer-sdp")

        local_name = f"JOB-{transfer_id[:12]}__sample.txt"
        completed = c.post(f"/api/v1/agent/direct-transfers/{transfer_id}/complete",
            headers=agent, json={"local_filename": local_name,
                "sha256": hashlib.sha256(b"hello").hexdigest(), "size": 5,
                "mime": "text/plain", "page_count": None})
        self.assertEqual(completed.status_code, 200)
        file_id = completed.json()["file_id"]
        self.assertEqual(c.get(f"/api/v1/uploads/{file_id}/content",
            headers=customer).status_code, 409)

        order = c.post("/api/v1/orders", headers=customer,
            json={"file_ids": [file_id], "pages": 1, "copies": 1,
                  "customer_name": "Test Customer", "customer_phone": "+919876543210"})
        self.assertEqual(order.status_code, 200)
        order_id = order.json()["id"]
        approved = c.post(f"/api/v1/owner/orders/{order_id}/status",
            headers=owner, json={"status": "Approved"})
        self.assertEqual(approved.status_code, 200)
        total = int(order.json()["price"].get("total_paise",
            round(order.json()["price"]["total"] * 100)))
        paid = c.post("/api/v1/owner/payments", headers=owner,
            json={"order_id": order_id, "method": "Cash", "amount_paise": total})
        self.assertEqual(paid.status_code, 200)
        queued = c.post(f"/api/v1/owner/orders/{order_id}/status",
            headers=owner, json={"status": "Queued"})
        self.assertEqual(queued.status_code, 200)

        job = c.get("/api/v1/agent/jobs/next", headers=agent).json()["job"]
        self.assertEqual(job["files"][0]["local_filename"], local_name)
        self.assertEqual(c.get(f"/api/v1/agent/jobs/{job['id']}/files/{file_id}",
            headers=agent).status_code, 409)
        submitted = c.post(f"/api/v1/agent/jobs/{job['id']}/status",
            headers=agent, json={"state": "submitted", "spooler_id": "simulated",
                                "detail": "test only"})
        self.assertEqual(submitted.status_code, 200)

        finished = c.post(f"/api/v1/owner/orders/{order_id}/complete",
            headers=owner)
        self.assertEqual(finished.status_code, 200)

        deletion = c.delete(f"/api/v1/owner/files/{file_id}", headers=owner)
        self.assertEqual(deletion.status_code, 200)
        self.assertTrue(deletion.json()["delete_requested"])
        commands = c.get("/api/v1/agent/direct-files/deletions",
            headers=agent).json()
        self.assertEqual(commands[0]["local_filename"], local_name)
        ack = c.post(f"/api/v1/agent/direct-files/deletions/{commands[0]['id']}/ack",
            headers=agent)
        self.assertEqual(ack.status_code, 200)
        remaining = c.get("/api/v1/owner/files", headers=owner).json()
        self.assertNotIn(file_id, [item["id"] for item in remaining])
        c.post(f"/api/v1/owner/agents/{registered.json()['agent_id']}/disable", headers=owner)


if __name__ == "__main__":
    unittest.main()
