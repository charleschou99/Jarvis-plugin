"""Plain words for claim receipts, for a researcher who has never seen a command line.

The gate modules speak in stable reason codes (``kit/refusals.py``) because tests and
programs need them. A person needs to be told what happened and what to do next. This
module holds that wording in one place and nothing else: it never decides anything.

``WORDS`` maps every reason code the claim-receipt modules can raise or report to
``(meaning, next_step)``. ``behavior_tests/test_claim_plain_words.py`` fails when a reason
is added to a gate module without wording here.

Wording rules: say what happened, then what to do. No reason codes, hashes, file formats
or program names in the sentences. "The working part" is the training partition and "the
part kept aside" is the holdout.
"""
import re


WORDS = {
    # data files and their approval
    "invalid_id": ("That name cannot be used for a data file.",
                   "Pick a short name made of letters, digits, dots, dashes or underscores."),
    "dataset_exists": ("Jarvis already has this data, under this name or with the same contents.",
                       "Use the data that is already there, or pick a new name if this file really is different."),
    "invalid_kind": ("Jarvis was not told what kind of table this is.",
                     "The assistant should say whether it holds observations, a ledger or marks."),
    "invalid_field": ("The data file's origin or version is missing.",
                      "Say where the file came from and which version or date it is."),
    "unreadable": ("Jarvis could not read that file as a table.",
                   "Save it from your spreadsheet program as 'CSV UTF-8', with the column names in the "
                   "first row, and try again."),
    "unknown_check": ("The assistant asked for a check Jarvis does not have.",
                      "The assistant should ask only for the unique-rows check."),
    "unknown_column": ("A check named a column the file does not have.",
                       "The assistant should use the column names exactly as they appear in the file."),
    "unknown_proposal": ("Jarvis has no record of that data file being proposed.",
                         "Ask the assistant to propose the file again."),
    "hash_mismatch": ("The approval was for a different version of the proposal than the one on record.",
                      "Ask the assistant to show the proposal again and approve that one."),
    "declared_check_violated": ("Rows that should each appear once are repeated in the file.",
                                "This cannot be approved as it is. Fix the file, or decide the rows are not "
                                "meant to be unique, and propose it again."),
    "unacknowledged_flag": ("One of the warnings about this file has not been answered.",
                            "Say, for each warning, why the data is still fine to use."),
    "unknown_flag": ("An answer was given to a warning this file does not have.",
                     "Ask the assistant to show the warnings again."),
    "invalid_reviewer": ("The approval has no name on it.",
                         "Say who is approving, in up to 100 characters."),
    "snapshot_changed": ("Jarvis's saved copy of this file has changed since it was proposed.",
                         "Do not use it. Ask the assistant to propose the file again from the original."),
    "path_refused": ("Jarvis reads files only from your Jarvis folder, and that file is not in it.",
                     "Move or copy the file into your Jarvis folder and ask again."),
    # reading data
    "unknown_dataset": ("Jarvis does not know that data.",
                        "It has to be proposed and approved by you first."),
    "split_missing": ("The data has not yet been divided into a working part and a part kept aside.",
                      "Decide where the dividing line is, then ask the assistant to record it."),
    "source_changed": ("The data has changed since it was divided into its two parts.",
                       "Numbers taken before the change cannot be trusted. Divide the new data and start again."),
    "holdout_not_frozen": ("The part kept aside is still locked.",
                           "It opens only after you say your choices on the working part are final."),
    "partition_changed": ("Jarvis's saved rows for this data no longer match what was recorded.",
                          "Do not use them. Divide the data again and redo the numbers."),
    "invalid_role": ("Jarvis was asked for a part of the data that does not exist.",
                     "The assistant should ask for the working part or the part kept aside."),
    "unknown_read": ("A calculation pointed at a reading of the data that Jarvis has no record of.",
                     "The assistant should read the data through Jarvis first and use that reading."),
    "invalid_purpose": ("The reason for looking at the data was left out.",
                        "The assistant should say in a few words why it is reading the data."),
    "already_frozen": ("Your choices for this data were already made final.",
                       "They cannot be changed afterwards. That is what makes the final test fair."),
    "invalid_choices": ("Nothing was written down as the final choices.",
                        "Say what you settled on, for example the method and its settings."),
    "invalid_freezer": ("The final choices have no name on them.",
                        "Say who is making them final."),
    # recording statements
    "invalid_claim_id": ("That label cannot be used for a statement.",
                         "The assistant should use lowercase letters, dashes or underscores, with no digits."),
    "claim_exists": ("A statement with that label is already recorded, and records cannot be changed.",
                     "The assistant should record the new statement under a new label."),
    "definition_missing": ("The number has no description of how it is worked out.",
                           "The assistant should describe the calculation in plain words."),
    "input_not_gated": ("The calculation tried to use data that did not come through Jarvis.",
                        "Only data you approved, read through Jarvis, can back a number."),
    "script_missing": ("The calculation's program could not be found.",
                       "The assistant should send the program again."),
    "script_failed": ("The calculation did not finish, or it did not produce a usable number.",
                      "The assistant should fix the calculation and run it again."),
    "program_refused": ("Jarvis refused to run that calculation because it does more than arithmetic "
                        "on the data.",
                        "The assistant should rewrite it without files, the internet or other programs."),
    "value_missing": ("The calculation ran but did not produce the number it was meant to.",
                      "The assistant should make the calculation return a value under the statement's label."),
    "invalid_value": ("The calculation produced something that is not a usable number or short text.",
                      "The assistant should fix the calculation."),
    "invalid_option": ("One of the details given with this request is not allowed.",
                       "The assistant should read the technical detail and correct it."),
    "capture_missing": ("The saved copy of the source document is missing.",
                        "Save the source in your Jarvis folder and ask again."),
    "capture_changed": ("The saved copy of the source document has changed since it was quoted.",
                        "The quotation no longer counts. Save the source again and record a new quotation."),
    "excerpt_not_in_capture": ("Those words are not in the saved source document.",
                               "Quote the source exactly as it is written, or drop the statement."),
    "number_from_web_page": ("Jarvis does not quote a number from a saved web page. It cannot tell how a "
                             "browser shows a number in one.",
                             "Save the text of the source as a plain-text file in your Jarvis folder, have it "
                             "approved, and quote the number from that copy."),
    "unsupported_locator": ("Jarvis cannot use that as the place a quotation came from.",
                            "Save a copy of the source in your Jarvis folder and quote from that."),
    # saved sources and their approval
    "source_not_approved": ("You have not approved the saved copy this quotation comes from.",
                            "Ask the assistant to show you the saved copy and where it came from, then approve it "
                            "if it is a true copy."),
    "locator_not_approved": ("You approved this saved copy, but as coming from a different place.",
                             "The assistant should name the place you approved, or propose the copy again."),
    "source_not_text": ("Jarvis can only quote from a copy saved as plain text or a web page.",
                        "Save the source again as text or as a web page in your Jarvis folder."),
    "source_written_by_jarvis": ("That file was made by Jarvis itself, so it is not an outside source.",
                                 "Quote the original document instead, saved in your Jarvis folder."),
    "source_is_calculation": ("That file is a calculation behind one of the numbers, not an outside source.",
                              "A calculated number is shown as a calculation, never as a quotation."),
    "unknown_source_proposal": ("Jarvis has no record of that saved copy being proposed.",
                                "Ask the assistant to propose the saved copy again."),
    "source_already_approved": ("This saved copy was already approved, with different answers.",
                                "Nothing more is needed. Approve a new proposal if something has changed."),
    "unknown_dependency": ("An opinion leans on a statement that was never recorded.",
                           "Record that statement first, or remove the link."),
    "unknown_claim": ("This points to a statement that was never recorded.",
                      "Record it first, or remove the reference."),
    "not_computed": ("Only a calculated number can be rechecked this way.",
                     "Quotations and opinions are checked differently."),
    # the second calculation
    "empty_packet": ("No number was named for the second check.",
                     "The assistant should name at least one calculated number."),
    "unknown_packet": ("Jarvis has no record of that second-check request.",
                       "The assistant should ask for a new one."),
    "claim_not_in_packet": ("That number is not part of this second-check request.",
                            "The assistant should ask for a second check that includes it."),
    "primary_script_reused": ("The second calculation is the first one, byte for byte, so it proves nothing.",
                              "It has to be written separately, from the description alone."),
    "recompute_disagreed": ("A second calculation, sent separately, got a different answer.",
                            "Do not rely on this number. Find out which calculation is wrong; the dispute "
                            "stays on record."),
    # integrity of what was recorded
    "script_changed": ("The calculation behind this number has changed or gone missing since it was recorded.",
                       "The number no longer counts. Record it again."),
    "input_changed": ("The data behind this number has changed since it was recorded.",
                      "The number no longer counts. Record it again on the current data."),
    "value_changed": ("Running the same calculation again gave a different number.",
                      "Do not rely on it until the assistant finds out why it is not repeatable."),
    # the page
    "value_altered": ("Something written right against a calculated number changes the number a reader sees.",
                      "Leave a space between the number and any sign, or letters that look like digits."),
    "unit_not_allowed": ("The unit given for this number could be read as more digits, or holds characters a "
                         "unit cannot have.",
                         "Give the unit in plain words, such as days or users, with no digits or dots."),
    "text_value_not_in_data": ("The calculation returned words that do not appear in the data.",
                               "A calculation may return a label from the data, such as a name or a date; write "
                               "anything else as a quotation or an opinion."),
    "capture_not_split_rule": ("This quotation comes from more of Jarvis's record of the dividing line than the "
                               "rule itself.",
                               "Quote the rule again; only the rule for dividing the data can be quoted."),
    "hand_typed_number": ("A number here was typed by hand. It did not come from a calculation or a "
                          "quoted source.",
                          "Replace it with a calculated number or an exact quotation, or remove it."),
    "typed_text_too_long": ("Typed text goes in Jarvis's own box, so it may be at most 24 characters, such as Q3, "
                            "2024 or a date.",
                            "Write a longer passage as ordinary text, outside the typed marks."),
    "unreceipted_statement": ("This sentence has no proof attached.",
                              "Attach a calculation, a quotation or an opinion label, or remove it."),
    "value_marker_not_computed": ("This line shows a number that is not the result of a calculation.",
                                  "Only calculated numbers can be inserted as values."),
    "judgment_unlabelled": ("This is an opinion, but it is not labelled as one.",
                            "Start the sentence with the word Judgment."),
    "grade_below_minimum": ("This number has not yet reached the level the page asks for: a second calculation, "
                            "sent separately, that agrees, or a person's signature.",
                            "Ask for the second calculation, or for the researcher to sign, before the page is "
                            "built."),
    "reserved_heading": ("The page has its own heading called Receipts.",
                         "Rename it. Jarvis adds the Receipts section itself."),
    "build_refused": ("The page cannot be built yet because some statements have no proof.",
                      "Fix the lines listed, then build again."),
    "receipt_changed": ("The stored record of this claim was edited after Jarvis recorded it.",
                        "Record the claim again; do not edit Jarvis's records by hand."),
    "unknown_kind": ("Jarvis can only ask a person to decide on data, a saved source, final choices or a number.",
                     "Ask again for one of those four."),
    "unknown_request": ("Jarvis has no record of that request for a decision.",
                        "Ask for a new review page."),
    "not_recalculated": ("A number can be signed only after a second calculation, sent separately, agreed.",
                         "Ask for the second calculation first, then for the signature."),
    "material_missing": ("Something the review page must show is missing or can no longer be read.",
                         "Ask the assistant to save it again, then ask for a new review page."),
    "stale_request": ("What the review page showed has changed since it was opened.",
                      "Ask for a new review page and decide on what it shows now."),
    "already_decided": ("A decision was already recorded on this review page.",
                        "Ask for a new review page if the decision should change."),
    "bad_token": ("The review page form came from an older session of Jarvis.",
                  "Open the link again and decide on the page it opens."),
    "invalid_decision": ("The decision was neither approve nor decline.",
                         "Choose Approve or Decline on the review page."),
    "signing_needs_review_page": ("Only you can sign a number, and only on the review page.",
                                  "Ask the assistant for the review page link and sign it there."),
}
GRADES = {
    ("computed", "signed"): "Signed: recalculated, and a person signed it on the review page.",
    ("computed", "recalculated"): "Recalculated: Jarvis ran the calculation again and got the same number, and a "
                                  "second, separately sent calculation agreed. No person has signed it.",
    ("computed", "regenerated"): "Calculated from the data and repeated with the same result. No second "
                                 "calculation yet.",
    ("computed", "recorded"): "Calculated from the data once. Not yet rechecked.",
    ("computed", "disputed"): "In dispute: a second calculation, or a rerun of the same one, got a different "
                              "answer.",
    ("computed", "invalid"): "Broken: the data or the calculation changed after the number was recorded.",
    ("sourced", "excerpt_matched"): "Quoted: these exact words are in a saved source document that was approved, "
                                    "or in the rule Jarvis recorded for dividing the data. Each line says who "
                                    "approved it and how.",
    ("sourced", "unapproved"): "Not usable yet: nobody has approved the saved source document these words come "
                               "from.",
    ("sourced", "invalid"): "Broken: the saved source document is missing or has changed.",
    ("judgment", "judgment"): "Opinion: the author's view, not a fact.",
}
BY = {"jarvis": "Jarvis did this itself and can redo it",
      "assistant": "recorded by the assistant in chat",
      "command_line": "recorded outside chat, through Jarvis's developer commands",
      "person": "decided by a person on the review page"}
