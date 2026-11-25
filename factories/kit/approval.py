"""Detached approval certificates for a researcher-controlled Ed25519 key."""
from pathlib import Path
import re

from kit import research
from kit.store import digest, encode, read


def review_request(draft_id, draft):
    fingerprint = draft["brief_sha256"]
    if not re.fullmatch(r"[0-9a-f]{32}", draft_id) or digest(draft["brief"]) != fingerprint:
        raise ValueError("The stored brief or its hash is invalid.")
    return {"draft_id": draft_id, "brief_sha256": fingerprint, "brief": draft["brief"],
            "readiness": draft["readiness"]}


def message(request, reviewer):
    return encode({"purpose": "jarvis-research-brief-approval/v1", "draft_id": request["draft_id"],
                   "brief_sha256": request["brief_sha256"], "reviewer": reviewer,
                   "decision": "approve"}).encode("utf-8")


def sign(request, reviewer, key_path, password=None):
    from cryptography.hazmat.primitives.serialization import load_pem_private_key
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    checked = review_request(request["draft_id"], request)
    research.approve(checked, checked["brief_sha256"], reviewer)
    key = load_pem_private_key(key_path.read_bytes(), password=password)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("The reviewer private key must be Ed25519.")
    return {"reviewer": reviewer, "signature": key.sign(message(checked, reviewer)).hex()}


def verify(request, signed, reviewers_file):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.serialization import load_pem_public_key
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    if not reviewers_file or not Path(reviewers_file).is_absolute():
        raise ValueError("Set JARVIS_REVIEWERS_FILE to an absolute path with trusted reviewer public keys.")
    if not isinstance(signed, dict) or set(signed) != {"reviewer", "signature"}:
        raise ValueError("A detached reviewer signature is required. Request a new approval.")
    reviewer = signed["reviewer"]
    signature = signed["signature"]
    keys = read(reviewers_file)
    if not isinstance(reviewer, str) or not isinstance(keys, dict) or reviewer not in keys:
        raise ValueError("The signer is not a configured Jarvis reviewer.")
    if not isinstance(signature, str) or not re.fullmatch(r"[0-9a-f]{128}", signature):
        raise ValueError("Invalid reviewer signature.")
    if not isinstance(keys[reviewer], str):
        raise ValueError("The configured public key must be PEM text.")
    key = load_pem_public_key(keys[reviewer].encode("utf-8"))
    if not isinstance(key, Ed25519PublicKey):
        raise ValueError("The configured reviewer public key must be Ed25519.")
    try:
        key.verify(bytes.fromhex(signature), message(request, reviewer))
    except InvalidSignature as exc:
        raise ValueError("The reviewer signature does not match the exact stored draft.") from exc
    approval = research.approve(request, request["brief_sha256"], reviewer)
    return {**approval, "draft_id": request["draft_id"], "certificate": signed}
