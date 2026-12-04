from service.domain import retrieval, rights
from tests.caption_fixture import CaptionCase, permission, search


class RetrievalTests(CaptionCase):
    def setUp(self):
        super().setUp()
        self.live()

    def test_rights_rejections_visible_as_empty_reason(self):
        before = retrieval.search(self.db, search())
        self.assertEqual(before["status"], "nothing_licensed")
        self.assertEqual(before["excluded_by_permissions"], 1)
        rights.save(self.db, permission())
        after = retrieval.search(self.db, search())
        self.assertEqual(after["matched_assets"], ["a1"])
        self.assertEqual(after["matches"][0]["evidence"]["matched"], ["reed"])

    def test_localized_phrase_can_find_different_language_caption(self):
        rights.save(self.db, permission())
        hits = retrieval.search(self.db, search(query="roseaux", locale="fr", subtitle="fr"))
        self.assertEqual(hits["matches"][0]["evidence"]["locale"], "fr")
        self.assertEqual(hits["matches"][0]["subtitle_language"], "fr")

    def test_language_and_quality_filters_precede_permission_counts(self):
        rights.save(self.db, permission())
        self.assertEqual(retrieval.search(self.db, search(subtitle="es"))["excluded_by_permissions"], 0)
        self.assertEqual(retrieval.search(self.db, search(quality_floor=91))["status"], "no_text_match")
        self.assertEqual(retrieval.search(self.db, search(quality_floor=90))["status"], "ok")

    def test_diversity_applies_after_rights_check(self):
        self.live(asset="higher-but-unavailable", quality=100)
        self.live(asset="other", film="other-film", quality=92)
        rights.save(self.db, permission())
        rights.save(self.db, permission(grant_id="other-grant", asset="other"))
        hits = retrieval.search(self.db, search(distinct_films=True, limit=2))
        self.assertEqual(set(hits["matched_assets"]), {"a1", "other"})

    def test_authorized_facets_report_no_hidden_language(self):
        self.live(asset="a2", language="en")
        rights.save(self.db, permission())
        self.assertEqual(retrieval.matching_languages(self.db, search())["subtitle_languages"], {"fr": 1})
        self.assertEqual(retrieval.authorized_count(self.db, search())["captions"], 1)