FACTS = {"calculated": "The first calculation was sent",
         "rerun_identical": "The calculation was run again and gave the same value",
         "second_calculation_agreed": "A second calculation, sent separately before Jarvis stated the value, got "
                                      "the same value; it was sent",
         "data_approved": "The data '{dataset_id}' was approved",
         "data_not_approved": "The data '{dataset_id}' was never approved by anyone",
         "source_approved": "The saved source was approved",
         "split_rule": "The words are the rule Jarvis recorded for dividing the data",
         "choices_frozen": "The choices for '{dataset_id}' were made final before its kept-aside part was read",
         "signed": "The claim was signed",
         "declined": "A person declined this on the review page"}
# Variants of a fact, chosen by a field of the fact (``fact``).
_AGREED_WITHIN = ("A second calculation, sent separately before Jarvis stated the value, got {second_value} "
                  "where the first got {first_value}: a different value, within the tolerance of {tolerance} the "
                  "assistant set, so it counts as agreeing; it was sent")
_FROZEN_LATE = ("The choices for '{dataset_id}' were made final before its kept-aside part was read, and a "
                "person approved them on the review page only after that part had been read; they were made final")
NOTES = {
    "number_not_in_description": "The {calculation} calculation uses the number {value}, which its description "
                                "does not mention.",
    "word_not_in_description": "The {calculation} calculation compares the data with '{value}', which its "
                              "description does not mention.",
    "reads_outside_inputs": "The {calculation} calculation may read something other than its data ({value}).",
    "same_form_as_first": "The second calculation has the same form as the first once names are ignored. Two "
                          "people often write the same plain program, but it may also be a copy.",
    "same_form_as_disputed": "The calculation has the same form as '{claim_id}', which is disputed, on the same "
                             "data.",
    "same_value_without_data": "The {calculation} calculation gives the same value with every row of its data "
                               "removed. That is right for a true count of zero; otherwise the value may not come "
                               "from the data.",
    "value_in_description": "The description or the unit states the claim's own value, so the value was "
                            "stated before the second calculation was sent.",
    "bundled_example_data": "It is calculated from bundled example data that no person approved.",
    "scale_word_after_value": "A word right after the value changes its size (such as 'million' or '%').",
    "scale_word_in_unit": "The unit the assistant gave holds a word that changes the size of a number (such as "
                          "'million').",
    "second_calculation_missing": "A second calculation is on record as agreeing, but Jarvis cannot find its "
                                  "program, so it does not count.",
    "quote_order_differs": "A sentence gives the quoted numbers in a different order from the source.",
    "digit_lookalike_next_to_value": "Next to this value, or on its line, is a word of letters that look like "
                                     "0 or 1, which can read as digits.",
    "split_rule_chosen_by_author": "The dividing line was chosen by whoever recorded the split; it is not a fact "
                                   "about the world.",
}


