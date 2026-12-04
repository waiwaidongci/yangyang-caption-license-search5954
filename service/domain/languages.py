"""Language fallback chains and localized lexical ranking."""
from collections import Counter
from dataclasses import dataclass
from math import log
import re

from .catalog import locale, normalized, text

DDL = (
    """CREATE TABLE IF NOT EXISTS locale_alias (
        locale TEXT NOT NULL, token TEXT NOT NULL, canonical TEXT NOT NULL,
        version INTEGER NOT NULL, UNIQUE(locale,token)
    )""",
    """CREATE TABLE IF NOT EXISTS locale_version(
        locale TEXT PRIMARY KEY, version INTEGER NOT NULL
    )""",
)


def locale_chain(requested, fallback):
    requested = locale(requested)
    languages = [requested]
    if "-" in requested:
        languages.append(requested.split("-")[0])
    if fallback:
        fallback = locale(fallback)
        languages.extend([fallback, fallback.split("-")[0]])
    return tuple(dict.fromkeys(languages))


def title_terms(raw):
    canonical = normalized(text(raw, 160))
    tokens = []
    for part in canonical.split():
        if re.search(r"[\u3400-\u9fff]", part) and len(part) > 1:
            tokens.extend(part[i:i+2] for i in range(len(part) - 1))
        else:
            tokens.append(part)
    return tokens


def current_version(db, selected):
    row = db.execute("SELECT version FROM locale_version WHERE locale=?", (locale(selected),)).fetchone()
    return row["version"] if row else 0


def checked_pairs(pairs):
    if not isinstance(pairs, list) or not 1 <= len(pairs) <= 100:
        raise ValueError("Specify 1–100 alias pairs")
    staged = {}
    for pair in pairs:
        before = title_terms(pair["term"])
        after = title_terms(pair["canonical"])
        if len(before) != 1 or len(after) != 1 or before[0] == after[0]:
            raise ValueError("Each alias needs two distinct single tokens")
        if before[0] in staged:
            raise ValueError("Duplicate source token")
        staged[before[0]] = after[0]
    if set(staged) & set(staged.values()):
        raise ValueError("Aliases must point directly to canonical tokens")
    return staged


def update_aliases(db, selected, expected, pairs):
    selected = locale(selected)
    version = current_version(db, selected)
    if type(expected) is not int or version != expected:
        raise ValueError("Dictionary version changed")
    staged = checked_pairs(pairs)
    db.execute("DELETE FROM locale_alias WHERE locale=?", (selected,))
    db.executemany("INSERT INTO locale_alias VALUES(?,?,?,?)",
                   ((selected, before, after, version + 1) for before, after in staged.items()))
    db.execute(
        "INSERT INTO locale_version VALUES(?,?) ON CONFLICT(locale) DO UPDATE SET version=excluded.version",
        (selected, version + 1),
    )
    return version + 1


@dataclass(frozen=True)
class QueryTerms:
    original: tuple[str, ...]
    expanded: dict[str, tuple[str, ...]]
    versions: dict[str, int]


def query_terms(db, query, selected):
    base = tuple(title_terms(query))
    expanded = {}
    versions = {}
    for lang in selected:
        alias = dict(db.execute("SELECT token,canonical FROM locale_alias WHERE locale=?", (lang,)))
        expanded[lang] = tuple(alias.get(term, term) for term in base)
        versions[lang] = current_version(db, lang)
    return QueryTerms(base, expanded, versions)


@dataclass(frozen=True)
class TitleHit:
    locale: str
    title: str
    match_terms: tuple[str, ...]
    score: float


def rank_title(title, selected, language, terms, frequencies, corpus_size):
    tokens = Counter(title_terms(title))
    target = terms.expanded.get(language, terms.original)
    matches = tuple(sorted(set(tokens) & set(target)))
    if not matches:
        return None
    score = sum(log(1 + (corpus_size + 0.5) / (frequencies.get(term, 0) + 0.5))
                * min(2, tokens[term]) for term in matches)
    score /= max(1, len(tokens)) ** 0.25
    if language in selected:
        score *= max(0.65, 1 - selected.index(language) * 0.12)
    else:
        score *= 0.55
    if tuple(title_terms(title)) == target:
        score *= 1.25
    return TitleHit(language, title, matches, round(score, 6))


def frequencies(records):
    count = Counter()
    for row in records:
        count.update(set(title_terms(row)))
    return count


def alias_snapshot(db, selected):
    selected = locale(selected)
    mapping = {row["token"]: row["canonical"] for row in db.execute(
        "SELECT token,canonical FROM locale_alias WHERE locale=? ORDER BY token", (selected,)
    )}
    return {"locale": selected, "version": current_version(db, selected), "aliases": mapping}


def explain_tokens(db, term, requested, fallback):
    chain = locale_chain(requested, fallback)
    query = query_terms(db, term, chain)
    return {"requested": chain[0], "chain": list(chain), "original": list(query.original),
            "expanded": {key: list(value) for key, value in query.expanded.items()},
            "dictionary_versions": query.versions}


def display_terms(db, selected, query):
    selected = locale(selected)
    terms = query_terms(db, query, [selected])
    replacements = []
    for source, target in zip(terms.original, terms.expanded[selected]):
        if source != target:
            replacements.append({"source": source, "canonical": target})
    return {"locale": selected, "replacements": replacements,
            "dictionary_version": terms.versions[selected]}
