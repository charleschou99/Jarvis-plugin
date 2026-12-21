"""One refusal type shared by the claim-receipt gates, so callers can test a stable reason.

This module is complete as written; the gate modules (dataset_proposals, exploration,
receipts, recompute) raise it. A refusal is a ``ValueError`` so the existing server and
CLI error handling keeps working unchanged.

A *finding* is a plain dict produced by a check that looks at many things at once
(a document build, a claim check, a proposal's integrity checks):

    {"reason": str,          # stable category, one of the module's documented reasons
     "subject": str | None,  # the claim id, dataset id, read id, packet id or proposal id
     "line": int | None,     # 1-based source line for document findings, else None
     "detail": str}          # human-readable explanation; never asserted on by tests
"""


class Refused(ValueError):
    """A gate refused an action.

    ``reason`` is a stable category (tests assert on it, never on the message).
    ``subject`` names what was refused: a claim id, dataset id, read id, packet id or
    proposal id. ``findings`` carries the individual findings when the refusal summarises
    several (for example a refused document build).
    """

    def __init__(self, reason, message=None, *, subject=None, findings=()):
        self.reason = reason
        self.subject = subject
        self.findings = list(findings)
        super().__init__(message or reason)


def finding(reason, subject=None, detail="", line=None):
    """Build a finding dict in the shared shape."""
    return {"reason": reason, "subject": subject, "line": line, "detail": detail}
