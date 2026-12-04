"""Staged trial searches and grouped go-live for localized title aliases."""
from itertools import combinations
import json

from . import catalog, languages

DDL = (
    """CREATE TABLE IF NOT EXISTS alias_batch(
        batch TEXT PRIMARY KEY, locale TEXT NOT NULL, base_version INTEGER NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS alias_candidate(
        batch TEXT NOT NULL REFERENCES alias_batch(batch),
        term TEXT NOT NULL, canonical TEXT NOT NULL, prior TEXT,
        dropped INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(batch,term)
    )""",
    """CREATE TABLE IF NOT EXISTS alias_query(
        batch TEXT NOT NULL REFERENCES alias_batch(batch),
        query TEXT NOT NULL, expect_asset TEXT, expect_title TEXT,
        expect_terms TEXT, baseline_asset TEXT, PRIMARY KEY(batch,query)
    )""",
    """CREATE TABLE IF NOT EXISTS alias_release(
        batch TEXT PRIMARY KEY REFERENCES alias_batch(batch),
        version INTEGER NOT NULL, chosen TEXT NOT NULL,
        fulfilled INTEGER NOT NULL, candidate_state TEXT NOT NULL
    )""",
)
# Bounds keep the exact subset search deterministic and fast.
MAX_QUERY_CANDIDATES = 8
MAX_COMPONENT = 12


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def batch_row(db, value):
    batch = catalog.text(value)
    row = db.execute("SELECT * FROM alias_batch WHERE batch=?", (batch,)).fetchone()
    if row is None:
        raise ValueError("Alias review batch is unknown")
    return row


def live_mapping(db, selected):
    return dict(db.execute("SELECT token,canonical FROM locale_alias WHERE locale=?", (selected,)))


def catalog_titles(db):
    # Storage order (rowid) so concurrently added titles re-verify deterministically.
    return list(db.execute(
        """SELECT caption.asset,caption_revision.quality,caption_title.locale,caption_title.title
           FROM caption JOIN caption_revision USING(asset)
                JOIN caption_title USING(asset)
           WHERE state='published' ORDER BY caption_title.rowid"""
    ))


def first_hit(titles, counts, query, selected, mapping):
    base = tuple(languages.title_terms(query))
    if not base:
        return None
    terms = languages.QueryTerms(base, {selected: tuple(mapping.get(term, term) for term in base)}, {})
    best = {}
    for row in titles:
        hit = languages.rank_title(row["title"], (selected,), row["locale"], terms, counts, len(titles))
        if hit is None:
            continue
        prior = best.get(row["asset"])
        if prior is None or hit.score > prior[1].score:
            best[row["asset"]] = (row, hit)
    if not best:
        return None
    row, hit = min(best.values(),
                   key=lambda pair: (-round(pair[1].score * (0.85 + pair[0]["quality"] / 500), 6),
                                     -pair[0]["quality"], pair[0]["asset"]))
    return {"asset": row["asset"], "title": hit.title, "matched": list(hit.match_terms)}


def asset_of(first):
    return first["asset"] if first is not None else None


def matches(expect, first):
    return (first is not None and first["asset"] == expect["asset"]
            and first["title"] == expect["title"] and first["matched"] == expect["matched"])


def expectation(value):
    if not isinstance(value, dict):
        raise ValueError("Expectation must be an object")
    terms = value["terms"]
    if not isinstance(terms, list) or not 1 <= len(terms) <= 20:
        raise ValueError("Provide 1–20 expected terms")
    matched = set()
    for term in terms:
        parts = languages.title_terms(term)
        if len(parts) != 1:
            raise ValueError("Each expected term must be one token")
        matched.add(parts[0])
    return {"asset": catalog.text(value["asset"]), "title": catalog.text(value["title"], 180),
            "matched": sorted(matched)}


def query_rows(db, batch):
    rows = db.execute("SELECT * FROM alias_query WHERE batch=? ORDER BY rowid", (batch,)).fetchall()
    prepared = []
    for row in rows:
        expect = None
        if row["expect_asset"] is not None:
            expect = {"asset": row["expect_asset"], "title": row["expect_title"],
                      "matched": json.loads(row["expect_terms"])}
        prepared.append({"query": row["query"], "expect": expect, "baseline": row["baseline_asset"]})
    return prepared


