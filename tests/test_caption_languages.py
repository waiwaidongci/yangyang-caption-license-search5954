from service.domain import languages
from tests.caption_fixture import CaptionCase


class LanguageTests(CaptionCase):
    def test_locale_chain_does_not_repeat_base_variant(self):
        self.assertEqual(languages.locale_chain("fr_CA", "fr"), ("fr-ca", "fr"))
        self.assertEqual(languages.locale_chain("fr-CA", "en-GB"), ("fr-ca", "fr", "en-gb", "en"))

    def test_chinese_title_has_overlapping_localized_terms(self):
        self.assertEqual(languages.title_terms("礁石清晨"), ["礁石", "石清", "清晨"])
        self.assertEqual(languages.title_terms("Ａ  Reed-bank"), ["a", "reed", "bank"])

    def test_update_replaces_mapping_atomically(self):
        languages.update_aliases(self.db, "en", 0, [{"term": "reed", "canonical": "marsh"}])
        baseline = languages.alias_snapshot(self.db, "en")
        with self.assertRaises(ValueError):
            languages.update_aliases(self.db, "en", 1, [
                {"term": "a", "canonical": "b"}, {"term": "b", "canonical": "c"},
            ])
        self.assertEqual(languages.alias_snapshot(self.db, "en"), baseline)

    def test_alias_expansion_is_specific_to_locale(self):
        languages.update_aliases(self.db, "en", 0, [{"term": "marsh", "canonical": "reed"}])
        results = languages.explain_tokens(self.db, "marsh", "en-CA", "fr")
        self.assertEqual(results["expanded"], {"en-ca": ["marsh"], "en": ["reed"], "fr": ["marsh"]})
        evidence = languages.display_terms(self.db, "en", "marsh")
        self.assertEqual(evidence["replacements"], [{"source": "marsh", "canonical": "reed"}])

    def test_rare_title_term_is_weighted(self):
        terms = languages.query_terms(self.db, "rare common", ("en",))
        frequencies = {"rare": 1, "common": 20}
        rare = languages.rank_title("Rare", ("en",), "en", terms, frequencies, 21)
        common = languages.rank_title("Common", ("en",), "en", terms, frequencies, 21)
        self.assertGreater(rare.score, common.score)

    def test_version_guard_keeps_manual_replacement_from_stale_editor(self):
        first = [{"term": "haze", "canonical": "mist"}]
        second = [{"term": "water", "canonical": "creek"}]
        languages.update_aliases(self.db, "en", 0, first)
        languages.update_aliases(self.db, "en", 1, second)
        with self.assertRaisesRegex(ValueError, "version"):
            languages.update_aliases(self.db, "en", 1, first)
        evidence = languages.explain_tokens(self.db, "haze water", "en", None)
        self.assertEqual(evidence["expanded"]["en"], ["haze", "creek"])
        self.assertEqual(evidence["dictionary_versions"], {"en": 2})

    def test_full_phrase_beats_partial_match_in_same_locale(self):
        terms = languages.query_terms(self.db, "Reed Bank", ("en",))
        full = languages.rank_title("Reed Bank", ("en",), "en", terms, {}, 4)
        partial = languages.rank_title("Reed", ("en",), "en", terms, {}, 4)
        self.assertGreater(full.score, partial.score)
