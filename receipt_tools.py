"""Claim-receipt tools for the Jarvis MCP server, loaded only when JARVIS_RECEIPTS is on.

Every step of claim receipts can be done from a chat window: the researcher never types a
command. The assistant does the mechanical steps through these tools and Jarvis answers in
plain words (``plain_words`` in each result, written by ``kit/plain_words.py``).

What stays with the researcher, exactly as with a research brief (``jarvis_approve_brief``):
  * approving a data file: ``jarvis_approve_dataset`` is called only after the researcher
    explicitly agrees in chat, with the displayed proposal ID and hash and the researcher's
    own answer to each warning;
  * approving a saved source: ``jarvis_approve_source`` likewise, after the researcher has
    compared the saved copy with the real source and said yes;
  * making choices final: ``jarvis_freeze_exploration`` is called only after the researcher
    says so. It unlocks the part of the data kept aside.
A chat approval is a workflow checkpoint, not an authenticated signature. Every call here
reaches Jarvis through the chat channel, so whatever it records is recorded as the
assistant's (``by`` "assistant", ``channel`` "chat"), whatever name the call carries. A
name such as ``reviewer`` is kept as a label and never shown as if Jarvis knew it.

A person's own word goes through the review page (``kit/signoff.py``): the assistant asks
for it with ``jarvis_request_signoff`` and reads the outcome with ``jarvis_signoff_status``.
Neither returns the page itself or its form secret; only a decision made on the page is
recorded as a person's, and only that can sign a calculated number.

What Jarvis will run: a calculation written in chat runs only if it passes the screen in
``kit/calc_programs.py`` (arithmetic on rows read through Jarvis; no files, network or
other programs). That module says plainly what the screen does not prove.

A tool that takes a file path accepts it only inside the researcher's Jarvis folder: the
absolute folder named by JARVIS_RECEIPTS_DIR, or, when that is not set, a folder named
Jarvis in the user's Documents (in the home folder if there is no Documents folder),
which Jarvis creates the first time it is needed.

A computed claim's value stays hidden from these tools until the first second-check
attempt is recorded: Jarvis does not state the value before the second calculation is
sent. It cannot stop an assistant that runs programs on the same data from working the
value out, so the page never calls the second calculation blind or independent.
"""
import os
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, ConfigDict, Field

from kit import (calc_programs, dataset_proposals, exploration, plain_words, receipts, recompute, signoff,
                 source_approvals)
from kit.refusals import Refused


