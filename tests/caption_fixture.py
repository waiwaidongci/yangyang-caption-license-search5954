import sqlite3
import unittest

from service.domain import workflow


def revision(**kwargs):
    return dict({"asset": "a1", "film": "reed", "language": "fr", "script": "latin",
                 "source": "archive", "cue_count": 40, "quality": 90, "checksum": "a" * 64}, **kwargs)


def permission(**kwargs):
    return dict({"grant_id": "grant-a1", "asset": "a1", "revision": 1, "region": "CA",
                 "purpose": "screening", "start": "2027-02-01", "end": "2027-03-01",
                 "reference": "letter 9"}, **kwargs)


def search(**kwargs):
    return dict({"query": "reed", "locale": "en-CA", "fallback_locale": "fr", "region": "CA",
                 "purpose": "screening", "start": "2027-02-04", "end": "2027-02-06"}, **kwargs)


class CaptionCase(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        workflow.configure(self.db)
        self.addCleanup(self.db.close)

    def live(self, **kwargs):
        value = revision(**kwargs)
        rec = workflow.stage(self.db, value)
        workflow.publish(self.db, {"asset": value["asset"], "revision": rec["revision"]})
        workflow.labels(self.db, {"asset": value["asset"], "titles": [
            {"locale": "en", "title": "Reed Bank"},
            {"locale": "fr", "title": "Rive aux Roseaux"},
        ]})
        return rec
