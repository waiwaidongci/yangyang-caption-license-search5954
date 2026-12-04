"""Caption usage windows and revision-specific authorization."""
from dataclasses import dataclass
from datetime import date
import re

from . import catalog

DDL = (
    """CREATE TABLE IF NOT EXISTS permission(
        grant_id TEXT NOT NULL, version INTEGER NOT NULL,
        asset TEXT NOT NULL, revision INTEGER NOT NULL,
        region TEXT NOT NULL, purpose TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL,
        reference TEXT NOT NULL, revoked INTEGER NOT NULL DEFAULT 0,
        FOREIGN KEY(asset,revision) REFERENCES caption_revision(asset,revision),
        PRIMARY KEY(grant_id,version)
    )""",
    """CREATE INDEX IF NOT EXISTS permissions_asset
       ON permission(asset,revision,region,purpose,start,end)""",
)
PURPOSES = {"broadcast", "screening", "streaming", "education"}


def day(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("Date must use YYYY-MM-DD")
    return date.fromisoformat(value)


def region(value):
    value = catalog.text(value, 2).upper()
    if not re.fullmatch("[A-Z]{2}", value):
        raise ValueError("Region must consist of two letters")
    return value


def purpose(value):
    if value not in PURPOSES:
        raise ValueError("Unknown usage purpose")
    return value


@dataclass(frozen=True)
class Permission:
    grant_id: str
    version: int
    asset: str
    revision: int
    region: str
    purpose: str
    start: str
    end: str
    reference: str
    revoked: int = 0

    @classmethod
    def parse(cls, data, version):
        start, end = day(data["start"]), day(data["end"])
        if start >= end:
            raise ValueError("Permission duration must be positive")
        revision = data["revision"]
        if type(revision) is not int or revision <= 0:
            raise ValueError("Permission needs a caption revision")
        return cls(catalog.text(data["grant_id"]), version, catalog.text(data["asset"]), revision,
                   region(data["region"]), purpose(data["purpose"]), str(start), str(end),
                   catalog.text(data["reference"]))

    def details(self):
        return {"grant_id": self.grant_id, "version": self.version, "region": self.region,
                "purpose": self.purpose, "start": self.start, "end": self.end,
                "reference": self.reference, "revision": self.revision}


def current(db, grant_id):
    row = db.execute("SELECT * FROM permission WHERE grant_id=? ORDER BY version DESC LIMIT 1",
                     (catalog.text(grant_id),)).fetchone()
    return Permission(*tuple(row)) if row else None


def save(db, data):
    existing = current(db, data["grant_id"])
    expected = data.get("expected_version", 0)
    if type(expected) is not int or expected != (existing.version if existing else 0):
        raise ValueError("Permission version conflict")
    permission = Permission.parse(data, expected + 1)
    if catalog.revision_record(db, permission.asset, permission.revision) is None:
        raise ValueError("Caption revision is missing")
    if existing and permission.asset != existing.asset:
        raise ValueError("Cannot move a permission identifier to another asset")
    db.execute(
        "INSERT INTO permission VALUES(?,?,?,?,?,?,?,?,?,0)",
        (permission.grant_id, permission.version, permission.asset, permission.revision,
         permission.region, permission.purpose, permission.start, permission.end, permission.reference),
    )
    return permission


def revoke(db, grant_id, expected, reference):
    record = current(db, grant_id)
    if record is None or record.version != expected or record.revoked:
        raise ValueError("Active permission version does not match")
    db.execute(
        "INSERT INTO permission VALUES(?,?,?,?,?,?,?,?,?,1)",
        (record.grant_id, record.version + 1, record.asset, record.revision, record.region,
         record.purpose, record.start, record.end, catalog.text(reference)),
    )
    return current(db, grant_id)


def matching(db, asset, revision, where, use, start, end):
    if start >= end:
        raise ValueError("Use window must have positive length")
    query = """
        SELECT permission.* FROM permission
        JOIN (SELECT grant_id,max(version) AS version FROM permission GROUP BY grant_id)
            AS latest USING(grant_id,version)
        WHERE revoked=0 AND asset=? AND revision=? AND region=? AND purpose=?
            AND start<=? AND end>=? ORDER BY end DESC, start, grant_id
    """
    return [Permission(*tuple(row)) for row in db.execute(
        query, (asset, revision, region(where), purpose(use), str(start), str(end))
    )]


def activity(db, asset):
    asset = catalog.text(asset)
    return [dict(row) for row in db.execute(
        """SELECT grant_id,version,revision,region,purpose,start,end,revoked
           FROM permission WHERE asset=? ORDER BY grant_id,version DESC""",
        (asset,),
    )]


def decision(db, asset, revision, where, use, start, end):
    all_grants = activity(db, asset)
    candidates = matching(db, asset, revision, where, use, start, end)
    if candidates:
        return {"allowed": True, "reason": "authorized", "permission": candidates[0].details()}
    if not all_grants:
        reason = "no_grants"
    elif all(row["revision"] != revision for row in all_grants):
        reason = "revision_not_licensed"
    else:
        reason = "no_active_grant_for_window"
    return {"allowed": False, "reason": reason, "permission": None}


def upcoming_expirations(db, when, until, where):
    if until <= when or (until - when).days > 366:
        raise ValueError("Expiry report requires a window of 1–366 days")
    return [Permission(*tuple(row)) for row in db.execute(
        """SELECT permission.* FROM permission JOIN
           (SELECT grant_id,max(version) AS version FROM permission GROUP BY grant_id) AS latest
           USING(grant_id,version)
           WHERE revoked=0 AND region=? AND end>=? AND end<?
           ORDER BY end,asset,grant_id""", (region(where), str(when), str(until))
    )]