INSTRUCTIONS = (
    " Claim receipts are on: no number or factual sentence is shown as proven without a receipt. "
    "Read jarvis_receipts_guide before the first receipts step and follow it. "
    "The researcher may not be technical: never ask them to type a command, set a variable or read a hash. "
    "Use the plain_words in each result when you speak to them. "
    "You propose a data file; only the researcher approves it. Show the proposal's plain summary with every "
    "warning, wait for the researcher's explicit yes, and only then call jarvis_approve_dataset with the "
    "displayed proposal ID and hash and the researcher's own answer to each warning. Never infer approval "
    "from a request to load, check or analyse a file. "
    "Saved sources work the same way: propose a saved copy with jarvis_propose_source, show the researcher its "
    "plain summary and every warning, and call jarvis_approve_source only after their explicit yes. Never quote "
    "a file you wrote or exported yourself. "
    "Call jarvis_freeze_exploration only after the researcher says their choices are final. "
    "A number is recalculated only after Jarvis reran it and a second calculation, sent separately before Jarvis "
    "stated the value, agrees; "
    "it is signed only when the researcher signs it on the review page (jarvis_request_signoff). "
    "Whatever you record in chat is recorded as yours, not as the researcher's."
)
GUIDE = """\
Claim receipts: working with a researcher who is not technical

Speak in plain words. Never ask the researcher to type a command, set a variable, open a
terminal or read a hash. Every result carries plain_words: use them. Their files live in
their Jarvis folder: {folder}

What Jarvis can back up, and who said what
- A calculated number climbs these grades: recorded (calculated once), regenerated (Jarvis
  ran it again and got the same value), recalculated (a second calculation, sent separately
  before Jarvis stated the value, agreed), signed (the researcher signed it on the review
  page). The page says only that: the second calculation was sent separately and Jarvis
  had not stated the value before it was sent, never that it was written by someone else
  or without knowing the answer. When the two values agree only within the tolerance, the
  receipt prints both. A quotation is
  excerpt matched when its exact words are in an approved saved copy. A judgment is an
  opinion.
- Everything you do through these tools is recorded as done by the assistant in chat,
  whatever name you give. An approval you record in chat is your word that the researcher
  agreed; the page says so. Only the review page records the researcher's own decision.
- Jarvis never refuses honest work for looking unusual. What only looks unusual (a number
  or a word the description does not mention, a second program of the same form as the
  first, the same value with no rows) is listed as a note for the researcher.

1. Data. Ask the researcher to put the CSV file in their Jarvis folder. Propose it with
   jarvis_propose_dataset and read them the headline, every warning and every note from
   plain_words. Best: ask for their decision on the review page (step 10). Otherwise wait
   for an explicit yes in chat and call jarvis_approve_dataset with that proposal's ID and
   hash and, for each warning, what the researcher said. A request to look at, load or
   analyse a file is not an approval.
2. The dividing line. Ask where the working part of the data ends (a date, or a share of
   users) and record it with jarvis_split_dataset. Jarvis keeps the rest aside, locked,
   for one fair final test.
3. Reading. jarvis_read_partition with role "training" returns a reading ID and a preview
   of the rows. Each calculation names the readings it uses.
4. Numbers. For each number, write a small program (contract below) and record it with
   jarvis_record_computed_claim. Describe the calculation in plain words, including every
   number and every filter word the program uses. A unit is plain words or a sign (days,
   users, %, $), never digits. Give a tolerance only with decimals, at most half of the last
   digit shown. Jarvis keeps the result hidden until the second calculation is sent.
5. The second calculation. jarvis_issue_recompute_packet, then a second program written
   from the description, sent with jarvis_submit_recompute. The first program itself is
   refused; one of the same form is accepted and noted. If you can start a helper
   assistant, give it only the packet; never show it the first program. If not, write it
   yourself from the description and tell the researcher both came from the same
   assistant. Jarvis records only that it was sent separately, before the value was
   stated. The first second calculation sent is the one the receipt stands on; a later one
   can only put the number in dispute. If the two disagree, say so plainly; the dispute
   stays on record.
6. Quotations. A fact from a paper, a website or a notice needs a saved copy in the Jarvis
   folder. Save it as plain text. Propose it with jarvis_propose_source, giving exactly where
   it came from. Ask the researcher to compare the copy with the real source and decide, on
   the review page or by an explicit yes in chat (jarvis_approve_source). Then record the
   exact words with jarvis_record_sourced_claim, naming exactly the same place. A number can
   be quoted only from a plain-text copy: Jarvis does not read a saved web page the way a
   browser shows it, so from a web page it quotes words a reader sees and never a number.
   Never quote from memory or from a file you wrote yourself.
7. Opinions. Record them with jarvis_record_judgment. On the page the sentence starts with
   "Judgment:".
8. The page. One statement per line. {{label}} prints a calculated number: Jarvis prints the
   value as recorded with its unit, so do not type the unit again unless you want it right
   after the number. [[label]] cites a quotation or an opinion. Any other digits must be
   either inside the quotation cited on that line or written as {{"text"}}, which the page
   lists as typed by the assistant and not checked. Typed text is for short things such as
   Q3, 2024, ISO 9001 or a date, at most 24 characters; write a longer passage as ordinary
   text. A line that ends with a number cannot be followed by a line that starts with three
   digits: a reader may see them as one number. Jarvis checks numbers written as digits,
   not what the words say. Check with jarvis_check_document and read its plain_words back.
   Build with jarvis_build_document only when nothing is left. The page opens with a box
   saying how far its numbers were checked and by whom.
9. The part kept aside. Only when the researcher says their choices are final: ask on the
   review page (kind "freeze") or call jarvis_freeze_exploration after their explicit yes in
   chat. Then read role "holdout".
10. The review page. jarvis_request_signoff opens a page in the researcher's browser on this
   computer for one decision: kind "dataset" or "source" (the proposal ID), "freeze" (the
   dataset ID and the choices) or "claim" (a recalculated number's label). Give the
   researcher the link it returns, ask them to read the page and decide there, then read
   the outcome with jarvis_signoff_status. You cannot decide on the page for them, and a
   number can be signed nowhere else. If the page says it is out of date, ask again.

At the end tell the researcher how far the page's numbers were checked (the box at the
top says it), what the notes say, and that charts and tables are not checked.

Program contract for jarvis_record_computed_claim and jarvis_submit_recompute:
{contract}
"""
ClaimId = Annotated[str, Field(pattern=r"^[a-z][a-z_-]{0,63}$")]
ProposalId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
ReadId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
PacketId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
Hash = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
DatasetId = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$")]
Text = Annotated[str, Field(min_length=1, max_length=2000)]
Name = Annotated[str, Field(min_length=1, max_length=100)]
FilePath = Annotated[str, Field(min_length=1, max_length=1000)]
Document = Annotated[str, Field(min_length=1, max_length=200_000)]
Program = Annotated[str, Field(min_length=1, max_length=calc_programs.MAX_CHARS)]
# The recall grade uses the receipts vocabulary. A verified finding's stored recipe reran on
# its stored rows and matched; no second, separately written calculation checked it.
RECALL_GRADES = {"verified": "regenerated", "mismatch": "invalid", "missing": "invalid", "unreadable": "invalid"}
CHANNEL = "chat"
HIDDEN = "Hidden until a second calculation has been sent separately."


class DeclaredCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    check: Literal["unique_key"]
    columns: list[Annotated[str, Field(min_length=1, max_length=200)]] = Field(min_length=1, max_length=20)


def refused(error):
    """A tool error that leads with plain words and ends with the stable reason code."""
    if not isinstance(error, Refused):
        return ToolError(str(error))
    detail = str(error)
    lines = "; ".join(f"line {item['line']}: {item['detail']}" for item in error.findings
                      if item.get("line") and item.get("detail"))
    return ToolError(plain_words.refusal(error.reason, f"{detail} {lines}".strip()))


def data_folder(create=False):
    """The researcher's Jarvis folder, or None when it cannot be worked out.

    JARVIS_RECEIPTS_DIR wins when it names an absolute folder; a value that is set but is
    not one gives None (a wrong setting is never silently replaced). When it is unset, or
    still holds an unfilled ``${...}`` placeholder from a client's settings, the folder is
    Documents/Jarvis under the home folder (or Jarvis under the home folder when there is
    no Documents folder); ``create`` makes that default folder if it is missing.
    """
    configured = (os.environ.get("JARVIS_RECEIPTS_DIR") or "").strip()
    if configured and "${" not in configured:
        folder = Path(configured)
        return folder if folder.is_absolute() and folder.is_dir() else None
    try:
        home = Path.home()
    except (RuntimeError, OSError):
        return None
    if not home.is_absolute() or not home.is_dir():
        return None
    documents = home / "Documents"
    folder = (documents if documents.is_dir() else home) / "Jarvis"
    if create and not folder.exists():
        try:
            folder.mkdir()
        except OSError:
            return None
    return folder if folder.is_dir() else None


def fenced(path):
    """Resolve a path that must lie inside the Jarvis folder, following any link or '..'."""
    folder = data_folder(create=True)
    if folder is None:
        raise ToolError(plain_words.refusal("path_refused", "The Jarvis folder is not set or does not exist."))
    root = folder.resolve()
    candidate = Path(path)
    try:
        resolved = (candidate if candidate.is_absolute() else root / candidate).resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        raise ToolError(plain_words.refusal("path_refused", f"No such file in {root}.")) from None
    if not resolved.is_relative_to(root) or not resolved.is_file():
        raise ToolError(plain_words.refusal("path_refused", f"The file must be inside {root}."))
    return resolved


