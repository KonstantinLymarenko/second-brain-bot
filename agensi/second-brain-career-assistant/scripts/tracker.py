"""Portable application tracker. Read a JSON request on stdin; write JSON on stdout.
Request: {"records": [], "action": "upsert"|"summary", "record": {...},
          "confirm_applied": true} (confirmation only when marking Applied).
No filesystem, network or third-party dependencies.
"""
import json
import sys
from datetime import date
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

STATUSES = ("Saved", "Prepared", "Applied", "Interview", "Offer", "Rejected", "Withdrawn")
TRACKING_PARAMS = frozenset(("gclid", "fbclid", "msclkid", "dclid", "gbraid", "wbraid", "mc_cid", "mc_eid", "igshid"))

def canonical_url(value):
    if not value:
        return ""
    p = urlsplit(value.strip())
    if p.scheme not in ("http", "https") or not p.hostname:
        raise ValueError("Vacancy URL must be HTTP(S)")
    # Preserve vacancy identifiers and unfamiliar parameters; only discard known tracking tags.
    query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
             if not k.casefold().startswith("utm_") and k.casefold() not in TRACKING_PARAMS]
    query.sort(key=lambda pair: pair[0])
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path.rstrip("/"), urlencode(query), ""))

def key(record):
    url = canonical_url(record.get("url", ""))
    return (url, tuple(str(record.get(x, "")).strip().casefold() for x in ("company", "title", "location")))

def run(request):
    records = [dict(r) for r in request.get("records", [])]
    action = request.get("action", "summary")
    if action == "upsert":
        entry = dict(request["record"])
        if not entry.get("company") or not entry.get("title"):
            raise ValueError("Company and title are required")
        if entry.get("status") not in STATUSES:
            raise ValueError("Invalid status")
        url, identity = key(entry)
        matches = []
        for i, old in enumerate(records):
            old_url, old_identity = key(old)
            if (entry.get("id") and entry["id"] == old.get("id")) or (url and url == old_url) or (identity == old_identity and not (url and old_url)):
                matches.append(i)
        if len(matches) > 1:
            raise ValueError("Ambiguous matches; resolve duplicate records first")
        old_status = records[matches[0]].get("status") if matches else None
        if entry["status"] == "Applied" and old_status != "Applied" and request.get("confirm_applied") is not True:
            raise ValueError("Explicit user confirmation of submission is required before marking Applied")
        today = date.today().isoformat()
        if matches:
            old = records[matches[0]]
            entry = {**old, **entry, "id": old.get("id") or entry.get("id"), "date_added": old.get("date_added", today), "date_updated": today}
            records[matches[0]] = entry
        else:
            if not entry.get("id"):
                import uuid
                entry["id"] = str(uuid.uuid4())
            entry.setdefault("date_added", today)
            entry["date_updated"] = today
            records.append(entry)
    elif action != "summary":
        raise ValueError("Unknown action")
    counts = {s: sum(r.get("status") == s for r in records) for s in STATUSES}
    return {"records": records, "counts": counts}

if __name__ == "__main__":
    try:
        print(json.dumps(run(json.load(sys.stdin)), ensure_ascii=False))
    except (ValueError, KeyError, TypeError) as exc:
        print(json.dumps({"error": str(exc)}))
        sys.exit(1)
