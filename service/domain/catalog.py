"""Versioned caption assets and release notes."""
from dataclasses import dataclass
import re
import unicodedata

DDL = (
    """CREATE TABLE IF NOT EXISTS caption(
        asset TEXT PRIMARY KEY, film TEXT NOT NULL, language TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS caption_revision(
        asset TEXT NOT NULL REFERENCES caption(asset), revision INTEGER NOT NULL,
        script TEXT NOT NULL, source TEXT NOT NULL, cues INTEGER NOT NULL,
        quality INTEGER NOT NULL, state TEXT NOT NULL, checksum TEXT NOT NULL,
        PRIMARY KEY(asset,revision)
    )""",
    """CREATE UNIQUE INDEX IF NOT EXISTS active_revision
       ON caption_revision(asset) WHERE state='published'""",
    """CREATE TABLE IF NOT EXISTS caption_title(
        asset TEXT NOT NULL REFERENCES caption(asset), locale TEXT NOT NULL,
        title TEXT NOT NULL, normalized TEXT NOT NULL, PRIMARY KEY(asset,locale,title)
    )""",
)
LOCALE = re.compile(r"[a-z]{2,3}(?:-[A-Za-z]{2,8})?\Z")


def text(value, maximum=120):
    if not isinstance(value, str):
        raise ValueError("Text field must be a string")
    value = unicodedata.normalize("NFKC", value).strip()
    if not 1 <= len(value) <= maximum or any(unicodedata.category(c)[0] == "C" for c in value):
        raise ValueError(f"Text must contain 1–{maximum} visible characters")
    return value


def locale(value):
    label = text(value, 15).replace("_", "-")
    if not LOCALE.fullmatch(label):
        raise ValueError("Malformed language tag")
    return label.lower()


def normalized(value):
    return " ".join(re.findall(r"[^\W_]+", value.casefold()))


@dataclass(frozen=True)
class Revision:
    asset: str
    revision: int
    script: str
    source: str
    cues: int
    quality: int
    state: str
    checksum: str

    @classmethod
    def parse(cls, value, revision):
        checksum = text(value["checksum"], 64).lower()
        if not re.fullmatch(r"[0-9a-f]{64}", checksum):
            raise ValueError("Checksum must use 64 hexadecimal characters")
        cues, quality = value["cue_count"], value["quality"]
        if type(cues) is not int or not 1 <= cues <= 30000:
            raise ValueError("Cue count outside 1–30000")
        if type(quality) is not int or not 0 <= quality <= 100:
            raise ValueError("Quality outside 0–100")
        return cls(text(value["asset"]), revision, text(value["script"]), text(value["source"]),
                   cues, quality, "draft", checksum)


def revision_record(db, asset, revision=None):
    asset = text(asset)
    if revision is None:
        row = db.execute(
            "SELECT * FROM caption_revision WHERE asset=? AND state='published'", (asset,)
        ).fetchone()
    else:
        if type(revision) is not int or revision < 1:
            raise ValueError("Invalid revision number")
        row = db.execute(
            "SELECT * FROM caption_revision WHERE asset=? AND revision=?", (asset, revision)
        ).fetchone()
    return Revision(*tuple(row)) if row else None


def insert(db, data):
    asset, film, language = text(data["asset"]), text(data["film"]), locale(data["language"])
    existing = db.execute("SELECT film,language FROM caption WHERE asset=?", (asset,)).fetchone()
    if existing and tuple(existing) != (film, language):
        raise ValueError("Asset identity cannot change film or language")
    latest = db.execute(
        "SELECT coalesce(max(revision),0) FROM caption_revision WHERE asset=?", (asset,)
    ).fetchone()[0]
    if type(data.get("base_revision", 0)) is not int or data.get("base_revision", 0) != latest:
        raise ValueError("Latest caption revision has changed")
    revision = Revision.parse(data, latest + 1)
    db.execute("INSERT OR IGNORE INTO caption VALUES(?,?,?)", (asset, film, language))
    db.execute("INSERT INTO caption_revision VALUES(?,?,?,?,?,?,?,?)",
               (revision.asset, revision.revision, revision.script, revision.source,
                revision.cues, revision.quality, revision.state, revision.checksum))
    return revision


def publish(db, asset, revision, expected):
    current = revision_record(db, asset)
    if (current.revision if current else None) != expected:
        raise ValueError("Published revision changed")
    draft = revision_record(db, asset, revision)
    if draft is None or draft.state != "draft":
        raise ValueError("A draft caption revision is required")
    db.execute("UPDATE caption_revision SET state='archived' WHERE asset=? AND state='published'",
               (draft.asset,))
    db.execute("UPDATE caption_revision SET state='published' WHERE asset=? AND revision=?",
               (draft.asset, draft.revision))
    return revision_record(db, draft.asset, draft.revision)


def add_titles(db, asset, titles):
    asset = text(asset)
    if not db.execute("SELECT 1 FROM caption WHERE asset=?", (asset,)).fetchone():
        raise ValueError("Caption asset is unknown")
    if not isinstance(titles, list) or not 1 <= len(titles) <= 60:
        raise ValueError("Provide 1–60 caption title variants")
    duplicate = set()
    rejected = []
    for index, row in enumerate(titles):
        try:
            language = locale(row["locale"])
            title = text(row["title"], 180)
            tokens = normalized(title)
            if not tokens:
                raise ValueError("Title contains no searchable tokens")
            if (language, tokens) in duplicate:
                raise ValueError("Duplicate localized title")
        except (ValueError, KeyError, TypeError) as exc:
            rejected.append({"row": index, "error": str(exc)})
            continue
        duplicate.add((language, tokens))
        db.execute("INSERT OR IGNORE INTO caption_title VALUES(?,?,?,?)",
                   (asset, language, title, tokens))
    return {"asset": asset, "accepted": len(duplicate), "rejected": rejected}


def inspect(db, asset):
    asset = text(asset)
    row = db.execute("SELECT * FROM caption WHERE asset=?", (asset,)).fetchone()
    if row is None:
        raise ValueError("Caption asset is unknown")
    versions = [dict(row) for row in db.execute(
        "SELECT revision,state,quality,cues,source FROM caption_revision WHERE asset=? ORDER BY revision DESC",
        (asset,),
    )]
    titles = [dict(row) for row in db.execute(
        "SELECT locale,title FROM caption_title WHERE asset=? ORDER BY locale,title", (asset,),
    )]
    return {**dict(row), "versions": versions, "titles": titles}