def fact(item):
    """One plain sentence for a fact of ``receipts.standing``: what, then who and how."""
    code = item.get("fact")
    words = FACTS.get(code, str(code))
    if code == "second_calculation_agreed" and item.get("printed_same") is False:
        words = _AGREED_WITHIN
    elif code == "choices_frozen" and item.get("after_holdout_read"):
        words = _FROZEN_LATE
    what = words.format_map(_Blank(item))
    label = f"; the name given was '{item['label']}', which Jarvis does not check" if item.get("label") else ""
    if code in ("data_not_approved", "split_rule", "declined"):
        return f"{what}{label}."
    person = item.get("person") or {}
    if item.get("rests_on_nobody"):
        why = ("a person declined it on the review page" if person.get("decision") == "declined" else
               "what a person approved on the review page has changed since")
        return f"{what}, but nobody's approval carries it now: {why}{label}."
    how = BY.get(item.get("by"), "recorded by an unknown hand")
    if item.get("recorded_before_channels"):
        how += " (recorded before Jarvis noted how)"
    if item.get("by") != "person" and person.get("decision") == "declined":
        how += "; a person declined it on the review page"
    elif item.get("by") != "person" and person.get("decision") == "approved" and not item.get("after_holdout_read"):
        how += "; a person's approval on the review page no longer covers what is there now"
    return f"{what}: {how}{label}."


