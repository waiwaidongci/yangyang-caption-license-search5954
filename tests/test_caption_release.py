from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from service.application import Application
from service.domain import languages, release, workflow
from service.errors import ServiceError
from tests.caption_fixture import CaptionCase, revision


def publish(case, asset, titles, **kwargs):
    rec = workflow.stage(case.db, revision(asset=asset, **kwargs))
    workflow.labels(case.db, {"asset": asset, "titles": titles})
    workflow.publish(case.db, {"asset": asset, "revision": rec["revision"]})
    return rec


def review(batch="b1", aliases=(), queries=()):
    return {"batch": batch, "locale": "en", "aliases": list(aliases), "queries": list(queries)}


MARSH = {"term": "marsh", "canonical": "reed"}
EXPECT_A1 = {"asset": "a1", "title": "Reed Bank", "terms": ["reed"]}


class StageReviewTests(CaptionCase):
    def setUp(self):
        super().setUp()
        self.live()

    def test_trial_uses_candidate_dictionary_and_baseline_uses_live(self):
        result = release.stage_review(self.db, review(aliases=[MARSH], queries=[
            {"query": "marsh", "expect": EXPECT_A1}, {"query": "reed"}]))
        first, second = result["queries"]
        self.assertEqual((result["base_version"], result["candidates"]), (0, 1))
        self.assertIsNone(first["baseline_first"])
        self.assertEqual(first["trial_first"],
                         {"asset": "a1", "title": "Reed Bank", "matched": ["reed"]})
        self.assertTrue(first["trial_matches_expectation"])
        self.assertFalse(second["confirmed"])
        self.assertIsNone(second["trial_matches_expectation"])

    def test_candidate_rules_match_dictionary_rules(self):
        with self.assertRaisesRegex(ValueError, "directly"):
            release.stage_review(self.db, review(aliases=[
                {"term": "haze", "canonical": "mist"}, {"term": "mist", "canonical": "fog"}]))
        with self.assertRaisesRegex(ValueError, "Duplicate source"):
            release.stage_review(self.db, review(aliases=[
                {"term": "haze", "canonical": "mist"}, {"term": "haze", "canonical": "fog"}]))

    def test_candidate_identical_to_live_alias_is_rejected(self):
        languages.update_aliases(self.db, "en", 0, [MARSH])
        with self.assertRaisesRegex(ValueError, "already in dictionary"):
            release.stage_review(self.db, review(aliases=[MARSH], queries=[{"query": "marsh"}]))

    def test_unknown_batch_is_rejected_everywhere(self):
        for action in (release.launch, release.review_state, release.drop_candidates,
                       release.confirm_queries):
            with self.assertRaisesRegex(ValueError, "batch"):
                action(self.db, {"batch": "missing", "terms": ["marsh"], "queries": []})

    def test_confirm_records_and_supplements_queries(self):
        release.stage_review(self.db, review(aliases=[MARSH], queries=[{"query": "marsh"}]))
        result = release.confirm_queries(self.db, {"batch": "b1", "queries": [
            {"query": "marsh", "expect": EXPECT_A1},
            {"query": "bank", "expect": {"asset": "a1", "title": "Reed Bank", "terms": ["bank"]}}]})
        self.assertEqual(result["confirmed"], 2)
        outcome = release.launch(self.db, {"batch": "b1"})
        self.assertEqual((outcome["fulfilled"], outcome["confirmed"]), (2, 2))


