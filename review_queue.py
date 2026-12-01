"""Queue exact Jarvis briefs and record review decisions."""
from contextlib import closing
import json
import re
import sqlite3


REVIEW_ID = re.compile(r"[a-f0-9]{32}")
MAX_BODY = 1024 * 1024


class ReviewConflict(ValueError):
    pass


class ReviewQueue:
    def __init__(self, directory):
        self.directory = directory

    @property
    def path(self):
        return self.directory / "reviews.sqlite3"

    def connect(self, *, read_only=False):
        if read_only:
            if not self.path.is_file():
                raise LookupError("No review queue is available.")
            db = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=10)
            db.row_factory = sqlite3.Row
            return db
        self.directory.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS reviews (
            draft_id TEXT PRIMARY KEY, request TEXT NOT NULL, prior_id TEXT UNIQUE,
            status TEXT NOT NULL DEFAULT 'pending', feedback TEXT, approval_id TEXT
        )""")
        return db

    @staticmethod
    def get(db, draft_id):
        row = db.execute("SELECT * FROM reviews WHERE draft_id = ?", (draft_id,)).fetchone()
        if row is None:
            raise LookupError("Unknown review ID.")
        return row

    @staticmethod
    def summary(db, row):
        fields = {key: row[key] for key in ("draft_id", "prior_id", "status", "feedback", "approval_id")}
        successor = db.execute("SELECT draft_id FROM reviews WHERE prior_id=?", (row["draft_id"],)).fetchone()
        if successor:
            fields.update(status="superseded", successor_id=successor["draft_id"])
        return fields

    def submit(self, request, prior_id=None, *, report_created=False):
        if request["readiness"] != "review":
            raise ValueError("Resolve the open questions before submitting this draft.")
        encoded = json.dumps(request, ensure_ascii=False, allow_nan=False, sort_keys=True)
        if len(encoded.encode()) > MAX_BODY // 4:
            raise ValueError("The review draft exceeds the maximum size.")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT * FROM reviews WHERE draft_id = ?", (request["draft_id"],)).fetchone()
            if existing:
                if existing["request"] != encoded or (prior_id is not None and existing["prior_id"] != prior_id):
                    raise ReviewConflict("This draft already has a different review request.")
                return self.summary(db, existing)
            brief = request["brief"]
            profile_id = brief.get("profile_id")
            if profile_id and prior_id is None:
                latest = db.execute(
                    "SELECT * FROM reviews WHERE json_extract(request, '$.brief.profile_id')=? "
                    "ORDER BY json_extract(request, '$.brief.revision') DESC LIMIT 1", (profile_id,)
                ).fetchone()
                if latest:
                    revision = json.loads(latest["request"])["brief"]["revision"]
                    if revision > brief["revision"]:
                        raise ReviewConflict("A newer revision of this idea is already queued for review.")
                    if revision == brief["revision"] and latest["request"] != encoded:
                        # A retry with a new draft ID must reopen the already queued exact version.
                        raise ReviewConflict("This profile revision already has a review. Reopen its original draft.")
                    if latest["status"] in ("pending", "changes_requested"):
                        prior_id = latest["draft_id"]
            if prior_id:
                previous = self.get(db, prior_id)
                if previous["status"] not in ("pending", "changes_requested"):
                    raise ReviewConflict("The previous review already has a final decision.")
                earlier = json.loads(previous["request"])["brief"]
                if (profile_id or earlier.get("profile_id")) and (
                    profile_id != earlier.get("profile_id") or brief["revision"] <= earlier["revision"]
                ):
                    raise ReviewConflict("Use a newer revision of the same research profile.")
                if previous["status"] == "pending" and not profile_id:
                    raise ReviewConflict("The previous review must have requested changes.")
                if db.execute("SELECT 1 FROM reviews WHERE prior_id = ?", (prior_id,)).fetchone():
                    raise ReviewConflict("The previous review already has a linked revision.")
            db.execute("INSERT INTO reviews(draft_id, request, prior_id) VALUES (?, ?, ?)",
                       (request["draft_id"], encoded, prior_id))
            summary = self.summary(db, self.get(db, request["draft_id"]))
            if report_created:
                summary["newly_pending"] = True
            return summary

    def page_data(self, draft_id):
        with closing(self.connect(read_only=True)) as db:
            row = self.get(db, draft_id)
            prior = self.get(db, row["prior_id"]) if row["prior_id"] else None
            return {
                **self.summary(db, row),
                "request": json.loads(row["request"]),
                "prior_request": json.loads(prior["request"]) if prior else None,
                "prior_feedback": prior["feedback"] if prior else None,
            }

    def recorded_approval(self, request, verify):
        path = self.directory / "journal.sqlite3"
        if not path.is_file():
            return None
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)) as db:
            rows = db.execute(
                "SELECT id, output FROM runs WHERE parent = ? AND action = 'approve' AND status = 'ok' "
                "ORDER BY created, id",
                (request["draft_id"],),
            )
            for run_id, output in rows:
                stored = json.loads(output)
                try:
                    verified = verify(request, stored)
                except ValueError:
                    continue
                return run_id, verified
        return None

    def decide(self, draft_id, decision, load_request, verify, import_approval):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = self.get(db, draft_id)
            if self.summary(db, row)["status"] == "superseded":
                raise ReviewConflict("This draft was superseded. Open the linked revision for review.")
            current = load_request(draft_id)
            if current != json.loads(row["request"]) or decision.get("brief_sha256") != current["brief_sha256"]:
                raise ReviewConflict("The decision is for a different draft. Reopen the review page.")
            recorded = self.recorded_approval(current, verify)
            if set(decision) == {"brief_sha256", "feedback"}:
                feedback = decision["feedback"]
                if not isinstance(feedback, str) or not 1 <= len(feedback.strip()) <= 4000:
                    raise ValueError("Provide change feedback of 1 to 4000 characters.")
                feedback = feedback.strip()
                if row["status"] == "changes_requested" and row["feedback"] == feedback:
                    return self.summary(db, row)
                if row["status"] != "pending" or recorded:
                    raise ReviewConflict("This review already has a decision.")
                db.execute("UPDATE reviews SET status='changes_requested', feedback=? WHERE draft_id=?",
                           (feedback, draft_id))
            elif set(decision) == {"brief_sha256", "reviewer"}:
                raise ReviewConflict(
                    "An agent tool, a CLI flag, or the loopback review page cannot bind approval. "
                    "Confirm the staged brief_sha256 from the controlling terminal."
                )
            else:
                raise ValueError("Choose Approve or Request changes.")
            return self.summary(db, self.get(db, draft_id))

    def mark_approved(self, draft_id, approval_id):
        """Attach an approval that a terminal confirmation already recorded. This does not create one."""
        if not REVIEW_ID.fullmatch(approval_id or ""):
            raise ValueError("The recorded approval is unavailable or no longer matches this draft.")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = self.get(db, draft_id)
            if self.summary(db, row)["status"] == "superseded":
                raise ReviewConflict("This draft was superseded. Open the linked revision for review.")
            if row["status"] == "changes_requested":
                raise ReviewConflict("This review requested changes. Submit a fresh draft for approval.")
            if row["status"] == "approved":
                if row["approval_id"] == approval_id:
                    return self.summary(db, row)
                raise ReviewConflict("A different reviewer already approved this draft.")
            if row["status"] != "pending":
                raise ReviewConflict("This review already has a decision.")
            db.execute("UPDATE reviews SET status='approved', approval_id=? WHERE draft_id=?",
                       (approval_id, draft_id))
            return self.summary(db, self.get(db, draft_id))