def note(item):
    """One plain sentence for a note of ``receipts.standing``."""
    return NOTES.get(item.get("note"), str(item.get("note"))).format_map(_Blank(item))


class _Blank(dict):
    def __missing__(self, key):
        return "?"


_HEADING = re.compile(r"#{1,6}(?=[ \t]|$)")


def explain(reason):
    """``{"meaning": str, "next_step": str}`` for a reason code; a neutral fallback if unknown."""
    meaning, step = WORDS.get(reason, ("Jarvis refused this request.",
                                       "The assistant should read the technical detail and try again."))
    return {"meaning": meaning, "next_step": step}


def refusal(reason, detail=""):
    """One message for a refused request: plain words first, the technical detail last."""
    words = explain(reason)
    text = f"{words['meaning']} {words['next_step']}"
    return f"{text} [{reason}: {detail}]" if detail else f"{text} [{reason}]"


def grade(kind, value):
    """Plain words for a claim's grade."""
    return GRADES.get((kind, value), f"{kind}, {value}")


def _count(number, noun):
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def _flag(flag):
    column = flag["columns"][0] if flag.get("columns") else "?"
    if flag["check"] == "constant_column":
        return (f"Column '{column}' holds the same value on every row. It may be a placeholder that was never "
                f"filled in rather than real data.")
    if flag.get("summary"):
        least = "at least " if flag.get("pair_count_at_least") else ""
        examples = "; ".join(f"'{item['entities'][0]}' and '{item['entities'][1]}' ({item['shared_rows']} rows)"
                             for item in flag.get("examples", ()))
        return (f"In column '{column}', {least}{flag['pair_count']} pairs of names have rows that are identical "
                f"in every other column. They may be the same thing listed under two names. The largest: "
                f"{examples}.")
    first, second = flag["entities"]
    share = round(flag["shared_fraction"] * 100)
    return (f"In column '{column}', '{first}' and '{second}' have {_count(flag['shared_rows'], 'row')} that are "
            f"identical in every other column ({share}% of the smaller one). They may be the same thing "
            f"listed under two names.")


