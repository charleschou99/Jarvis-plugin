"""Approval records tied to the exact reviewed draft and brief hash."""
import re

from kit import research
from kit.store import digest


def review_request(draft_id, draft):
    fingerprint = draft["brief_sha256"]
    if not re.fullmatch(r"[0-9a-f]{32}", draft_id) or digest(draft["brief"]) != fingerprint:
        raise ValueError("The stored brief or its hash is invalid.")
    return {"draft_id": draft_id, "brief_sha256": fingerprint, "brief": draft["brief"],
            "readiness": draft["readiness"]}


def record(request, expected, reviewer, profile=None):
    checked = review_request(request["draft_id"], request)
    if not isinstance(reviewer, str) or not 1 <= len(reviewer.strip()) <= 100:
        raise ValueError("Enter a reviewer name of 1 to 100 characters.")
    return {**research.approve(checked, expected, reviewer, profile), "draft_id": checked["draft_id"]}


def validate(request, stored):
    if not isinstance(stored, dict):
        raise ValueError("An approval record is required.")
    expected = record(request, stored.get("brief_sha256"), stored.get("reviewer"))
    # Retain historical certificates as journal evidence, without requiring keys.
    fields = {key: value for key, value in stored.items() if key != "certificate"}
    if fields != expected:
        raise ValueError("The stored approval differs from the exact reviewed draft.")
    return expected