def choose(titles, selected, mapping, candidates, queries):
    """Pick the candidate subset fulfilling the most confirmed queries while every
    unconfirmed query keeps the first asset it had under the old dictionary."""
    counts = languages.frequencies(row["title"] for row in titles)
    by_term = {candidate["term"]: candidate["canonical"] for candidate in candidates}
    prepared = []
    for item in queries:
        base = tuple(languages.title_terms(item["query"]))
        relevant = tuple(term for term in by_term if term in base)
        if len(relevant) > MAX_QUERY_CANDIDATES:
            raise ValueError("Too many alias candidates touch one query")
        outcomes = {}
        for size in range(len(relevant) + 1):
            for combo in combinations(relevant, size):
                trial = mapping if not combo else {**mapping, **{term: by_term[term] for term in combo}}
                outcomes[frozenset(combo)] = first_hit(titles, counts, item["query"], selected, trial)
        prepared.append({"expect": item["expect"], "relevant": relevant, "outcomes": outcomes})
    # Candidates sharing a query interact; independent components optimize separately.
    parent = {term: term for term in by_term}

    def find(term):
        while parent[term] != term:
            parent[term] = parent[parent[term]]
            term = parent[term]
        return term

    for item in prepared:
        for term in item["relevant"][1:]:
            left, right = find(item["relevant"][0]), find(term)
            if left != right:
                parent[left] = right
    components = {}
    for term in by_term:
        components.setdefault(find(term), []).append(term)
    fulfilled = sum(
        1 for item in prepared
        if not item["relevant"] and item["expect"] is not None
        and matches(item["expect"], item["outcomes"][frozenset()])
    )
    chosen = []
    for group in components.values():
        if len(group) > MAX_COMPONENT:
            raise ValueError("Too many interacting alias candidates")
        members = [item for item in prepared
                   if item["relevant"] and not set(item["relevant"]).isdisjoint(group)]
        best_score, best_subset = -1, frozenset()
        for mask in range(1 << len(group)):
            subset = frozenset(group[i] for i in range(len(group)) if mask & (1 << i))
            score = 0
            for item in members:
                outcome = item["outcomes"][subset & frozenset(item["relevant"])]
                if item["expect"] is None:
                    if asset_of(outcome) != asset_of(item["outcomes"][frozenset()]):
                        score = None
                        break
                elif matches(item["expect"], outcome):
                    score += 1
            if score is None:
                continue
            if (score > best_score
                    or (score == best_score and len(subset) < len(best_subset))
                    or (score == best_score and len(subset) == len(best_subset)
                        and sorted(subset) < sorted(best_subset))):
                best_score, best_subset = score, subset
        chosen.extend(sorted(best_subset))
        fulfilled += best_score
    return sorted(chosen), fulfilled