def proposal(record):
    """Plain words for a dataset proposal: what it is, what blocks it, what needs a decision.

    Returns ``{"headline": str, "blocking": [str], "warnings": [{"flag_id": str, "plain":
    str}], "notes": [str], "question": str | None}``. ``question`` is the thing to ask the
    researcher, or None when the file cannot be approved as it is.
    """
    blocking = [f"Rows that should each appear once (by {', '.join(item['columns'])}) are repeated. {item['detail']}"
                for item in record.get("declared", ()) if item["status"] == "violated"]
    warnings = [{"flag_id": flag["flag_id"], "plain": _flag(flag)} for flag in record.get("flags", ())]
    notes = [f"Column '{note['columns'][0]}' always holds '{note['value']}'. That is normal for a file about one "
             f"thing; no decision is needed." for note in record.get("notes", ())]
    headline = (f"Data file '{record['dataset_id']}' from {record['source']} ({record['version']}): "
                f"{_count(record['row_count'], 'row')}, {_count(len(record['columns']), 'column')}.")
    if record.get("status") == "approved":
        return {"headline": headline + " You approved it.", "blocking": [], "warnings": warnings, "notes": notes,
                "question": None}
    if blocking:
        question = None
        headline += " It cannot be approved as it is."
    elif warnings:
        question = (f"Jarvis found {_count(len(warnings), 'warning')}. For each one, is the data still fine to "
                    f"use, and why? Then: do you approve this data for research?")
        headline += (" 1 warning needs your decision." if len(warnings) == 1
                     else f" {len(warnings)} warnings need your decision.")
    else:
        question = "Jarvis found nothing wrong with it. Do you approve this data for research?"
        headline += " No warnings."
    return {"headline": headline, "blocking": blocking, "warnings": warnings, "notes": notes, "question": question}


