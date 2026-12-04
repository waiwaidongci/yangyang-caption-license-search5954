from service.domain import workflow
from tests.caption_fixture import CaptionCase, permission, revision, search


class ClearanceTests(CaptionCase):
    quote = search(asset="a1", receipt="test-issuance")

    def setUp(self):
        super().setUp()
        self.live()
        workflow.record_permission(self.db, permission())

    def verify(self, on="2027-02-04"):
        return workflow.verify_delivery(self.db, {"receipt": "test-issuance", "on": on})

    def test_clearance_record_keeps_permission_and_caption_revisions(self):
        issued = workflow.reserve_delivery(self.db, self.quote)
        self.assertTrue(issued["issued"])
        valid = self.verify()
        self.assertEqual(valid["revision"], 1)
        self.assertEqual(valid["permission"]["version"], 1)
        self.assertEqual(valid["checksum"], "a" * 64)

    def test_end_date_is_exclusive_for_delivery(self):
        workflow.reserve_delivery(self.db, self.quote)
        self.assertTrue(self.verify("2027-02-05")["valid"])
        self.assertEqual(self.verify("2027-02-06")["reason"], "outside_delivery_window")

    def test_revocation_invalidates_pending_receipt(self):
        workflow.reserve_delivery(self.db, self.quote)
        workflow.revoke_permission(self.db, dict(grant_id="grant-a1", expected_version=1, reference="withdraw"))
        self.assertFalse(self.verify()["valid"])
        report = workflow.revoke_report(self.db, {"grant_id": "grant-a1"})
        self.assertEqual(report["review_deliveries"][0]["receipt"], "test-issuance")

    def test_revision_change_does_not_copy_rights(self):
        workflow.reserve_delivery(self.db, self.quote)
        workflow.stage(self.db, revision(base_revision=1, checksum="b" * 64))
        workflow.publish(self.db, {"asset": "a1", "revision": 2, "expected_active": 1})
        self.assertEqual(self.verify()["reason"], "revision_changed")
        denied = workflow.reserve_delivery(self.db, dict(self.quote, receipt="new"))
        self.assertEqual(denied["reason"], "revision_not_licensed")

    def test_receipt_identity_cannot_change_after_issue(self):
        original = workflow.reserve_delivery(self.db, self.quote)
        self.assertEqual(workflow.reserve_delivery(self.db, self.quote), original)
        with self.assertRaises(ValueError):
            workflow.reserve_delivery(self.db, dict(self.quote, end="2027-02-07"))

    def test_expiry_work_queue_attaches_pending_deliveries(self):
        workflow.reserve_delivery(self.db, self.quote)
        result = workflow.expiry_report(self.db, {"region": "CA", "start": "2027-02-05", "end": "2027-03-05"})
        self.assertEqual(result["expirations"][0]["scheduled_deliveries"], ["test-issuance"])

    def test_refreshed_license_requires_new_receipt_for_delivery(self):
        workflow.reserve_delivery(self.db, self.quote)
        changed = workflow.record_permission(self.db, permission(expected_version=1,
                                                                 reference="amended memo"))
        self.assertEqual(changed["permission_version"], 2)
        self.assertEqual(self.verify()["reason"], "license_changed")
        pending = dict(self.quote, receipt="new-clearance")
        issued = workflow.reserve_delivery(self.db, pending)
        with_receipt = workflow.verify_delivery(
            self.db, {"receipt": pending["receipt"], "on": "2027-02-04"},
        )
        self.assertEqual(issued["permission_version"], 2)
        self.assertTrue(with_receipt["valid"])

    def test_permission_update_cannot_redirect_clearance_due_to_other_region(self):
        workflow.reserve_delivery(self.db, self.quote)
        workflow.record_permission(self.db, permission(expected_version=1, region="US"))
        self.assertEqual(self.verify()["reason"], "license_changed")
        before = workflow.ACTIONS["search-captions"](self.db, search())
        after = workflow.ACTIONS["search-captions"](self.db, search(region="US"))
        self.assertEqual(before["status"], "nothing_licensed")
        self.assertEqual(after["matched_assets"], ["a1"])

    def test_operation_sequence_survives_reopening_database(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from service.application import Application

        with TemporaryDirectory() as directory:
            path = Path(directory) / "caption.sqlite"
            first = Application(path, workflow.configure, workflow.ACTIONS, ())
            first.dispatch("stage-caption", revision())
            first.dispatch("add-titles", {"asset": "a1", "titles": [{"locale": "en", "title": "Reed Bank"}]})
            first.dispatch("publish-caption", {"asset": "a1", "revision": 1})
            first.dispatch("record-permission", permission())
            first.dispatch("reserve-delivery", self.quote)
            recovered = Application(path, workflow.configure, workflow.ACTIONS, ())
            approved, _ = recovered.dispatch("verify-delivery", {
                "receipt": "test-issuance", "on": "2027-02-05",
            })
            self.assertTrue(approved["valid"])
            self.assertEqual(approved["permission"]["version"], 1)
            self.assertEqual(recovered.recent_actions()[0]["action"], "verify-delivery")

    def test_another_overlapping_permission_does_not_expire_existing_receipt(self):
        workflow.reserve_delivery(self.db, self.quote)
        workflow.record_permission(self.db, permission(grant_id="larger-window", end="2027-03-10"))
        valid = self.verify()
        self.assertTrue(valid["valid"])
        self.assertEqual(valid["permission"]["grant_id"], "grant-a1")