def stage_review(db, data):
    batch = catalog.text(data["batch"])
    selected = catalog.locale(data["locale"])
    pairs = languages.checked_pairs(data["aliases"])
    rows = data["queries"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= 100:
        raise ValueError("Provide 1–100 review queries")
    live = live_mapping(db, selected)
    for term, canonical in pairs.items():
        if live.get(term) == canonical:
            raise ValueError(f"Alias already in dictionary: {term}")
    version = languages.current_version(db, selected)
    db.execute("INSERT INTO alias_batch VALUES(?,?,?)", (batch, selected, version))
    for term, canonical in pairs.items():
        db.execute("INSERT INTO alias_candidate VALUES(?,?,?,?,0)",
                   (batch, term, canonical, live.get(term)))
    titles = catalog_titles(db)
    counts = languages.frequencies(row["title"] for row in titles)
    trial_mapping = {**live, **pairs}
    seen = set()
    results = []
    for row in rows:
        query = catalog.text(row["query"], 160)
        if query in seen:
            raise ValueError("Duplicate review query")
        seen.add(query)
        expect = expectation(row["expect"]) if row.get("expect") is not None else None
        baseline = first_hit(titles, counts, query, selected, live)
        trial = first_hit(titles, counts, query, selected, trial_mapping)
        db.execute("INSERT INTO alias_query VALUES(?,?,?,?,?,?)",
                   (batch, query, expect["asset"] if expect else None,
                    expect["title"] if expect else None,
                    dump(expect["matched"]) if expect else None,
                    baseline["asset"] if baseline else None))
        results.append({"query": query, "confirmed": expect is not None,
                        "baseline_first": baseline["asset"] if baseline else None,
                        "trial_first": trial,
                        "trial_matches_expectation": matches(expect, trial) if expect else None})
    return {"batch": batch, "locale": selected, "base_version": version,
            "candidates": len(pairs), "queries": results}


def confirm_queries(db, data):
    batch = batch_row(db, data["batch"])
    rows = data["queries"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= 100:
        raise ValueError("Provide 1–100 confirmations")
    titles = catalog_titles(db)
    counts = languages.frequencies(row["title"] for row in titles)
    mapping = live_mapping(db, batch["locale"])
    confirmed = 0
    for row in rows:
        query = catalog.text(row["query"], 160)
        expect = expectation(row["expect"])
        exists = db.execute("SELECT 1 FROM alias_query WHERE batch=? AND query=?",
                            (batch["batch"], query)).fetchone()
        if exists:
            db.execute(
                "UPDATE alias_query SET expect_asset=?,expect_title=?,expect_terms=? "
                "WHERE batch=? AND query=?",
                (expect["asset"], expect["title"], dump(expect["matched"]), batch["batch"], query))
        else:
            baseline = first_hit(titles, counts, query, batch["locale"], mapping)
            db.execute("INSERT INTO alias_query VALUES(?,?,?,?,?,?)",
                       (batch["batch"], query, expect["asset"], expect["title"],
                        dump(expect["matched"]), baseline["asset"] if baseline else None))
        confirmed += 1
    return {"batch": batch["batch"], "confirmed": confirmed}


def launch(db, data):
    batch = batch_row(db, data["batch"])
    selected = batch["locale"]
    if "expected_version" in data:
        expected = data["expected_version"]
        if type(expected) is not int or expected != languages.current_version(db, selected):
            raise ValueError("Dictionary version changed")
    candidates = [dict(row) for row in db.execute(
        "SELECT term,canonical FROM alias_candidate WHERE batch=? AND dropped=0 ORDER BY term",
        (batch["batch"],))]
    state = dump([{"term": row["term"], "canonical": row["canonical"]} for row in candidates])
    previous = db.execute("SELECT * FROM alias_release WHERE batch=?", (batch["batch"],)).fetchone()
    if previous and previous["candidate_state"] == state:
        return {"batch": batch["batch"], "locale": selected, "version": previous["version"],
                "chosen": json.loads(previous["chosen"]), "fulfilled": previous["fulfilled"],
                "confirmed": sum(1 for item in query_rows(db, batch["batch"]) if item["expect"]),
                "published": False}
    live = live_mapping(db, selected)
    base = dict(live)
    for row in db.execute("SELECT term,canonical,prior FROM alias_candidate WHERE batch=? AND dropped=1",
                          (batch["batch"],)):
        if base.get(row["term"]) == row["canonical"]:
            if row["prior"] is None:
                del base[row["term"]]
            else:
                base[row["term"]] = row["prior"]
    queries = query_rows(db, batch["batch"])
    chosen, fulfilled = choose(catalog_titles(db), selected, base, candidates, queries)
    by_term = {row["term"]: row["canonical"] for row in candidates}
    merged = {**base, **{term: by_term[term] for term in chosen}}
    version = languages.current_version(db, selected)
    published = False
    if merged != live:
        db.execute("DELETE FROM locale_alias WHERE locale=?", (selected,))
        db.executemany("INSERT INTO locale_alias VALUES(?,?,?,?)",
                       ((selected, term, merged[term], version + 1) for term in sorted(merged)))
        db.execute(
            "INSERT INTO locale_version VALUES(?,?) "
            "ON CONFLICT(locale) DO UPDATE SET version=excluded.version",
            (selected, version + 1))
        version += 1
        published = True
    chosen_pairs = [{"term": term, "canonical": by_term[term]} for term in chosen]
    db.execute(
        """INSERT INTO alias_release VALUES(?,?,?,?,?)
           ON CONFLICT(batch) DO UPDATE SET version=excluded.version, chosen=excluded.chosen,
               fulfilled=excluded.fulfilled, candidate_state=excluded.candidate_state""",
        (batch["batch"], version, dump(chosen_pairs), fulfilled, state))
    return {"batch": batch["batch"], "locale": selected, "version": version,
            "chosen": chosen_pairs, "fulfilled": fulfilled,
            "confirmed": sum(1 for item in queries if item["expect"] is not None),
            "published": published}


def drop_candidates(db, data):
    batch = batch_row(db, data["batch"])
    terms = data["terms"]
    if not isinstance(terms, list) or not 1 <= len(terms) <= 100:
        raise ValueError("Provide 1–100 candidate terms")
    tokens = []
    for term in terms:
        parts = languages.title_terms(term)
        if len(parts) != 1:
            raise ValueError("Each candidate term must be one token")
        tokens.append(parts[0])
    if len(set(tokens)) != len(tokens):
        raise ValueError("Duplicate candidate term")
    unknown = [token for token in tokens if not db.execute(
        "SELECT 1 FROM alias_candidate WHERE batch=? AND term=? AND dropped=0",
        (batch["batch"], token)).fetchone()]
    if unknown:
        raise ValueError(f"Unknown alias candidates: {', '.join(unknown)}")
    db.executemany("UPDATE alias_candidate SET dropped=1 WHERE batch=? AND term=?",
                   ((batch["batch"], token) for token in tokens))
    return {"batch": batch["batch"], "dropped": sorted(tokens)}


def review_state(db, data):
    batch = batch_row(db, data["batch"])
    selected = batch["locale"]
    mapping = live_mapping(db, selected)
    titles = catalog_titles(db)
    counts = languages.frequencies(row["title"] for row in titles)
    queries = []
    pending = []
    for item in query_rows(db, batch["batch"]):
        first = first_hit(titles, counts, item["query"], selected, mapping)
        expect = item["expect"]
        fulfilled = expect is not None and matches(expect, first)
        if expect is None or not fulfilled:
            pending.append(item["query"])
        queries.append({
            "query": item["query"], "confirmed": expect is not None,
            "expect": ({"asset": expect["asset"], "title": expect["title"],
                        "terms": expect["matched"]} if expect else None),
            "baseline_first": item["baseline"], "online_first": first, "fulfilled": fulfilled,
        })
    release = db.execute("SELECT * FROM alias_release WHERE batch=?", (batch["batch"],)).fetchone()
    return {
        "batch": batch["batch"], "locale": selected,
        "dictionary_version": languages.current_version(db, selected),
        "release": ({"version": release["version"], "chosen": json.loads(release["chosen"]),
                     "fulfilled": release["fulfilled"]} if release else None),
        "queries": queries, "pending_review": pending,
    }