SOURCE_FLAGS = {
    "looks_like_code": "This file looks like program code, not a document. Words in code, comments included, "
                       "are the programmer's, not the outside source's.",
    "looks_like_data_export": "This file looks like a data export, not a document. A figure in an export was "
                              "usually calculated by someone, perhaps by the assistant.",
    "contains_calculated_value": "This file contains a number that Jarvis calculated for this research. It may be "
                                 "a copy of that calculation rather than an outside source.",
    "locator_is_local": "The place it came from is given as a file on this computer, not an outside source.",
    "display_unknown": "The saved page carries a style sheet, a style attribute or a script, so Jarvis cannot tell "
                       "which of its words a browser would show. Some words in it may be hidden from a reader.",
}


def source_proposal(record):
    """Plain words for a saved-source proposal: what it is and what the researcher must decide.

    Returns ``{"headline": str, "warnings": [{"flag_id": str, "plain": str}], "question":
    str | None}``. ``question`` is None once approved.
    """
    warnings = [{"flag_id": flag["flag_id"], "plain": SOURCE_FLAGS.get(flag["check"], flag.get("detail", ""))}
                for flag in record.get("flags", ())]
    headline = f"Saved copy '{record['file_name']}', said to come from {record['locator']}."
    if record.get("status") == "approved":
        return {"headline": headline + " You approved it.", "warnings": warnings, "question": None}
    check = ("Before you answer, open the original source yourself and compare it with this copy. Approve it only "
             "if it is a true copy of a document someone outside this research wrote.")
    if warnings:
        headline += (" 1 warning needs your decision." if len(warnings) == 1
                     else f" {len(warnings)} warnings need your decision.")
        question = (f"{check} For each warning, why is the copy still an outside source? Then: do you approve "
                    f"it as a source that can be quoted?")
    else:
        headline += " No warnings."
        question = f"{check} Do you approve it as a source that can be quoted?"
    return {"headline": headline, "warnings": warnings, "question": question}


def document(source, findings):
    """Plain words for a document check.

    Returns ``{"headline": str, "lines": [{"line": int, "text": str, "problems": [str]}]}``
    with one entry per line that has a finding, in page order. Findings without a line
    (there are none today) are listed under line 0.
    """
    lines = source.splitlines() if isinstance(source, str) else []
    statements = sum(1 for line in lines if line.strip() and not _HEADING.match(line))
    by_line = {}
    for item in findings:
        words = explain(item["reason"])
        text = f"{words['meaning']} {words['next_step']}"
        if item.get("subject"):
            text += f" (about: {item['subject']})"
        by_line.setdefault(item.get("line") or 0, [])
        if text not in by_line[item.get("line") or 0]:
            by_line[item.get("line") or 0].append(text)
    listed = [{"line": number, "text": lines[number - 1].strip() if 0 < number <= len(lines) else "",
               "problems": problems} for number, problems in sorted(by_line.items())]
    if not listed:
        headline = ("The one statement on the page has proof. The page can be built." if statements == 1
                    else f"All {statements} statements on the page have proof. The page can be built.")
    else:
        headline = (f"The page has {_count(statements, 'statement')}. {_count(len(listed), 'line')} cannot be "
                    f"shown yet because the proof is missing or broken.")
    return {"headline": headline, "lines": listed}