class LaunchTests(CaptionCase):
    def setUp(self):
        super().setUp()
        self.live()

    def test_winning_group_goes_live_as_one_version(self):
        release.stage_review(self.db, review(aliases=[MARSH], queries=[
            {"query": "marsh", "expect": EXPECT_A1}, {"query": "reed"}]))
        outcome = release.launch(self.db, {"batch": "b1"})
        self.assertEqual(outcome["chosen"], [MARSH])
        self.assertEqual((outcome["fulfilled"], outcome["version"], outcome["published"]), (1, 1, True))
        snapshot = languages.alias_snapshot(self.db, "en")
        self.assertEqual((snapshot["aliases"], snapshot["version"]), ({"marsh": "reed"}, 1))

    def test_unconfirmed_query_keeps_old_first_result(self):
        publish(self, "a2", [{"locale": "en", "title": "Bank"}], film="bank-note", quality=100)
        harmful = {"term": "bank", "canonical": "reed"}
        release.stage_review(self.db, review(aliases=[MARSH, harmful], queries=[
            {"query": "marsh", "expect": EXPECT_A1}, {"query": "bank"}]))
        outcome = release.launch(self.db, {"batch": "b1"})
        self.assertEqual(outcome["chosen"], [MARSH])
        self.assertEqual(outcome["fulfilled"], 1)
        state = release.review_state(self.db, {"batch": "b1"})
        by_query = {row["query"]: row for row in state["queries"]}
        self.assertEqual(by_query["bank"]["online_first"]["asset"], "a2")
        self.assertEqual(by_query["bank"]["baseline_first"], "a2")

    def test_impossible_confirmation_does_not_block_others(self):
        release.stage_review(self.db, review(aliases=[MARSH], queries=[
            {"query": "marsh", "expect": EXPECT_A1},
            {"query": "reed", "expect": {"asset": "ghost", "title": "Reed Bank", "terms": ["reed"]}}]))
        outcome = release.launch(self.db, {"batch": "b1"})
        self.assertEqual((outcome["fulfilled"], outcome["chosen"]), (1, [MARSH]))
        state = release.review_state(self.db, {"batch": "b1"})
        self.assertEqual(state["pending_review"], ["reed"])

    def test_titles_added_during_review_are_reverified_in_storage_order(self):
        release.stage_review(self.db, review(aliases=[MARSH],
                                             queries=[{"query": "marsh", "expect": EXPECT_A1}]))
        publish(self, "a2", [{"locale": "en", "title": "Reed Shore"}], film="shore", quality=100)
        outcome = release.launch(self.db, {"batch": "b1"})
        self.assertEqual((outcome["fulfilled"], outcome["chosen"], outcome["published"]), (0, [], False))
        self.assertEqual(languages.current_version(self.db, "en"), 0)
        state = release.review_state(self.db, {"batch": "b1"})
        self.assertIsNone(state["queries"][0]["online_first"])
        self.assertEqual(state["pending_review"], ["marsh"])

    def test_equal_score_titles_resolve_by_storage_order(self):
        workflow.labels(self.db, {"asset": "a1", "titles": [
            {"locale": "en", "title": "Reed Bank"}, {"locale": "en", "title": "Bank Reed"}]})
        release.stage_review(self.db, review(
            aliases=[{"term": "marsh", "canonical": "creek"}],
            queries=[{"query": "reed", "expect": EXPECT_A1}]))
        self.assertEqual(release.launch(self.db, {"batch": "b1"})["fulfilled"], 1)
        state = release.review_state(self.db, {"batch": "b1"})
        self.assertEqual(state["queries"][0]["online_first"]["title"], "Reed Bank")

    def test_retry_does_not_republish(self):
        release.stage_review(self.db, review(aliases=[MARSH],
                                             queries=[{"query": "marsh", "expect": EXPECT_A1}]))
        first = release.launch(self.db, {"batch": "b1"})
        again = release.launch(self.db, {"batch": "b1"})
        self.assertTrue(first["published"])
        self.assertFalse(again["published"])
        self.assertEqual(again["version"], first["version"])
        self.assertEqual(again["chosen"], first["chosen"])
        self.assertEqual(languages.current_version(self.db, "en"), 1)

    def test_dictionary_version_guard(self):
        release.stage_review(self.db, review(aliases=[MARSH],
                                             queries=[{"query": "marsh", "expect": EXPECT_A1}]))
        with self.assertRaisesRegex(ValueError, "version"):
            release.launch(self.db, {"batch": "b1", "expected_version": 3})
        outcome = release.launch(self.db, {"batch": "b1", "expected_version": 0})
        self.assertTrue(outcome["published"])