def add_recall_grades(result):
    """Add receipt_grade to each recalled finding without changing any existing field."""
    findings = result.get("findings") if isinstance(result, dict) else None
    if not isinstance(findings, list):
        return result
    graded = []
    for finding in findings:
        grade = RECALL_GRADES.get(finding.get("evidence_status")) if isinstance(finding, dict) else None
        graded.append({**finding, "receipt_grade": grade} if grade else finding)
    return {**result, "findings": graded}


def register(mcp, state_dir, read, write):
    """Register the claim-receipt tools on the Jarvis server."""
    mcp._lowlevel_server.instructions = (mcp.instructions or "") + INSTRUCTIONS

    def call(action, *args, **kwargs):
        try:
            return action(state_dir(), *args, **kwargs)
        except (ValueError, OSError) as error:
            raise refused(error) from error

    def blind(state, record):
        """A claim and its standing as these tools show them; a computed value stays hidden
        until the second check."""
        found = receipts.standing(state, record["claim_id"])
        shown = {**record, "grade": found["grade"], "standing": found,
                 "plain_words": " ".join([plain_words.grade(record["kind"], found["grade"])]
                                         + [plain_words.fact(item) for item in found["facts"]]
                                         + [plain_words.note(item) for item in found["notes"]])}
        if receipts.value_hidden(state, record["claim_id"]):
            shown.pop("receipt_sha256", None)
            shown["value"] = None
            shown["value_hidden"] = HIDDEN
        return shown

    def with_words(proposal):
        return {**proposal, "plain_words": plain_words.proposal(proposal)}

    @mcp.tool(annotations=read)
    def jarvis_receipts_guide() -> str:
        """Read this first: how to do every claim-receipt step from chat, in plain words, with no command line."""
        folder = data_folder(create=True)
        where = str(folder) if folder else ("not usable: whoever installed Jarvis pointed it at a folder that "
                                            "does not exist (JARVIS_RECEIPTS_DIR)")
        return GUIDE.replace("{folder}", where).replace("{contract}", calc_programs.CONTRACT)

    @mcp.tool(annotations=write)
    def jarvis_propose_dataset(dataset_id: DatasetId, kind: Literal["observations", "ledger", "marks"],
                               source: Text, version: Text, csv_path: FilePath,
                               checks: Annotated[list[DeclaredCheck], Field(max_length=20)] | None = None,
                               ) -> dict[str, Any]:
        """Propose a CSV from the researcher's Jarvis folder as a dataset. Only the researcher approves it."""
        path = fenced(csv_path)
        proposal = call(dataset_proposals.propose, dataset_id=dataset_id, kind=kind, source=source,
                        version=version, path=path, checks=[item.model_dump() for item in checks or ()],
                        proposed_by="assistant in chat")
        proposal = with_words(proposal)
        proposal["researcher_next_step"] = (
            "Read the researcher the headline, every warning and every note in plain_words, then ask the "
            "question. Call jarvis_approve_dataset only after they explicitly say yes."
            if proposal["plain_words"]["question"] else
            "This file cannot be approved as it is. Tell the researcher what blocks it, in plain_words.")
        return proposal

    @mcp.tool(annotations=read)
    def jarvis_get_dataset_proposal(proposal_id: ProposalId) -> dict[str, Any]:
        """Read a dataset proposal, its hash, warnings, notes and approval status, with plain words."""
        return with_words(call(dataset_proposals.get_proposal, proposal_id))

    @mcp.tool(annotations=write)
    def jarvis_approve_dataset(proposal_id: ProposalId, proposal_sha256: Hash,
                               answers: Annotated[dict[str, Text], Field(max_length=100)] | None = None,
                               reviewer: Name = "Researcher") -> dict[str, Any]:
        """Record, in chat, the researcher's approval of the displayed data file, only after they explicitly agree.

        Use the exact proposal ID and hash that were shown. ``answers`` maps each warning's
        flag_id to what the researcher said about it. Never infer approval from a request to
        load, check or analyse a file. It is recorded as approved by the assistant in chat;
        ``reviewer`` is kept only as a label.
        """
        approved = call(dataset_proposals.approve, proposal_id, proposal_sha256, reviewer=reviewer,
                        acknowledged_flags=answers or {}, channel=CHANNEL)
        call(signoff.record_chat, "dataset", proposal_id, sha256=proposal_sha256)
        return {**approved, "plain_words": f"Recorded by the assistant in chat: approval of the data file "
                f"'{approved['dataset_id']}', said to be the researcher's (name given: {approved['reviewer']}, which "
                "Jarvis does not check). Next, decide where the working part of the data ends."}

    @mcp.tool(annotations=write)
    def jarvis_read_partition(dataset_id: DatasetId, role: Literal["training", "holdout"], purpose: Text,
                              preview_rows: Annotated[int, Field(ge=0, le=200, strict=True)] = 20,
                              ) -> dict[str, Any]:
        """Read one recorded part of an approved, divided dataset and journal the reading.

        Returns the reading ID that calculations name, the columns and the first rows. The
        part kept aside ("holdout") opens only after the researcher's choices are final.
        """
        found = call(exploration.read_partition, dataset_id, role, purpose=purpose)
        rows = found.pop("rows")
        part = "the working part" if role == "training" else "the part kept aside"
        return {**found, "columns": list(rows[0]) if rows else [], "preview": rows[:preview_rows],
                "plain_words": f"Read {part} of '{dataset_id}': {found['row_count']} rows."}

    @mcp.tool(annotations=write)
    def jarvis_freeze_exploration(dataset_id: DatasetId, choices: dict[str, Any],
                                  frozen_by: Name = "Researcher") -> dict[str, Any]:
        """Make the researcher's choices final, only after they say so. This unlocks the part kept aside.

        ``choices`` records what was settled on the working part (method, settings, claim
        labels). It cannot be changed afterwards. It is recorded as done by the assistant in
        chat; ``frozen_by`` is kept only as a label.
        """
        stored = call(exploration.freeze, dataset_id, choices=choices,
                      frozen_by=f"assistant in chat (name given: {frozen_by})", channel=CHANNEL)
        call(signoff.record_chat, "freeze", dataset_id, sha256=stored["choices_sha256"])
        return {**stored, "plain_words": f"Recorded by the assistant in chat: the choices for '{dataset_id}' are "
                "final and cannot be changed. The part of the data kept aside can now be read for the final test."}

    @mcp.tool(annotations=write)
    def jarvis_record_computed_claim(
            claim_id: ClaimId, definition: Text, program: Program,
            inputs: Annotated[dict[str, ReadId], Field(min_length=1, max_length=20)],
            value_key: Annotated[str, Field(min_length=1, max_length=100)] | None = None,
            decimals: Annotated[int, Field(ge=0, le=12, strict=True)] | None = None,
            unit: Annotated[str, Field(min_length=1, max_length=100)] | None = None,
            tolerance: Annotated[float, Field(ge=0, allow_inf_nan=False)] = 0) -> dict[str, Any]:
        """Run a calculation on journaled readings and record the number. The result stays hidden.

        ``program`` is Python text that defines compute(inputs) (see jarvis_receipts_guide);
        ``inputs`` maps each input name to a reading ID from jarvis_read_partition. Describe
        the calculation in ``definition`` without stating its result.
        """
        def record(state):
            with calc_programs.stored(state, program) as script:
                made = receipts.record_computed(
                    state, claim_id, script=script,
                    inputs={name: {"read_id": read} for name, read in inputs.items()},
                    definition=definition, value_key=value_key, decimals=decimals, unit=unit, tolerance=tolerance,
                    channel=CHANNEL)
            return blind(state, made)
        shown = call(record)
        notes = [plain_words.note(item) for item in shown["standing"]["notes"]]
        shown["plain_words"] = " ".join(["Recorded. Jarvis keeps the result hidden until a second calculation has "
                                         "been sent separately; ask for the second check next."]
                                        + (["Notes for the researcher:"] + notes if notes else []))
        return shown

    def source_words(proposal):
        return {**proposal, "plain_words": plain_words.source_proposal(proposal)}

    @mcp.tool(annotations=write)
    def jarvis_propose_source(capture_path: FilePath, locator: Text) -> dict[str, Any]:
        """Propose a saved copy of an outside source from the Jarvis folder. Only the researcher approves it.

        ``locator`` says where it came from: a web address or the document's reference.
        """
        path = fenced(capture_path)
        proposal = source_words(call(source_approvals.propose, path=path, locator=locator,
                                     proposed_by="assistant in chat"))
        proposal["researcher_next_step"] = (
            "Read the researcher the headline and every warning in plain_words, ask them to compare the copy with "
            "the real source, then ask the question. Call jarvis_approve_source only after they explicitly say yes.")
        return proposal

    @mcp.tool(annotations=read)
    def jarvis_get_source_proposal(proposal_id: ProposalId) -> dict[str, Any]:
        """Read a saved-source proposal, its hash, warnings and approval status, with plain words."""
        return source_words(call(source_approvals.get_proposal, proposal_id))

    @mcp.tool(annotations=write)
    def jarvis_approve_source(proposal_id: ProposalId, proposal_sha256: Hash,
                              answers: Annotated[dict[str, Text], Field(max_length=20)] | None = None,
                              reviewer: Name = "Researcher") -> dict[str, Any]:
        """Record, in chat, the researcher's approval of the displayed saved source, only after they explicitly agree.

        Use the exact proposal ID and hash that were shown. ``answers`` maps each warning's
        flag_id to what the researcher said about it. It is recorded as approved by the
        assistant in chat; ``reviewer`` is kept only as a label.
        """
        approved = call(source_approvals.approve, proposal_id, proposal_sha256, reviewer=reviewer,
                        acknowledged_flags=answers or {}, channel=CHANNEL)
        call(signoff.record_chat, "source", proposal_id, sha256=proposal_sha256)
        return {**approved, "plain_words": "Recorded by the assistant in chat: approval of this saved copy as a "
                f"source, said to be the researcher's (name given: {approved['reviewer']}, which Jarvis does not "
                "check). Its exact words can now be quoted, naming the same place it "
                "came from."}

    @mcp.tool(annotations=write)
    def jarvis_record_sourced_claim(claim_id: ClaimId, locator: Text, excerpt: Text,
                                    capture_path: FilePath | None = None) -> dict[str, Any]:
        """Record exact words quoted from an approved saved copy in the Jarvis folder, or from jarvis:split/<id>."""
        capture = None if capture_path is None else fenced(capture_path)
        return call(receipts.record_sourced, claim_id, locator=locator, excerpt=excerpt, capture=capture)

    @mcp.tool(annotations=write)
    def jarvis_record_judgment(claim_id: ClaimId, rationale: Text,
                               depends_on: Annotated[list[ClaimId], Field(max_length=50)] | None = None,
                               ) -> dict[str, Any]:
        """Record the author's labelled opinion, optionally leaning on recorded claims."""
        return call(receipts.record_judgment, claim_id, rationale=rationale, depends_on=depends_on or [])

    @mcp.tool(annotations=read)
    def jarvis_list_claims(claim_id: ClaimId | None = None) -> dict[str, Any]:
        """List recorded claims, or one claim, with grades, standing (facts, notes, problems) and plain words."""
        def listed(state):
            chosen = [receipts.claim(state, claim_id)] if claim_id else receipts.claims(state)
            found = []
            for record in chosen:
                shown = blind(state, record)
                found.append({**shown, "findings": shown["standing"]["problems"]})
            return {"claims": found}
        return call(listed)

    @mcp.tool(annotations=write)
    def jarvis_regenerate_claim(claim_id: ClaimId) -> dict[str, Any]:
        """Run a recorded calculation again on its recorded data and say whether the number repeats."""
        found = call(receipts.regenerate, claim_id)
        return {**found, "plain_words": "The same calculation gave the same number again." if found["identical"]
                else "The calculation did not repeat: " + " ".join(
                    plain_words.explain(item["reason"])["meaning"] for item in found["findings"])}

    @mcp.tool(annotations=write)
    def jarvis_issue_recompute_packet(
            claim_ids: Annotated[list[ClaimId], Field(min_length=1, max_length=50)]) -> dict[str, Any]:
        """Issue a packet for the second check of calculated numbers. It carries no result."""
        issued = call(recompute.packet, claim_ids)
        return {**issued, "contract": calc_programs.CONTRACT,
                "plain_words": "Write the second calculation from each description and send it with "
                               "jarvis_submit_recompute. The value must be returned under the claim's label."}

    @mcp.tool(annotations=write)
    def jarvis_submit_recompute(packet_id: PacketId, claim_id: ClaimId, program: Program,
                                checked_by: Name = "Second check") -> dict[str, Any]:
        """Run a second calculation, sent separately, for one claim of a packet and record the outcome.

        When it agrees, Jarvis also runs the first calculation once more: a number is
        recalculated only if the first calculation repeats and the second one agrees.
        """
        def submit(state):
            with calc_programs.stored(state, program) as script:
                outcome = recompute.submit(state, packet_id, claim_id, script, submitted_by=checked_by,
                                           channel=CHANNEL)
            if outcome["state"] == "agreed" and receipts.grade(state, claim_id) == "recorded":
                try:
                    receipts.regenerate(state, claim_id)
                except Refused:
                    pass  # the grade below says what is still missing
            return {**outcome, "grade": receipts.grade(state, claim_id)}
        outcome = call(submit)
        if outcome["state"] != "agreed":
            words = plain_words.refusal("recompute_disagreed")
        elif outcome["grade"] == "recalculated":
            words = plain_words.grade("computed", "recalculated")
        else:
            words = ("The second calculation agreed, but the number is not proven yet: "
                     + plain_words.grade("computed", outcome["grade"]))
        return {**outcome, "plain_words": words}

    @mcp.tool(annotations=read)
    def jarvis_recompute_status(claim_id: ClaimId) -> dict[str, Any]:
        """Read a claim's second-check state and attempts."""
        return call(recompute.status, claim_id)

    @mcp.tool(annotations=read)
    def jarvis_check_document(source: Document) -> dict[str, Any]:
        """Check page text for numbers or statements without receipts, with plain words. This builds nothing."""
        checked = call(receipts.check_document, source, blind=True)
        return {**checked, "plain_words": plain_words.document(source, checked["findings"])}

    @mcp.tool(annotations=read)
    def jarvis_build_document(source: Document) -> dict[str, Any]:
        """Build the page with its values and a Receipts section, or refuse and say which lines lack proof.

        A page built from chat needs every number recalculated. There is no lower setting
        here, so a page cannot be used to read a number before its second check.
        """
        try:
            return receipts.build_document(state_dir(), source, blind=True)
        except Refused as error:
            words = plain_words.document(source, error.findings)
            listed = "; ".join(f"line {item['line']}: {' '.join(item['problems'])}" for item in words["lines"])
            codes = ", ".join(sorted({item["reason"] for item in error.findings}))
            raise ToolError(f"{words['headline']} {listed} [{error.reason}: {codes}]") from error
        except (ValueError, OSError) as error:
            raise refused(error) from error

    @mcp.tool(annotations=write)
    def jarvis_request_signoff(kind: Literal["dataset", "source", "freeze", "claim"],
                               subject_id: Annotated[str, Field(min_length=1, max_length=200)],
                               choices: dict[str, Any] | None = None) -> dict[str, Any]:
        """Ask the researcher to decide on the review page: approve data, a saved source or final choices, or sign a number.

        ``subject_id`` is the proposal ID for "dataset" and "source", the dataset ID for
        "freeze" (with ``choices``) and the claim label for "claim". Returns the page's link
        for the researcher; only they can decide there.
        """
        asked = call(signoff.request, kind, subject_id, choices=choices)
        where = asked["url"] or "unavailable (the page could not be started on this computer)"
        return {**asked, "plain_words": f"A review page is ready for the researcher: {where}. Ask them to open it, "
                "read it and decide there. Then check the outcome with jarvis_signoff_status."}

    @mcp.tool(annotations=read)
    def jarvis_signoff_status(request_id: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]) -> dict[str, Any]:
        """Read whether the researcher has decided on a review page, and what."""
        found = call(signoff.status, request_id)
        if found["decision"] is not None:
            words = f"The researcher {found['decision']} this on the review page."
        elif found["current"]:
            words = "No decision yet. The researcher can still decide on the page."
        else:
            words = "What the page showed has changed. Ask for a new review page."
        return {**found, "plain_words": words}
