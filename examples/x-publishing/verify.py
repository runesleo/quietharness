#!/usr/bin/env python3
"""Compare normalized scheduling evidence. No network, account, or file writes."""
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

SCOPE = "offline_record_comparison"
HANDLE = re.compile(r"@?([A-Za-z0-9_]{1,15})\Z")
QUOTE = re.compile(r"https://(?:x|twitter)\.com/([A-Za-z0-9_]{1,15})/status/([0-9]{1,25})(?:\?[^\s#]*)?\Z", re.I)
ID = re.compile(r"[0-9]{1,25}\Z")


def handle(value):
    m = HANDLE.fullmatch(value) if isinstance(value, str) else None
    if not m:
        raise ValueError("invalid account")
    return m.group(1).lower()


def quote(value):
    if value is None:
        return None
    m = QUOTE.fullmatch(value) if isinstance(value, str) else None
    if not m:
        raise ValueError("invalid exact quote URL")
    return "https://x.com/" + m.group(1).lower() + "/status/" + m.group(2)


def timestamp(value):
    if not isinstance(value, str) or "T" not in value:
        raise ValueError("timestamp must include time and UTC offset")
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("timestamp must include UTC offset")
    return dt.astimezone(timezone.utc)


def payload(row):
    if not isinstance(row, dict):
        raise ValueError("payload must be an object")
    text = row["text"]
    if not isinstance(text, str) or not text.strip():
        raise ValueError("empty body")
    media = row["media_count"]
    if type(media) is not int or media < 0:
        raise ValueError("invalid uploaded media count")
    return (handle(row["account"]), text, quote(row["quote_url"]),
            timestamp(row["scheduled_at"]), media)


def result(verdict, reason, **fields):
    return {"verdict": verdict, "scope": SCOPE, "reason": reason, **fields}


def compare(intent, snapshot):
    try:
        expected = payload(intent)
        if expected[4] != 0:
            raise ValueError("this version supports no uploaded media")
        start = timestamp(intent["attempt_started_at"])
        if expected[3] <= start:
            raise ValueError("scheduled time must follow the attempt start")
        if not isinstance(snapshot, dict) or snapshot.get("complete") is not True:
            return result("BLOCK", "complete official readback required")
        if timestamp(snapshot["observed_at"]) < start:
            return result("BLOCK", "readback predates attempt")
        rows = snapshot["records"]
        if not isinstance(rows, list):
            raise ValueError("records must be a list")
        matches = []
        seen = set()
        for row in rows:
            actual = payload(row)
            sid = row["schedule_id"]
            if not isinstance(sid, str) or not ID.fullmatch(sid) or sid in seen:
                raise ValueError("invalid or duplicate schedule ID")
            seen.add(sid)
            if row["state"] != "scheduled" or actual[0] != expected[0]:
                raise ValueError("readback contains wrong account or non-scheduled state")
            # Multiple same-body variants cannot establish a unique result.
            if actual[1] == expected[1]:
                matches.append((sid, actual))
        if not matches:
            return result("UNKNOWN", "exact full body not observed")
        if len(matches) != 1:
            return result("BLOCK", "ambiguous same-body scheduled records")
        sid, actual = matches[0]
        if actual != expected:
            return result("BLOCK", "body found but quote, time or media differs")
        encoded = json.dumps([expected[0], expected[1], expected[2],
                              expected[3].isoformat(), expected[4]],
                             ensure_ascii=False, separators=(",", ":")).encode()
        return result("MATCH", "provided records agree", state="SCHEDULED_MATCH",
                      schedule_id=sid, scheduled_at_utc=expected[3].isoformat(),
                      payload_sha256=hashlib.sha256(encoded).hexdigest())
    except (KeyError, TypeError, ValueError, OverflowError):
        return result("BLOCK", "invalid input schema or field value")


def main(argv):
    if len(argv) != 2:
        print(json.dumps(result("BLOCK", "usage: verify.py intent.json snapshot.json")))
        return 2
    try:
        intent, snapshot = [json.loads(Path(p).read_text(encoding="utf-8")) for p in argv]
        out = compare(intent, snapshot)
    except (OSError, ValueError):
        out = result("BLOCK", "cannot read valid JSON inputs")
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out["verdict"] == "MATCH" else 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