class DropAndRecomputeTests(CaptionCase):
    def setUp(self):
        super().setUp()
        self.live()
        release.stage_review(self.db, review(aliases=[
            MARSH, {"term": "bank", "canonical": "shore"}], queries=[
            {"query": "marsh", "expect": EXPECT_A1},
            {"query": "reed bank",
             "expect": {"asset": "a1", "title": "Reed Bank", "terms": ["reed"]}}]))

    def test_drop_recomputes_with_remaining_candidates_and_restores_dictionary(self):
        first = release.launch(self.db, {"batch": "b1"})
        self.assertEqual((first["fulfilled"], first["version"]), (2, 1))
        self.assertEqual(languages.alias_snapshot(self.db, "en")["aliases"],
                         {"marsh": "reed", "bank": "shore"})
        dropped = release.drop_candidates(self.db, {"batch": "b1", "terms": ["bank"]})
        self.assertEqual(dropped["dropped"], ["bank"])
        second = release.launch(self.db, {"batch": "b1"})
        self.assertEqual((second["fulfilled"], second["version"], second["published"]), (1, 2, True))
        self.assertEqual(second["chosen"], [])  # marsh→reed is already live in the base dictionary
        snapshot = languages.alias_snapshot(self.db, "en")
        self.assertEqual((snapshot["aliases"], snapshot["version"]), ({"marsh": "reed"}, 2))
        state = release.review_state(self.db, {"batch": "b1"})
        self.assertEqual(state["pending_review"], ["reed bank"])

    def test_dropped_prior_live_alias_is_restored(self):
        publish(self, "a2", [{"locale": "en", "title": "Creek Side"}], film="creek-side")
        languages.update_aliases(self.db, "en", 0, [{"term": "bank", "canonical": "shore"}])
        release.stage_review(self.db, {"batch": "b2", "locale": "en", "aliases": [
            {"term": "bank", "canonical": "creek"}], "queries": [
            {"query": "bank", "expect": {"asset": "a2", "title": "Creek Side", "terms": ["creek"]}}]})
        first = release.launch(self.db, {"batch": "b2"})
        self.assertEqual(first["chosen"], [{"term": "bank", "canonical": "creek"}])
        self.assertEqual(languages.alias_snapshot(self.db, "en")["aliases"]["bank"], "creek")
        release.drop_candidates(self.db, {"batch": "b2", "terms": ["bank"]})
        release.launch(self.db, {"batch": "b2"})
        self.assertEqual(languages.alias_snapshot(self.db, "en")["aliases"]["bank"], "shore")

    def test_unknown_candidate_term_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Unknown alias candidates"):
            release.drop_candidates(self.db, {"batch": "b1", "terms": ["creek"]})


class ReleaseApplicationTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.app = Application(Path(directory.name) / "release.sqlite3",
                               workflow.configure, workflow.ACTIONS, workflow.REPLAY_ACTIONS)

    def stage_batch(self):
        self.app.dispatch("stage-caption", revision())
        self.app.dispatch("add-titles", {"asset": "a1", "titles": [{"locale": "en", "title": "Reed Bank"}]})
        self.app.dispatch("publish-caption", {"asset": "a1", "revision": 1})
        self.app.dispatch("stage-alias-review", review(aliases=[MARSH],
                                                       queries=[{"query": "marsh", "expect": EXPECT_A1}]))

    def test_interrupted_launch_retry_replays_without_republishing(self):
        self.stage_batch()
        first, replayed = self.app.dispatch("launch-aliases", {"batch": "b1"}, "go-live-1")
        self.assertFalse(replayed)
        retry, replayed = self.app.dispatch("launch-aliases", {"batch": "b1"}, "go-live-1")
        self.assertTrue(replayed)
        self.assertEqual(retry, first)
        later, replayed = self.app.dispatch("launch-aliases", {"batch": "b1"}, "go-live-2")
        self.assertFalse(replayed)
        self.assertFalse(later["published"])
        snapshot, _ = self.app.dispatch("alias-state", {"locale": "en"})
        self.assertEqual(snapshot["version"], 1)

    def test_restaging_a_batch_conflicts(self):
        self.stage_batch()
        with self.assertRaises(ServiceError) as caught:
            self.app.dispatch("stage-alias-review",
                              review(aliases=[MARSH], queries=[{"query": "marsh"}]))
        self.assertEqual(caught.exception.status, 409)

    def test_read_back_reports_online_first_and_pending_queries(self):
        self.stage_batch()
        self.app.dispatch("launch-aliases", {"batch": "b1"})
        state, _ = self.app.dispatch("alias-review-state", {"batch": "b1"})
        self.assertEqual(state["dictionary_version"], 1)
        self.assertEqual(state["release"]["chosen"], [MARSH])
        row, = state["queries"]
        self.assertEqual(row["online_first"],
                         {"asset": "a1", "title": "Reed Bank", "matched": ["reed"]})
        self.assertTrue(row["fulfilled"])
        self.assertEqual(state["pending_review"], [])
