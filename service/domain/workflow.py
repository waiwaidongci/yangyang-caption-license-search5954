"""Caption archivist operations and delivery checkpoints."""
from . import catalog, languages, release, retrieval, rights


def configure(db):
    for definition in catalog.DDL + rights.DDL + languages.DDL + release.DDL:
        db.execute(definition)
    db.execute(
        """CREATE TABLE IF NOT EXISTS clearance(
            receipt TEXT PRIMARY KEY, asset TEXT NOT NULL, revision INTEGER NOT NULL,
            grant_id TEXT NOT NULL, grant_version INTEGER NOT NULL, title TEXT NOT NULL,
            region TEXT NOT NULL, purpose TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL,
            FOREIGN KEY(asset,revision) REFERENCES caption_revision(asset,revision),
            FOREIGN KEY(grant_id,grant_version) REFERENCES permission(grant_id,version)
        )"""
    )


def stage(db, data):
    revision = catalog.insert(db, data)
    return {"asset": revision.asset, "revision": revision.revision,
            "state": revision.state, "checksum": revision.checksum}


def publish(db, data):
    revision = catalog.publish(db, data["asset"], data["revision"], data.get("expected_active"))
    return {"asset": revision.asset, "revision": revision.revision, "state": revision.state}


def labels(db, data):
    return catalog.add_titles(db, data["asset"], data["titles"])


def asset_details(db, data):
    asset = catalog.inspect(db, data["asset"])
    asset["permissions"] = rights.activity(db, data["asset"])
    return asset


def record_permission(db, data):
    grant = rights.save(db, data)
    return {"asset": grant.asset, "approval": grant.details(), "permission_version": grant.version}


def revoke_permission(db, data):
    grant = rights.revoke(db, data["grant_id"], data["expected_version"], data["reference"])
    return {"asset": grant.asset, "permission_version": grant.version, "revoked": True}


def replace_aliases(db, data):
    version = languages.update_aliases(db, data["locale"], data["expected_version"], data["aliases"])
    return {"locale": catalog.locale(data["locale"]), "version": version}


def alias_state(db, data):
    return languages.alias_snapshot(db, data["locale"])


def explain_query(db, data):
    result = languages.explain_tokens(db, data["query"], data.get("locale", "en"),
                                      data.get("fallback_locale"))
    result["rewrite_evidence"] = [
        languages.display_terms(db, tag, data["query"]) for tag in result["chain"]
    ]
    return result


def reserve_delivery(db, data):
    identifier = catalog.text(data["receipt"])
    request = retrieval.Request.parse(data)
    outcome = retrieval.explain_asset(db, data)
    if not outcome["available"]:
        return {"receipt": identifier, "issued": False, "reason": outcome["reason"]}
    permission = outcome["permission"]
    quote = (
        identifier, outcome["asset"], outcome["revision"], permission["grant_id"],
        permission["version"], outcome["rank_evidence"]["title"], request.region, request.purpose,
        str(request.start), str(request.end),
    )
    existing = db.execute("SELECT * FROM clearance WHERE receipt=?", (identifier,)).fetchone()
    if existing and tuple(existing) != quote:
        raise ValueError("Clearance reference was issued for another search decision")
    if not existing:
        db.execute("INSERT INTO clearance VALUES(?,?,?,?,?,?,?,?,?,?)", quote)
    return {"receipt": identifier, "issued": True, "asset": outcome["asset"],
            "revision": outcome["revision"], "permission_version": permission["version"]}


def verify_delivery(db, data):
    identifier = catalog.text(data["receipt"])
    item = db.execute("SELECT * FROM clearance WHERE receipt=?", (identifier,)).fetchone()
    if item is None:
        return {"receipt": identifier, "valid": False, "reason": "unknown_receipt"}
    current = catalog.revision_record(db, item["asset"])
    if current is None or current.revision != item["revision"]:
        return {"receipt": identifier, "valid": False, "reason": "revision_changed"}
    requested_date = rights.day(data["on"])
    if not rights.day(item["start"]) <= requested_date < rights.day(item["end"]):
        return {"receipt": identifier, "valid": False, "reason": "outside_delivery_window"}
    valid_grants = rights.matching(db, current.asset, current.revision, item["region"], item["purpose"],
                                   rights.day(item["start"]), rights.day(item["end"]))
    grant = next((grant for grant in valid_grants
                  if (grant.grant_id, grant.version) == (item["grant_id"], item["grant_version"])), None)
    if grant is None:
        return {"receipt": identifier, "valid": False, "reason": "license_changed"}
    return {"receipt": identifier, "valid": True, "script": current.script,
            "checksum": current.checksum, "revision": current.revision, "permission": grant.details()}


def revoke_report(db, data):
    identity = catalog.text(data["grant_id"])
    record = rights.current(db, identity)
    if record is None:
        raise ValueError("Permission reference not found")
    clearances = [dict(row) for row in db.execute(
        """SELECT receipt,asset,revision,grant_version,start,end FROM clearance
           WHERE grant_id=? AND grant_version < ? ORDER BY receipt""",
        (identity, record.version),
    )]
    return {"grant": identity, "version": record.version, "revoked": bool(record.revoked),
            "review_deliveries": clearances}


def expiry_report(db, data):
    when, until = rights.day(data["start"]), rights.day(data["end"])
    expirations = rights.upcoming_expirations(db, when, until, data["region"])
    result = []
    for grant in expirations:
        active = catalog.revision_record(db, grant.asset)
        if active is None or grant.revision != active.revision:
            continue
        receipts = db.execute(
            """SELECT receipt FROM clearance WHERE asset=? AND revision=? AND grant_id=?
               AND grant_version=? AND end>? ORDER BY receipt""",
            (grant.asset, grant.revision, grant.grant_id, grant.version, str(when)),
        )
        pending = [record["receipt"] for record in receipts]
        result.append({"asset": grant.asset, "permission": grant.details(),
                       "scheduled_deliveries": pending, "days_to_end": (rights.day(grant.end) - when).days})
    return {"region": rights.region(data["region"]), "start": str(when), "end": str(until),
            "expirations": result}


ACTIONS = {
    "stage-caption": stage, "add-titles": labels, "publish-caption": publish, "asset-details": asset_details,
    "record-permission": record_permission, "revoke-permission": revoke_permission,
    "replace-aliases": replace_aliases, "alias-state": alias_state, "explain-query": explain_query,
    "search-captions": retrieval.search, "explain-asset": retrieval.explain_asset,
    "eligible-languages": retrieval.matching_languages, "reserve-delivery": reserve_delivery,
    "verify-delivery": verify_delivery, "revocation-report": revoke_report,
    "expiry-report": expiry_report, "authorized-count": retrieval.authorized_count,
    "stage-alias-review": release.stage_review, "confirm-alias-queries": release.confirm_queries,
    "launch-aliases": release.launch, "drop-alias-candidates": release.drop_candidates,
    "alias-review-state": release.review_state,
}

# A retried go-live must not publish the dictionary twice.
REPLAY_ACTIONS = ("launch-aliases",)
