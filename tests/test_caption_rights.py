from service.domain import rights
from tests.caption_fixture import CaptionCase, permission


class RightsTests(CaptionCase):
    def setUp(self):
        super().setUp()
        self.live()

    def decision(self, where="CA", use="screening", start="2027-02-04", end="2027-02-06"):
        return rights.decision(self.db, "a1", 1, where, use, rights.day(start), rights.day(end))

    def test_neither_region_nor_purpose_can_be_inferred(self):
        rights.save(self.db, permission())
        self.assertTrue(self.decision()["allowed"])
        self.assertFalse(self.decision(where="US")["allowed"])
        self.assertFalse(self.decision(use="streaming")["allowed"])

    def test_adjacent_intervals_do_not_combine_permissions(self):
        rights.save(self.db, permission(end="2027-02-05"))
        rights.save(self.db, permission(grant_id="grant-2", start="2027-02-05"))
        self.assertFalse(self.decision()["allowed"])
        self.assertTrue(self.decision(end="2027-02-05")["allowed"])
        self.assertTrue(self.decision(start="2027-02-05")["allowed"])

    def test_only_latest_version_of_each_grant_applies(self):
        rights.save(self.db, permission())
        rights.revoke(self.db, "grant-a1", 1, "withdrew")
        self.assertEqual(rights.current(self.db, "grant-a1").version, 2)
        self.assertFalse(self.decision()["allowed"])
        self.assertEqual([row["revoked"] for row in rights.activity(self.db, "a1")], [1, 0])

    def test_stale_mutation_cannot_revive_a_grant(self):
        rights.save(self.db, permission())
        rights.revoke(self.db, "grant-a1", 1, "withdrew")
        with self.assertRaises(ValueError):
            rights.save(self.db, permission(expected_version=1))
        self.assertFalse(self.decision()["allowed"])

    def test_expiry_report_uses_unrevoked_current_versions(self):
        rights.save(self.db, permission())
        rights.save(self.db, permission(grant_id="g2", end="2027-02-15"))
        rights.revoke(self.db, "grant-a1", 1, "withdrew")
        upcoming = rights.upcoming_expirations(self.db, rights.day("2027-02-01"),
                                               rights.day("2027-03-01"), "CA")
        self.assertEqual([record.grant_id for record in upcoming], ["g2"])

    def test_historical_permission_does_not_keep_next_revision_searchable(self):
        from service.domain import catalog

        rights.save(self.db, permission())
        catalog.insert(self.db, {"asset": "a1", "film": "reed", "language": "fr",
                                 "base_revision": 1, "script": "latin", "source": "archive",
                                 "cue_count": 51, "quality": 93, "checksum": "b" * 64})
        catalog.publish(self.db, "a1", 2, 1)
        second = rights.decision(self.db, "a1", 2, "CA", "screening",
                                  rights.day("2027-02-04"), rights.day("2027-02-06"))
        self.assertFalse(second["allowed"])
        self.assertEqual(second["reason"], "revision_not_licensed")

    def test_overlapping_permissions_choose_longer_cover_then_identifier(self):
        rights.save(self.db, permission(grant_id="B", end="2027-02-10"))
        rights.save(self.db, permission(grant_id="C", end="2027-02-12"))
        rights.save(self.db, permission(grant_id="A", end="2027-02-12"))
        chosen = self.decision()["permission"]
        self.assertEqual(chosen["grant_id"], "A")
        self.assertEqual(chosen["end"], "2027-02-12")
        rights.revoke(self.db, "A", 1, "cancelled")
        fallback = self.decision()["permission"]
        self.assertEqual(fallback["grant_id"], "C")
