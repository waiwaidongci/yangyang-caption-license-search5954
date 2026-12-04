from service.domain import catalog
from tests.caption_fixture import CaptionCase, revision


class CatalogTests(CaptionCase):
    def test_base_revision_requires_latest_staged(self):
        catalog.insert(self.db, revision())
        with self.assertRaisesRegex(ValueError, "changed"):
            catalog.insert(self.db, revision(checksum="b" * 64))
        self.assertEqual(catalog.insert(self.db, revision(base_revision=1)).revision, 2)

    def test_asset_cannot_switch_languages(self):
        catalog.insert(self.db, revision())
        with self.assertRaisesRegex(ValueError, "identity"):
            catalog.insert(self.db, revision(base_revision=1, language="en"))
        self.assertEqual(catalog.inspect(self.db, "a1")["language"], "fr")

    def test_publishing_replaces_unique_active_version(self):
        self.live()
        catalog.insert(self.db, revision(base_revision=1, quality=94))
        with self.assertRaisesRegex(ValueError, "changed"):
            catalog.publish(self.db, "a1", 2, None)
        catalog.publish(self.db, "a1", 2, 1)
        self.assertEqual(catalog.revision_record(self.db, "a1").quality, 94)
        self.assertEqual(catalog.revision_record(self.db, "a1", 1).state, "archived")

    def test_corrupt_caption_metadata_leaves_no_asset(self):
        for fields in ({"checksum": "bad"}, {"cue_count": False}, {"quality": 101}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                catalog.insert(self.db, revision(**fields))
        self.assertEqual(self.db.execute("SELECT count(*) FROM caption").fetchone()[0], 0)

    def test_localized_title_import_isolates_malformed_rows(self):
        self.live()
        result = catalog.add_titles(self.db, "a1", [
            {"locale": "en", "title": "Ａ Bank"},
            {"locale": "en", "title": "A bank"},
            {"locale": "fr", "title": "...."},
            {"locale": "fr!", "title": "Rives"},
            {"locale": "fr", "title": "Partie Deux"},
        ])
        self.assertEqual(result["accepted"], 2)
        self.assertEqual([row["row"] for row in result["rejected"]], [1, 2, 3])
        self.assertEqual(len(catalog.inspect(self.db, "a1")["titles"]), 4)
