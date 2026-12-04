"""Eligibility-filtered caption retrieval across localized titles."""
from dataclasses import dataclass

from . import catalog, languages, rights


@dataclass(frozen=True)
class Request:
    query: str
    title_locales: tuple[str, ...]
    subtitle: str | None
    region: str
    purpose: str
    start: object
    end: object
    limit: int
    min_quality: int
    distinct_films: bool

    @classmethod
    def parse(cls, data):
        start, end = rights.day(data["start"]), rights.day(data["end"])
        if end <= start or (end - start).days > 365:
            raise ValueError("Search use window must be 1–365 days")
        limit, quality = data.get("limit", 10), data.get("quality_floor", 0)
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("Limit must be 1–50")
        if type(quality) is not int or not 0 <= quality <= 100:
            raise ValueError("Quality floor must be 0–100")
        distinct = data.get("distinct_films", False)
        if type(distinct) is not bool:
            raise ValueError("distinct_films must be boolean")
        subtitle = catalog.locale(data["subtitle"]) if data.get("subtitle") is not None else None
        return cls(catalog.text(data["query"], 160),
                   languages.locale_chain(data.get("locale", "en"), data.get("fallback_locale")),
                   subtitle, rights.region(data["region"]), rights.purpose(data["purpose"]),
                   start, end, limit, quality, distinct)


def is_language_match(found, requested):
    if requested is None:
        return True
    return found == requested or ("-" not in requested and found.startswith(requested + "-"))


def published_titles(db):
    return list(db.execute(
        """SELECT caption.asset,film,language,revision,quality,script,checksum,
                  caption_title.locale,caption_title.title
           FROM caption JOIN caption_revision USING(asset)
                JOIN caption_title USING(asset)
           WHERE state='published' ORDER BY caption.asset,caption_title.locale,caption_title.title"""
    ))


def candidate_titles(db, request):
    titles = [row for row in published_titles(db)
              if (is_language_match(row["language"], request.subtitle)
                  and row["quality"] >= request.min_quality)]
    terms = languages.query_terms(db, request.query, request.title_locales)
    counts = languages.frequencies(row["title"] for row in titles)
    hits = {}
    for row in titles:
        hit = languages.rank_title(row["title"], request.title_locales, row["locale"],
                                   terms, counts, len(titles))
        if hit is None:
            continue
        prior = hits.get(row["asset"])
        if prior is None or hit.score > prior[1].score:
            hits[row["asset"]] = (row, hit)
    return terms, hits


def candidate_payload(row, hit, permission):
    return {
        "asset": row["asset"], "film": row["film"], "subtitle_language": row["language"],
        "revision": row["revision"], "quality": row["quality"], "script": row["script"],
        "checksum": row["checksum"], "score": round(hit.score * (0.85 + row["quality"] / 500), 6),
        "evidence": {"locale": hit.locale, "title": hit.title, "matched": list(hit.match_terms)},
        "permission": permission,
    }


def diversify(ranked, distinct):
    chosen = []
    seen = set()
    for candidate in ranked:
        if distinct and candidate["film"] in seen:
            continue
        seen.add(candidate["film"])
        chosen.append(candidate)
    return chosen


def search(db, data):
    request = Request.parse(data)
    terms, hits = candidate_titles(db, request)
    valid, perm_blocked = [], 0
    for row, hit in hits.values():
        decision = rights.decision(db, row["asset"], row["revision"], request.region,
                                   request.purpose, request.start, request.end)
        if decision["allowed"]:
            valid.append(candidate_payload(row, hit, decision["permission"]))
        else:
            perm_blocked += 1
    valid.sort(key=lambda row: (-row["score"], -row["quality"], row["asset"]))
    shortlisted = diversify(valid, request.distinct_films)[:request.limit]
    state = "ok" if shortlisted else ("nothing_licensed" if hits else "no_text_match")
    return {"status": state, "matches": shortlisted, "matched_assets": [x["asset"] for x in shortlisted],
            "locale_chain": list(request.title_locales), "dictionary_versions": terms.versions,
            "excluded_by_permissions": perm_blocked}


def explain_asset(db, data):
    request = Request.parse(data)
    asset = catalog.text(data["asset"])
    _, hits = candidate_titles(db, request)
    revision = catalog.revision_record(db, asset)
    if revision is None or asset not in hits:
        return {"asset": asset, "available": False, "reason": "no_published_match", "permission": None}
    eligibility = rights.decision(db, asset, revision.revision, request.region, request.purpose,
                                  request.start, request.end)
    row, hit = hits[asset]
    return {"asset": asset, "available": eligibility["allowed"], "reason": eligibility["reason"],
            "revision": row["revision"],
            "rank_evidence": {"title": hit.title, "locale": hit.locale, "matched": list(hit.match_terms)},
            "permission": eligibility["permission"]}


def matching_languages(db, data):
    request = Request.parse(data)
    _, hits = candidate_titles(db, request)
    encountered = {}
    for row, _ in hits.values():
        decision = rights.decision(db, row["asset"], row["revision"], request.region,
                                   request.purpose, request.start, request.end)
        if decision["allowed"]:
            found = row["language"]
            encountered[found] = encountered.get(found, 0) + 1
    return {"subtitle_languages": dict(sorted(encountered.items())), "region": request.region}


def authorized_count(db, data):
    dispatch = matching_languages(db, data)
    totals = dispatch["subtitle_languages"]
    return {"captions": sum(totals.values()), "region": dispatch["region"],
            "available_locales": sorted(totals)}
