"""Personal memory: what a person can see, correct and forget, also when something stops halfway."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT)]
from daily import lessons, memory, reflection, service  # noqa: E402
from graph import personal  # noqa: E402
from graph.personal import MemoryProblem  # noqa: E402
from kit import identity  # noqa: E402

SECRET = "Zebrafink"  # In every text that has to go.
MISSING = f"{SECRET}: missing historical constituent membership; constituent data is unavailable."
# One call in a process of its own. It ends without warning before the given step, counted over all of these functions.
CHILD = """
import json, os, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from daily import lessons, memory, reflection, service
from graph import personal
state, name, given, stop, wait = sys.argv[2], sys.argv[3], json.loads(sys.argv[4]), int(sys.argv[5]), sys.argv[6]
count = 0
def watched(call):
    def run(*args, **named):
        global count
        count += 1
        if count == stop:
            os._exit(9)
        return call(*args, **named)
    return run
if stop:
    for module, names in ((memory, ("erase_note", "_erase_copies", "save_note", "compact", "close_marks")), (reflection, ("forget", "_canonical_proposals", "close_marks")),
                          (lessons, ("forget_evidence",)), (personal, ("_wipe", "_write", "_place", "_unlink", "_move"))):
        for one in names:
            setattr(module, one, watched(getattr(module, one)))
if wait:
    opened = reflection._open
    def held(*args):
        Path(wait + ".ready").write_text("")
        while not Path(wait + ".go").exists():
            time.sleep(0.01)
        return opened(*args)
    reflection._open = held
call = {"review": reflection.review, "remember": service.remember}.get(name) or getattr(personal, name)
try:
    answer = {"done": call(state, **given)}
except personal.MemoryProblem as problem:
    answer = {"code": problem.code}
print(json.dumps(answer))
"""


class Case(unittest.TestCase):
    def setUp(self):
        held = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(held.cleanup)
        self.state, self.count = Path(held.name) / "state", 0
        self.state.mkdir()
        clean = {name: value for name, value in os.environ.items() if not name.startswith("JARVIS_")}
        patch = mock.patch.dict(os.environ, {**clean, identity.OWNER_ENV: "ana", identity.WORKSPACE_ENV: "lab", identity.CLIENT_ENV: "claude"}, clear=True)
        patch.start()
        self.addCleanup(patch.stop)

    @property
    def folder(self):
        return identity.personal(self.state)

    def op(self):
        self.count += 1
        return f"op-{self.count}"

    def do(self, name, *given, **named):
        return getattr(personal, name)(self.state, self.op(), *given, **named)

    def refused(self, code, call, *given, **named):
        with self.assertRaises(MemoryProblem) as found:
            call(*given, **named)
        self.assertEqual(found.exception.code, code)
        self.assertNotIn(SECRET, str(found.exception))

    def note(self, value, key="style", kind="preference", profile=None, operation=None):
        return memory.remember(self.state, operation_id=operation or self.op(), kind=kind, key=key, value=value, profile_id=profile)

    def only(self, **named):
        found = [item for item in personal.items(self.state) if all(item[key] == value for key, value in named.items())]
        self.assertEqual(len(found), 1, found)
        return found[0]

    def forget(self, item, operation=None):
        return personal.forget(self.state, operation or self.op(), item["item_id"], item["version"])

    def files_with(self, text=SECRET):
        """Files that hold the text in UTF-8, as JSON writes it, or in UTF-16."""
        forms = {form for word in {text, json.dumps(text)[1:-1]} for form in (word.encode(), word.encode("utf-16-le"), word.encode("utf-16-be"))}
        return sorted({path.name for path in self.state.rglob("*") if path.is_file() and any(form in path.read_bytes() for form in forms)})

    def run_child(self, name, given, stop=0, wait=""):
        return subprocess.Popen([sys.executable, "-B", "-c", CHILD, str(ROOT), str(self.state), name, json.dumps(given), str(stop), wait],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")

    def ended(self, child, code=0):
        out, err = child.communicate(timeout=120)
        self.assertEqual(child.returncode, code, err)
        return json.loads(out) if out else None

    def quoted(self):
        """A correction with two versions that is in briefings, reviews, a restored review, a lesson and a lesson decision."""
        self.note(f"{SECRET} first", "coverage", "correction", "one")
        service.daily(self.state, operation_id="morning")
        self.note(MISSING, "coverage", "correction", "one")
        self.note(MISSING.replace(SECRET, "Other"), "coverage", "correction", "two")
        service.daily(self.state, operation_id="noon")
        found = reflection.review(self.state, operation_id="r1")
        lesson = found["proposed_lessons"][0]["lesson_id"]
        reflection.restore(self.state, operation_id="r2", revision=1)
        lessons.review(self.state, operation_id="d", lesson_id=lesson, reviewer="Ana", decision="approve", note="Checked.")
        self.assertEqual(self.files_with(), ["daily.sqlite3", "reflection.sqlite3"])
        return next(item for item in personal.items(self.state) if item["about"] == ["idea:one"])

    def chat(self, **more):
        return {"id": f"{SECRET}-talk", "date": f"on {SECRET} day", "text": MISSING, **more}


class Corrected(Case):
    """A model corrects a preference with kind correction. The person has one wish then, not two."""

    def values(self):
        return [(note["kind"], note["key"], note["value"], note["profile_id"]) for note in memory.notes(self.state)]

    def test_a_correction_is_the_next_value_of_the_preference(self):
        self.note("vol points", "units")
        before = self.only(key="units")
        self.note("percent", "units", "correction", operation="fix")
        self.assertEqual(self.values(), [("preference", "units", "percent", None)])
        after = self.only(key="units")
        self.assertEqual((after["item_id"], after["value"], after["earlier"]), (before["item_id"], "percent", 1))
        self.assertEqual(self.note("percent", "units", "correction", operation="fix")["value"], "percent")  # A repeat is the same request.
        self.assertEqual(self.only(key="units"), after)
        for value, key in (("points", "units"), ("percent", "other")):
            with self.assertRaisesRegex(ValueError, "Conflicting operation ID"):
                self.note(value, key, "correction", operation="fix")

    def test_forgetting_leaves_neither_value(self):
        self.note(SECRET, "units")
        self.note(f"{SECRET} corrected", "units", "correction", operation="fix")
        service.daily(self.state, operation_id="morning")
        self.forget(self.only(key="units"))
        self.assertEqual((self.values(), self.files_with()), ([], []))
        self.refused("forgotten", self.note, f"{SECRET} corrected", "units", "correction", operation="fix")

    def test_only_the_same_key_and_idea(self):
        self.note("a", "units")
        self.note("b", "units", "correction", "one")
        self.note("c", "sizes", "correction")
        self.assertEqual(self.values(), [("preference", "units", "a", None), ("correction", "units", "b", "one"), ("correction", "sizes", "c", None)])

    def test_a_preference_goes_on_from_a_correction(self):
        self.note("b", "units", "correction")
        self.note("a", "units", operation="later")
        self.assertEqual(self.values(), [("correction", "units", "a", None)])
        self.assertEqual(self.note("a", "units", operation="later")["value"], "a")
        with self.assertRaisesRegex(ValueError, "Conflicting operation ID"):  # The other word is another request.
            self.note("a", "units", "correction", operation="later")
        self.forget(self.only(key="units"))
        self.note("c", "units")
        self.assertEqual(self.values(), [("preference", "units", "c", None)])

    def test_a_pair_from_an_earlier_version_goes_on_as_two(self):
        with mock.patch.object(memory, "_kind_there", lambda db, profile_id, kind, key: kind):
            self.note("b", "units", "correction")
            self.note("a", "units")
        self.note("c", "units", "correction")
        self.assertEqual(sorted(self.values()), [("correction", "units", "c", None), ("preference", "units", "a", None)])
        self.forget(self.only(kind="correction"))
        self.note("d", "units", "correction")
        self.assertEqual(self.values(), [("preference", "units", "d", None)])

    def test_what_was_said_as_a_correction_stays_known_as_one(self):
        def known():
            return [note["value"] for note in memory.corrections(self.state, memory.notes(self.state))]
        self.note("sector", "control", profile="one")
        self.assertEqual(known(), [])
        self.note("name", "control", "correction", "one")
        self.assertEqual(known(), ["name"])
        reviewed = reflection.review(self.state, operation_id="r")
        self.assertIn('"name"', json.dumps(reviewed))
        self.assertNotIn('"sector"', json.dumps(reviewed))
        self.note("industry", "control", profile="one")
        self.assertEqual(known(), [])  # A new wish, no correction.
        self.forget(self.only(key="control"))
        with closing(sqlite3.connect(self.folder / "daily.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM note_words").fetchone(), (0,))

    def test_a_confirmed_suggestion_corrects_too(self):
        self.note("vol points", "units")
        waiting = self.do("suggest", "correction", "units", "percent")["item"]
        self.assertEqual(self.values(), [("preference", "units", "vol points", None)])
        self.do("decide", waiting["item_id"], waiting["version"], "confirm")
        self.assertEqual(self.values(), [("preference", "units", "percent", None)])


class Modes(Case):
    def test_the_highest_mode_is_set_at_the_host_only(self):
        self.assertEqual(personal.settings(self.state), {"mode": "suggest", "highest_mode": "suggest"})
        self.refused("mode_too_high", self.do, "set_mode", "automatic")
        self.refused("mode_too_high", self.do, "set_mode", "automatic", highest="automatic")
        self.refused("invalid_request", self.do, "set_mode", "loud")
        self.assertEqual(self.do("set_mode", "manual")["settings"]["mode"], "manual")
        self.assertEqual(self.do("set_mode", "automatic", at_host=True, highest="automatic")["settings"], {"mode": "automatic", "highest_mode": "automatic"})
        self.assertEqual(self.do("set_mode", at_host=True, highest="manual")["settings"], {"mode": "manual", "highest_mode": "manual"})
        self.refused("mode_too_high", self.do, "set_mode", "suggest")
        self.assertEqual(self.do("set_mode", at_host=True, highest="automatic")["settings"]["mode"], "manual")

    def test_temporary_mode_saves_and_shows_nothing_personal(self):
        self.quoted()
        reflection.review(self.state, operation_id="r3", conversations=[self.chat()])
        self.note("paused", "priority", "priority", "one")
        self.do("suggest", "question", "why", SECRET)
        self.do("save_layout", "main", {})
        item = self.only(kind="question")
        self.do("set_mode", "temporary")
        for call in (lambda: self.note(SECRET), lambda: self.do("suggest", "question", "k", "v"), lambda: self.do("link", "idea:a", "idea:b", "related_to", by_model=False),
                     lambda: self.do("correct", item["item_id"], item["version"], "x"), lambda: self.do("decide", item["item_id"], item["version"], "confirm"),
                     lambda: self.do("decide", item["item_id"], item["version"], "dismiss"),
                     lambda: self.do("save_layout", "main", {}), lambda: reflection.review(self.state, operation_id="r4", conversations=[self.chat(id="new")])):
            self.refused("mode_refuses", call)
        self.assertEqual((personal.items(self.state), personal.layout(self.state, "main"), personal.layouts(self.state), personal.unreadable(self.state)), ([], None, [], []))
        shown = [service.preferences(self.state), memory.notes(self.state), service.daily(self.state, operation_id="noon"), service.daily(self.state, operation_id="night"),
                 reflection.get_reflection(self.state), reflection.review(self.state, operation_id="r5"), reflection.restore(self.state, operation_id="r6", revision=1),
                 lessons.list_lessons(self.state)]
        self.assertNotIn(SECRET, json.dumps(shown))
        self.assertEqual([note["value"] for note in shown[1]], ["paused"])
        for answer in (shown[0], shown[2], shown[4], shown[7][0]):
            self.assertIn("temporary mode", answer["personal_memory"])
        self.assertEqual(memory.paused_profile_ids(self.state), {"one"})  # A state of the agenda, not of the person.
        self.assertEqual(self.forget(item)["outcome"], "forgotten")
        self.do("set_mode", "manual")
        self.assertIn(SECRET, json.dumps(reflection.get_reflection(self.state, revision=1)))
        self.assertNotIn("personal_memory", service.daily(self.state, operation_id="noon"))
        changes = service.daily(self.state, operation_id="after")["changes"]
        self.assertEqual([one for one in changes if one["kind"] == "memory"], [])  # Nothing looks deleted or new.

    def test_manual_mode_takes_the_word_of_the_person_only(self):
        self.do("set_mode", "manual")
        self.refused("mode_refuses", self.do, "suggest", "question", "k", "v")
        self.refused("mode_refuses", self.do, "link", "idea:a", "idea:b", "related_to", by_model=True)
        self.note("kept")
        self.assertEqual(self.do("link", "idea:a", "idea:b", "related_to", by_model=False)["outcome"], "linked")

    def test_automatic_mode_saves_small_display_preferences_only(self):
        self.do("set_mode", "automatic", at_host=True, highest="automatic")
        found = self.do("suggest", "preference", "language", "German")
        self.assertEqual((found["outcome"], found["item"]["status"], found["item"]["said_by"], found["item"]["reported_by"]["client"]), ("saved", "active", "model", "claude"))
        self.assertEqual([note["value"] for note in memory.notes(self.state)], ["German"])
        for kind, key, value in (("preference", "units", "x" * 101), ("preference", "risk", "low"), ("correction", "units", "metric"), ("question", "units", "metric")):
            self.assertEqual(self.do("suggest", kind, key, value)["outcome"], "suggested")
        self.assertEqual(self.do("link", "idea:a", "idea:b", "related_to", by_model=True)["outcome"], "suggested")
        self.assertEqual([note["value"] for note in memory.notes(self.state)], ["German"])

    def test_a_model_never_replaces_a_value_of_the_person(self):
        self.do("set_mode", "automatic", at_host=True, highest="automatic")
        for value in ("German", "French"):  # Only its own.
            self.assertEqual(self.do("suggest", "preference", "language", value)["outcome"], "saved")
        self.note("Dutch", "language")
        waiting = self.do("suggest", "preference", "language", "Danish")
        self.assertEqual((waiting["outcome"], [note["value"] for note in memory.notes(self.state)]), ("suggested", ["Dutch"]))
        self.do("decide", waiting["item"]["item_id"], waiting["item"]["version"], "confirm")
        self.assertEqual(self.do("suggest", "preference", "language", "Latin")["outcome"], "suggested")
        self.assertEqual([note["value"] for note in memory.notes(self.state)], ["Danish"])

    def test_a_setting_that_cannot_be_read_hides_what_is_personal(self):
        self.note(SECRET)
        (self.folder / "memory.sqlite3").write_bytes(b"no database" * 1000)
        self.assertEqual((memory.notes(self.state), service.preferences(self.state)["preferences"]), ([], []))
        self.refused("storage_unavailable", self.note, "more")
        self.refused("storage_unavailable", personal.items, self.state)
        self.refused("storage_unavailable", self.do, "suggest", "question", "k", "v")

    def test_a_newer_file_is_left_alone(self):
        self.do("suggest", "question", "k", "v")
        with closing(sqlite3.connect(self.folder / "memory.sqlite3")) as db:
            db.execute("PRAGMA user_version=99")
        self.refused("storage_unavailable", personal.items, self.state)
        self.refused("storage_unavailable", self.do, "suggest", "question", "k", "v")

    def test_under_a_policy_it_is_switched_off(self):
        with mock.patch("kit.gate.configured", return_value=True):
            self.refused("mode_refuses", personal.items, self.state)


class Items(Case):
    def test_reading_an_empty_state_writes_nothing(self):
        self.assertEqual((personal.items(self.state), personal.settings(self.state)["mode"], personal.layout(self.state, "x")), ([], "suggest", None))
        self.assertEqual(list(self.state.rglob("*")), [])

    def test_a_note_keeps_its_id_and_gets_a_new_version(self):
        self.note("one")
        first = self.only()
        self.note("two")
        second = self.only()
        self.assertEqual((second["item_id"], second["value"], second["created_at"], second["said_by"]), (first["item_id"], "two", first["created_at"], "person"))
        self.assertNotEqual(first["version"], second["version"])
        self.assertEqual(personal.items(self.state), [second])
        for call in (lambda: self.do("correct", first["item_id"], first["version"], "x"), lambda: self.forget(first)):
            self.refused("changed", call)
        done = self.do("correct", second["item_id"], second["version"], "three", at_host=True)
        self.assertEqual((done["item"]["value"], done["item"]["confirmed_at_host"], memory.notes(self.state)[0]["value"]), ("three", True, "three"))

    def test_a_suggestion_waits_for_the_person(self):
        value = {"kind": "excerpt", "key": "carry", "value": "text", "about": ["idea:a"], "source": {"chat": "Monday", "date": "2026-12-01"}}
        done = personal.suggest(self.state, "s", **value)
        item = done["item"]
        self.assertEqual({name: item[name] for name in (*value, "status", "said_by")}, {**value, "status": "suggested", "said_by": "model"})
        again = personal.suggest(self.state, "s", **value)
        self.assertEqual((again["item"], again["replayed"], done["replayed"]), (item, True, False))
        self.refused("operation_conflict", personal.suggest, self.state, "s", **{**value, "value": "other"})
        self.assertEqual((personal.items(self.state, status="active"), len(personal.items(self.state, status="suggested"))), ([], 1))
        item = self.do("correct", item["item_id"], item["version"], "better")["item"]
        self.assertEqual((item["status"], item["value"]), ("suggested", "better"))
        kept = self.do("decide", item["item_id"], item["version"], "confirm")["item"]
        self.assertEqual((kept["status"], kept["confirmed_at_host"]), ("active", False))
        self.refused("changed", self.do, "decide", item["item_id"], item["version"], "dismiss")
        self.refused("invalid_request", self.do, "decide", kept["item_id"], kept["version"], "confirm")

    def test_a_confirmed_preference_becomes_a_note(self):
        self.note("long", "tone")
        item = personal.suggest(self.state, "s", "preference", "tone", "short")["item"]
        self.assertEqual([note["value"] for note in memory.notes(self.state)], ["long"])
        done = personal.decide(self.state, "d", item["item_id"], item["version"], "confirm")
        self.assertEqual([note["value"] for note in memory.notes(self.state)], ["short"])
        self.assertEqual((self.only(), done["outcome"]), (done["item"], "confirmed"))
        self.assertEqual(personal.decide(self.state, "d", item["item_id"], item["version"], "confirm"), {**done, "replayed": True})
        self.assertEqual(personal.suggest(self.state, "s", "preference", "tone", "short")["item"], done["item"])
        self.forget(done["item"])
        for call in (lambda: personal.suggest(self.state, "s", "preference", "tone", "short"), lambda: personal.decide(self.state, "d", item["item_id"], item["version"], "confirm")):
            self.refused("forgotten", call)

    def test_a_dismissed_suggestion_is_erased(self):
        item = personal.suggest(self.state, "s", "question", "", SECRET)["item"]
        done = personal.decide(self.state, "d", item["item_id"], item["version"], "dismiss")
        self.assertEqual(done, {"item": None, "outcome": "dismissed", "replayed": False})
        self.assertEqual(personal.decide(self.state, "d", item["item_id"], item["version"], "dismiss"), {**done, "replayed": True})
        self.assertEqual((personal.items(self.state), self.files_with()), ([], []))
        self.refused("forgotten", personal.suggest, self.state, "s", "question", "", SECRET)

    def test_wrong_requests(self):
        for given in (("rumour", "k", "v"), ("question", "k", " "), ("question", "k", "x" * 1001), ("question", "k", "a\x00b"), ("question", "k", "\ud800"), ("excerpt", "k", "v"),
                      ("preference", "", "v"), ("priority", "priority", "high"), ("priority", "priority", "huge")):
            self.refused("invalid_request", self.do, "suggest", *given)
        source = {"chat": "c", "date": "2026-12-01"}
        for more in ({"about": ["nonsense"]}, {"about": ["study:my own words"]}, {"about": ["study:Zebrafink"]}, {"about": ["idea:Zebrafink"]}, {"about": ["edge:" + "0" * 32]}, {"about": [f"idea:{n}" for n in range(11)]}, {"source": {"chat": "c", "date": "soon"}}, {"source": {"chat": "c"}}):
            self.refused("invalid_request", self.do, "suggest", "question", "k", "v", **more)
        known = ["forgotten:" + "0" * 32, "experiment:" + "0" * 32 + "/12", "dataset:synthetic-daily.v1", "idea:range-gap"]
        self.assertEqual(self.do("suggest", "question", "k", "v", about=known)["item"]["about"], known)
        self.assertEqual(len(self.do("suggest", "excerpt", "k", "x" * 4000, source=source)["item"]["value"]), 4000)
        self.refused("invalid_request", self.do, "suggest", "summary", "k", "x" * 4001, source=source)
        for given in (("idea:a", "idea:a", "related_to"), ("idea:a", "b", "related_to"), ("idea:a", "idea:b", "tested_by")):
            self.refused("invalid_request", self.do, "link", *given, by_model=False)
        self.refused("unknown_item", self.do, "forget", "memory:" + "0" * 32, "v")
        self.refused("invalid_request", personal.forget, self.state, " ", "memory:x", "v")

    def test_an_operation_id_counts_across_both_databases(self):
        self.note("one", operation="a")
        self.refused("operation_conflict", personal.suggest, self.state, "a", "question", "k", "v")
        item = self.only()
        personal.correct(self.state, "b", item["item_id"], item["version"], "two")
        self.assertTrue(personal.correct(self.state, "b", item["item_id"], item["version"], "two")["replayed"])
        self.refused("operation_conflict", personal.correct, self.state, "b", item["item_id"], item["version"], "three")
        self.refused("operation_conflict", personal.link, self.state, "b", "idea:a", "idea:b", "related_to", by_model=False)

    def test_a_used_operation_id_is_known(self):
        self.assertEqual((personal.mode(self.state), personal.known(self.state, "a")), ("suggest", False))
        self.note("one", operation="a")
        personal.link(self.state, "b", "idea:a", "idea:b", "related_to", by_model=False)
        for item in personal.items(self.state):
            self.forget(item, "f" + item["kind"])
        self.assertEqual([personal.known(self.state, name) for name in ("a", "b", "flink", "c")], [True, True, True, False])
        self.refused("invalid_request", personal.known, self.state, "")

    def test_spaces_around_an_operation_id_do_not_count(self):
        for name, given in (("suggest", ("question", "k", "v")), ("save_layout", ("main", {}))):
            getattr(personal, name)(self.state, name, *given)
            self.assertTrue(getattr(personal, name)(self.state, f" {name} ", *given)["replayed"])
        item = self.only()
        personal.decide(self.state, " d", item["item_id"], item["version"], "confirm")
        self.assertTrue(personal.decide(self.state, "d\n", item["item_id"], item["version"], "confirm")["replayed"])
        self.note(SECRET, operation="n")
        self.assertEqual(self.note(SECRET, operation=" n ")["seq"], 1)
        with closing(sqlite3.connect(self.folder / "daily.sqlite3")) as db, db:
            db.execute("UPDATE notes SET operation_id=' n '")  # As an earlier version kept it.
        self.assertEqual(self.note(SECRET, operation="n")["seq"], 1)
        self.forget(self.only(kind="preference"))
        for operation in ("n", " n", " n "):
            self.refused("forgotten", self.note, SECRET, operation=operation)
            self.assertTrue(personal.known(self.state, operation))

    def test_whose_words_they_are(self):
        self.do("set_mode", "automatic", at_host=True, highest="automatic")
        source = {"chat": "c", "date": "2026-12-01"}
        said = [self.do("suggest", "question", "", "mine", said_by="person"), self.do("suggest", "excerpt", "", "mine", said_by="person", source=source)]
        self.assertEqual([(one["outcome"], one["item"]["status"]) for one in said], [("saved", "active")] * 2)
        own = self.do("suggest", "preference", "units", "metric")["item"]
        waiting = [self.do("suggest", kind, "x", "theirs", source=source)["item"] for kind in ("summary", "correction")] + [self.do("link", "idea:a", "idea:b", "related_to", by_model=True)["item"]]
        kept = [self.do("decide", item["item_id"], item["version"], "confirm")["item"] for item in waiting]

        def words(items):
            return {(item["said_by"], item["confirmed_by_person"], item["status"]) for item in items}
        self.assertEqual([words([one["item"] for one in said]), words(kept), words([own]), words(waiting)],
                         [{("person", False, "active")}, {("model", True, "active")}, {("model", False, "active")}, {("model", False, "suggested")}])
        self.assertFalse(any(item["confirmed_at_host"] for item in personal.items(self.state)))
        for kind in ("summary", "preference", "correction", "priority"):
            self.refused("invalid_request", self.do, "suggest", kind, "k", "v", said_by="person", source=source)
        self.refused("invalid_request", self.do, "suggest", "question", "k", "v", said_by="nobody")
        self.do("set_mode", "manual")
        self.assertEqual(self.do("suggest", "question", "", "again", said_by="person")["outcome"], "saved")
        self.do("set_mode", "temporary")
        self.refused("mode_refuses", self.do, "suggest", "question", "", "no", said_by="person")

    def test_items_come_in_pages(self):
        for number in range(5):
            self.do("suggest", "question", "", f"q{number}")
        whole, seen = [item["item_id"] for item in personal.items(self.state)], []
        while page := personal.items(self.state, limit=2, before=seen[-1] if seen else None):
            self.assertLessEqual(len(page), 2)
            seen += [item["item_id"] for item in page]
        self.assertEqual((seen, len(seen)), (whole, 5))
        self.refused("unknown_item", personal.items, self.state, before="memory:" + "0" * 32)
        for limit in (0, 201, "2", True):
            self.refused("invalid_request", personal.items, self.state, limit=limit)

    def test_there_is_a_limit(self):
        with mock.patch.object(personal, "MOST_WAITING", 1):
            self.do("suggest", "question", "k", "v")
            self.refused("too_many", self.do, "suggest", "question", "k", "w")
            self.do("link", "idea:a", "idea:b", "related_to", by_model=False)

    def test_a_layout_loses_what_is_forgotten(self):
        item = self.do("suggest", "question", "k", SECRET)["item"]
        place = {"x": 1, "y": 2.5, "pinned": True}
        self.do("save_layout", "main", {"positions": {item["item_id"]: place, "idea:a": place}})
        self.forget(item)
        self.assertEqual(personal.layout(self.state, "main"), {"positions": {"idea:a": place}})
        self.assertEqual((self.files_with(), self.files_with(item["item_id"])), ([], []))

    def test_a_layout_has_no_room_for_text(self):
        place, layout = {"x": 1, "y": 2}, {"positions": {"study:" + "0" * 32: {"x": 1, "y": -2.5, "pinned": True}}, "view": {"x": 0, "y": 0, "zoom": 1.5},
                                            "filters": {"kinds": ["idea"], "states": ["current"], "evidence": ["none"], "since": "2026-01-01", "until": "2026-12-24"}}
        self.do("save_layout", "main", layout)
        self.do("save_layout", "a-2", {"positions": {"idea:a": place}, "filters": {"kinds": None}})
        self.assertEqual((personal.layouts(self.state), personal.layout(self.state, "main")), (["a-2", "main"], layout))
        self.assertEqual(personal.layout(self.state, "a-2"), {"positions": {"idea:a": {**place, "pinned": False}}, "filters": {}})
        for wrong in ([], {"labels": []}, {"filters": {"market": ["equities"]}}, {"filters": {"text": SECRET}}, {"filters": {"kinds": [SECRET]}}, {"filters": {"since": SECRET}}, {"filters": []},
                      {"positions": {SECRET: place}}, {"positions": {f"idea:{SECRET}": place}}, {"positions": {"idea:a": {**place, "label": SECRET}}}, {"positions": {"idea:a": {"x": 1}}},
                      {"positions": {"idea:a": {"x": float("nan"), "y": 1}}}, {"positions": {"idea:a": {"x": SECRET, "y": 1}}}, {"positions": {"idea:a": {**place, "pinned": SECRET}}},
                      {"positions": {f"idea:a{number}": place for number in range(1001)}}, {"view": {"x": 0, "y": 0, "zoom": float("inf")}}, {"view": {"x": 0, "y": 0, "zoom": 10 ** 400}}, {"view": {"x": -1.1e9, "y": 0, "zoom": 1}}, {"view": {"x": 0, "y": 0}}):
            self.refused("invalid_request", self.do, "save_layout", "main", wrong)
        for name in ("", "Main", "a b", "x" * 41, SECRET, None, "a\n"):
            self.refused("invalid_request", self.do, "save_layout", name, {})
        self.assertEqual(self.files_with(), [])
        self.assertEqual(personal.delete_layout(self.state, "gone", "main"), {"item": None, "outcome": "deleted", "replayed": False})
        self.assertTrue(personal.delete_layout(self.state, "gone", "main")["replayed"])
        self.assertEqual((personal.layouts(self.state), personal.layout(self.state, "main")), (["a-2"], None))
        self.refused("unknown_item", self.do, "delete_layout", "main")
        self.do("set_mode", "temporary")
        self.do("delete_layout", "a-2")
        self.do("set_mode", "manual")
        self.assertEqual(personal.layouts(self.state), [])

    def test_a_confirmed_suggestion_keeps_its_place(self):
        item, place = self.do("suggest", "preference", "tone", "calm")["item"], {"x": 1, "y": 2, "pinned": True}
        self.do("save_layout", "main", {"positions": {item["item_id"]: place}})
        note = self.do("decide", item["item_id"], item["version"], "confirm")["item"]
        self.assertEqual(personal.layout(self.state, "main"), {"positions": {note["item_id"]: place}})

    def test_earlier_texts_stay_until_the_item_is_forgotten(self):
        self.note("n0")
        for start in (self.only(), self.do("suggest", "question", "k", "n0")["item"], self.do("link", "idea:a", "idea:b", "related_to", "n0", by_model=True)["item"]):
            item = start
            self.assertEqual((item["earlier"], personal.earlier(self.state, item["item_id"])), (0, []))
            for number in (1, 2):
                item = self.do("correct", item["item_id"], item["version"], f"n{number}{SECRET}")["item"]
            found = personal.earlier(self.state, item["item_id"])
            self.assertEqual((item["earlier"], [one["value"] for one in found]), (2, ["n0", f"n1{SECRET}"]))
            self.assertEqual((found[0]["at"], found[0]["said_by"], found[1]["said_by"]), (start["created_at"], start["said_by"], "person"))
            self.assertNotEqual(self.files_with(), [])
            self.forget(item)
            self.assertEqual(self.files_with(), [])
            self.refused("unknown_item", personal.earlier, self.state, item["item_id"])

    def test_a_damaged_file_blocks_only_what_it_holds(self):
        self.note("kept")
        reflection.review(self.state, operation_id="r", conversations=[{"id": "c", "date": "2026-12-01", "text": "talk"}])
        self.do("suggest", "question", "k", "why")
        note, talk = self.only(kind="preference"), self.only(kind="conversation")
        for name, kinds, item in (("daily.sqlite3", {"conversation", "question"}, note), ("reflection.sqlite3", {"preference", "question"}, talk)):
            path = self.folder / name
            good = path.read_bytes()
            path.write_bytes(b"no database" * 1000)
            self.assertEqual({one["kind"] for one in personal.items(self.state)}, kinds)
            self.assertEqual([name in line for line in personal.unreadable(self.state)], [True])
            self.refused("storage_unavailable", self.forget, item)
            self.refused("storage_unavailable", personal.earlier, self.state, item["item_id"])
            other = self.do("suggest", "question", "other", SECRET)["item"] if name != "daily.sqlite3" else self.do("link", "idea:a", "idea:b", "related_to", SECRET, by_model=False)["item"]
            self.assertEqual((self.forget(other)["outcome"], self.files_with()), ("forgotten", []))
            path.write_bytes(good)
            self.assertEqual((len(personal.items(self.state)), personal.unreadable(self.state)), (3, []))

    def test_a_folder_in_place_of_a_file_is_named(self):
        for name in identity.PERSONAL:
            with self.subTest(name=name):
                self.note(SECRET, "k")
                self.do("set_mode", "suggest")
                item, path, aside = self.only(), self.folder / name, self.folder / "aside"
                if path.exists():
                    path.rename(aside)
                path.mkdir()
                self.assertEqual([name in line for line in personal.unreadable(self.state)], [True])
                self.refused("storage_unavailable", self.forget, item)
                if name == "reflection.sqlite3":  # Not called unknown, because nobody can tell.
                    self.refused("storage_unavailable", personal.earlier, self.state, "review:" + "0" * 32)
                path.rmdir()
                if aside.exists():
                    aside.rename(path)
                for left in personal.items(self.state):
                    self.forget(left)
                self.assertEqual((personal.unreadable(self.state), self.files_with()), ([], []))

    def test_a_summary_stays_the_words_of_a_model(self):
        source = {"chat": "c", "date": "2026-12-01"}
        item = self.do("suggest", "summary", "k", "a", source=source)["item"]

        def words(item):
            return item["said_by"], item["status"], item["confirmed_by_person"], item["confirmed_at_host"]
        item = self.do("correct", item["item_id"], item["version"], "b", at_host=True)["item"]
        self.assertEqual(words(item), ("model", "suggested", False, False))
        item = self.do("decide", item["item_id"], item["version"], "confirm")["item"]
        for at_host in (False, True):
            item = self.do("correct", item["item_id"], item["version"], "c", at_host=at_host)["item"]
            self.assertEqual(words(item), ("model", "active", True, at_host))
        self.assertEqual({one["said_by"] for one in personal.earlier(self.state, item["item_id"])}, {"model"})

    def test_a_correction_moves_nothing(self):
        self.note("n")
        for number in range(3):
            time.sleep(0.002)
            self.do("suggest", "question", "", f"q{number}")
        order = [item["item_id"] for item in personal.items(self.state)]
        self.assertEqual(self.only(value="n")["item_id"], order[-1])
        for name in order[1:]:
            item = self.only(item_id=name)
            self.do("correct", name, item["version"], "new")
            self.assertEqual([one["item_id"] for one in personal.items(self.state)], order)
        self.assertEqual([one["item_id"] for one in personal.items(self.state, before=order[1])], order[2:])

    def test_a_layout_keeps_places_of_nodes_that_exist_only(self):
        place = {"x": 1, "y": 2, "pinned": False}
        value = {"positions": {"idea:a": place, "idea:my-secret": place}}
        personal.save_layout(self.state, "y", "main", value, exists={"idea:a"})
        self.assertEqual(personal.layout(self.state, "main"), {"positions": {"idea:a": place}})
        self.assertTrue(personal.save_layout(self.state, "y", "main", value, exists=set())["replayed"])
        self.assertEqual(self.files_with("my-secret"), [])

    def test_an_operation_id_is_looked_up_without_reading_briefings(self):
        memory.save_briefing(self.state, operation_id="b", items=[], notes=[])
        with closing(sqlite3.connect(self.folder / "daily.sqlite3")) as db:
            db.execute("UPDATE briefings SET operation_id=' b '")
            ran = []
            db.set_trace_callback(ran.append)
            self.assertIsNone(memory._find_briefing(db, "new"))
            self.assertFalse([query for query in ran if "items" in query and "WHERE" not in query])
            self.assertEqual(memory._find_briefing(db, "b")["operation_id"], " b ")

    def test_an_empty_memory_file_is_a_new_one(self):
        path = self.folder / "memory.sqlite3"
        self.folder.mkdir(parents=True)
        path.write_bytes(b"")
        self.assertEqual((personal.items(self.state), personal.settings(self.state)["mode"], personal.unreadable(self.state)), ([], "suggest", []))
        self.do("suggest", "question", "k", "v")
        path.unlink()
        path.mkdir()
        self.refused("storage_unavailable", personal.items, self.state)
        self.refused("storage_unavailable", self.do, "suggest", "question", "k", "v")

    def test_two_people_see_their_own(self):
        self.note("ana")
        item = self.only()
        with mock.patch.dict(os.environ, {identity.OWNER_ENV: "ben"}):
            self.assertEqual(personal.items(self.state), [])
            self.refused("unknown_item", self.forget, item)

    def test_the_import_takes_the_memory_along_and_respects_a_decision(self):
        named = {name: os.environ.pop(name) for name in (identity.OWNER_ENV, identity.WORKSPACE_ENV)}
        self.do("suggest", "question", "k", "old")
        os.environ.update(named)
        self.assertEqual(identity.left_behind(self.state), ["memory.sqlite3"])
        identity.adopt(self.state)
        self.assertEqual(self.only()["value"], "old")
        os.environ[identity.OWNER_ENV] = "ben"
        self.do("set_mode", "manual")
        self.assertEqual(identity.left_behind(self.state), [])


class Forgetting(Case):
    def test_a_note_goes_from_every_place(self):
        item = self.quoted()
        with closing(sqlite3.connect(self.folder / "lesson_decisions.sqlite3")) as db:
            digests = {json.loads(row[0])["proposal_sha256"] for row in db.execute("SELECT payload FROM events")}
        done = self.forget(item)
        self.assertEqual((done["item"], done["outcome"], self.files_with()), (None, "forgotten", []))
        self.assertTrue(any("import-notes" in line for line in done["not_reached"]))
        # These would confirm a guess of the text, the key or the version.
        self.assertEqual([self.files_with(text) for text in (*digests, item["version"], item["item_id"][5:])], [[]] * (len(digests) + 2))
        self.assertEqual([note["profile_id"] for note in memory.notes(self.state)], ["two"])
        self.assertEqual([[note["profile_id"] for note in memory.by_operation(self.state, name)["notes"]] for name in ("morning", "noon")], [[], ["two"]])
        for revision in (1, 2):
            found = reflection.get_reflection(self.state, revision=revision)
            self.assertEqual({source["value"] for source in found["corrections"]}, {"[forgotten]", MISSING.replace(SECRET, "Other")})
        # The rest goes on working, and nothing comes back.
        self.assertEqual([one["status"] for one in lessons.list_lessons(self.state)], ["approved"])
        reflection.review(self.state, operation_id="r3")
        reflection.review(self.state, operation_id="r1")
        service.daily(self.state, operation_id="night")
        self.assertEqual(self.files_with(), [])

    def test_the_request_that_made_it_does_not_bring_it_back(self):
        self.note(SECRET, operation="a")
        item = self.only()
        self.forget(item, "f")
        self.refused("forgotten", self.note, SECRET, operation="a")
        again = self.forget(item, "f")
        self.assertEqual((again["outcome"], again["replayed"]), ("forgotten", True))
        self.refused("operation_conflict", personal.forget, self.state, "f", item["item_id"], "other")
        self.refused("unknown_item", self.forget, item)
        self.assertEqual(self.files_with(), [])
        self.note("new value")  # A new request is a new wish, and an old version does not reach it.
        self.refused("changed", self.forget, item)
        self.assertTrue(self.forget(item, "f")["replayed"])
        self.assertEqual(self.only()["value"], "new value")

    def test_a_conversation_goes_from_every_review(self):
        other = {"id": "other", "date": "2026-12-01", "text": MISSING.replace(SECRET, "Other")}
        reflection.review(self.state, operation_id="r1", conversations=[self.chat(), other])
        reflection.review(self.state, operation_id="r2", conversations=[self.chat()])
        reflection.restore(self.state, operation_id="r3", revision=1)
        with closing(sqlite3.connect(self.folder / "reflection.sqlite3")) as db:
            signatures = [row[0] for row in db.execute("SELECT signature FROM revisions WHERE revision<3")]
        item = next(item for item in personal.items(self.state) if item["value"] == MISSING)
        self.assertEqual((item["kind"], item["status"], item["item_id"][:7]), ("conversation", "active", "review:"))
        self.refused("invalid_request", self.do, "correct", item["item_id"], item["version"], "x")
        self.forget(item)
        self.assertEqual((self.files_with(), [self.files_with(one) for one in signatures]), ([], [[], []]))
        reflection.review(self.state, operation_id="r1", conversations=[self.chat(), other])
        reflection.review(self.state, operation_id="r2", conversations=[self.chat()])
        self.assertEqual((self.files_with(), [one["key"] for one in personal.items(self.state)]), ([], ["other"]))
        self.assertRaises(ValueError, reflection.review, self.state, operation_id="r1")
        self.refused("unknown_item", self.forget, item)
        found = reflection.review(self.state, operation_id="r4", conversations=[self.chat()])  # A new instruction.
        self.assertEqual((len(found["new_source_ids"]), len(personal.items(self.state))), (1, 2))
        self.forget(self.only(value=MISSING))
        self.assertEqual(self.files_with(), [])

    def test_priorities_go_from_briefings_too(self):
        self.note("high", "priority", "priority", "one")
        found = {"profile_id": "one", "priority": "high"}
        memory.save_briefing(self.state, operation_id="b", items=[found, {"profile_id": "two", "priority": "high"}], notes=memory.notes(self.state))
        self.forget(self.only())
        saved = memory.by_operation(self.state, "b")
        self.assertEqual(([item["priority"] for item in saved["items"]], saved["notes"]), (["normal", "high"], []))

    def test_the_id_of_a_forgotten_note_goes_from_everything_that_named_it(self):
        self.do("set_mode", "automatic", at_host=True, highest="automatic")
        self.note("x", "tone")
        note = self.only()
        old = note["item_id"]
        calls = [("link", "l1", {"start": old, "end": "idea:a", "relation": "may_explain", "by_model": False}), ("link", "l2", {"start": "idea:b", "end": old, "relation": "related_to", "by_model": True}),
                 ("suggest", "s1", {"kind": "question", "key": "k", "value": "why", "about": [old, "idea:a"]}), ("suggest", "s2", {"kind": "preference", "key": "units", "value": "metric", "about": [old]}),
                 ("suggest", "s3", {"kind": "correction", "key": "c", "value": "v", "about": [old]})]
        first = {name: getattr(personal, call)(self.state, name, **given)["item"] for call, name, given in calls}
        self.do("decide", first["s3"]["item_id"], first["s3"]["version"], "confirm")
        place = {"x": 1, "y": 2, "pinned": False}
        personal.save_layout(self.state, "w", "main", {"positions": {old: place, "idea:a": place}})
        with closing(sqlite3.connect(self.folder / "memory.sqlite3")) as db, closing(sqlite3.connect(self.folder / "daily.sqlite3")) as notes:
            digests = [row[0] for row in db.execute("SELECT request_sha256 FROM operations WHERE action IN ('link', 'suggest', 'layout')")]
            digests += [row[0] for row in notes.execute("SELECT request FROM note_marks WHERE about IS NOT NULL AND said_by='model' AND confirmed=0")]
        self.assertEqual(len(digests), 6)
        self.assertNotEqual(self.files_with(old[5:]), [])
        self.forget(note)
        self.assertEqual((self.files_with(old[5:]), [self.files_with(text) for text in digests]), ([], [[]] * 6))
        found = {item["item_id"]: item for item in personal.items(self.state)}
        self.assertEqual(len(found), 5)
        left, right = found[first["l1"]["item_id"]], found[first["l2"]["item_id"]]
        random = [left["start"], right["end"], *(name for item in found.values() for name in item["about"] if name != "idea:a")]
        self.assertEqual((left["end"], right["start"], len(set(random))), ("idea:a", "idea:b", 5))  # No two can be compared.
        for name in random:
            self.assertRegex(name, "^forgotten:[0-9a-f]{32}$")
        self.assertEqual(personal.layout(self.state, "main"), {"positions": {"idea:a": place}})
        # A repeated request gets its first answer, another one does not, and the old ID does not come back.
        for call, name, given in calls:
            self.assertTrue(getattr(personal, call)(self.state, name, **given)["replayed"])
        self.refused("operation_conflict", personal.suggest, self.state, "l1", "question", "k", "v")
        self.refused("unknown_item", self.do, "link", old, "idea:a", "related_to", by_model=False)
        self.refused("unknown_item", self.do, "suggest", "question", "k", "v", about=[old])
        self.do("save_layout", "late", {"positions": {old: place}})
        self.assertEqual(self.files_with(old[5:]), [])

    def test_other_items_with_the_same_text_are_named(self):
        self.note(SECRET)
        other = self.do("suggest", "question", "k", f"Is it {SECRET}?")["item"]
        self.assertEqual(self.forget(self.only(kind="preference"))["also_in"], [other["item_id"]])

    def test_old_rows_leave_nothing_in_unused_parts_of_the_file(self):
        # Written without secure_delete and without the tables of this version, as an earlier Jarvis does.
        self.folder.mkdir(parents=True)
        with closing(sqlite3.connect(self.folder / "daily.sqlite3")) as db, db:
            db.execute(memory._NOTES)
            db.execute(memory._BRIEFINGS)
            for number in range(200):
                db.execute("INSERT INTO notes(operation_id, profile_id, kind, key, value, created) VALUES (?,?,?,?,?,?)",
                           (f"o{number}", None, "preference", f"k{number % 3}", f"{SECRET} {number} " + "x" * (number * 7 % 900), f"2026-01-01T00:00:{number % 60:02}"))
            db.execute("DELETE FROM notes WHERE seq % 5 = 0")
        for item in personal.items(self.state):
            self.assertEqual(item["said_by"], "person")
            self.forget(item)
        self.assertEqual((personal.items(self.state), self.files_with()), ([], []))
        self.refused("forgotten", self.note, SECRET, "k1", operation="o1")

    def test_a_write_ahead_log_does_not_keep_the_text(self):
        self.note(SECRET)
        holder = sqlite3.connect(self.folder / "daily.sqlite3")
        self.addCleanup(holder.close)
        holder.execute("PRAGMA journal_mode=WAL")  # As long as it is open, the log stays.
        holder.execute("SELECT count(*) FROM notes").fetchone()
        self.note(f"{SECRET} again")
        self.assertIn("daily.sqlite3-wal", self.files_with())
        self.forget(self.only())
        self.assertEqual(self.files_with(), [])

    def test_a_failure_is_no_success(self):
        item = self.quoted()
        path = self.folder / "reflection.sqlite3"
        good = path.read_bytes()
        with mock.patch.object(reflection, "conversation_items", return_value=[]):  # It broke after the item was read.
            path.write_bytes(b"no database" * 1000)
            self.refused("storage_unavailable", self.forget, item, "f")
            self.refused("storage_unavailable", self.forget, item, "f")
            self.assertNotIn(item["item_id"], [one["item_id"] for one in personal.items(self.state)])
        path.write_bytes(good)
        self.assertEqual(self.files_with(), ["reflection.sqlite3"])
        personal.items(self.state)  # Any call finishes it.
        self.assertEqual(self.files_with(), [])
        self.assertTrue(self.forget(item, "f")["replayed"])

    def test_an_unfinished_forgetting_hides_it_from_the_older_tools(self):
        item = self.quoted()
        self.note("high", "priority", "priority", "one")
        with mock.patch.object(memory, "erase_note", side_effect=sqlite3.OperationalError("database is locked")):
            with self.assertRaises(MemoryProblem) as found:
                self.forget(item, "f")
            self.assertIn("daily.sqlite3", str(found.exception))
            self.assertIn("next call tries again", str(found.exception))
            self.assertNotEqual(self.files_with(), [])
            shown = [service.preferences(self.state), service.daily(self.state, operation_id="noon"), service.daily(self.state, operation_id="new"), reflection.get_reflection(self.state),
                     lessons.list_lessons(self.state), personal.items(self.state)]
            self.assertNotIn(SECRET, json.dumps(shown))
            self.assertEqual([note["kind"] for note in shown[0]["preferences"]], ["priority"])
            for line in (shown[0]["personal_memory"], shown[1]["personal_memory"], shown[3]["personal_memory"], shown[4][0]["personal_memory"], *personal.unreadable(self.state)):
                self.assertIn("still be in daily.sqlite3", line)
            self.refused("storage_unavailable", self.note, "new", "coverage", "correction", "one")
        self.assertNotIn("personal_memory", service.preferences(self.state))
        self.assertEqual((self.files_with(), personal.unreadable(self.state)), ([], []))
        self.assertTrue(self.forget(item, "f")["replayed"])

    def test_a_text_that_an_earlier_version_saved_again_can_be_forgotten_again(self):
        def older(operation):
            with closing(sqlite3.connect(self.folder / "daily.sqlite3")) as db, db:
                db.execute("INSERT INTO notes(operation_id, profile_id, kind, key, value, created) VALUES (?, NULL, 'correction', 'style', ?, '2026-12-24')", (operation, MISSING))
        self.note(MISSING, kind="correction", operation="a")
        self.forget(self.only())
        for _ in range(2):
            for operation in ("a", " a"):
                older(operation)
            reflection.review(self.state, operation_id=self.op())
            item = self.only(kind="correction")
            self.assertEqual((item["value"], item["earlier"]), (MISSING, 1))
            self.assertEqual((self.forget(item)["outcome"], self.files_with()), ("forgotten", []))
            self.refused("forgotten", self.note, SECRET, operation="a")

    def test_temporary_mode_hides_who_reviewed_a_lesson(self):
        self.quoted()
        lesson = lessons.list_lessons(self.state)[0]
        self.assertIn("Checked.", json.dumps(lesson))
        self.do("set_mode", "temporary")
        shown = json.dumps(lessons.list_lessons(self.state))
        for text in (SECRET, "Checked.", '"Ana"', lesson["proposal_sha256"]):
            self.assertNotIn(text, shown)
        self.assertEqual(lessons.list_lessons(self.state)[0]["status"], "approved")

    def test_a_reviewed_conversation_counts_for_the_import(self):
        self.assertFalse(identity._decided(self.folder))
        reflection.review(self.state, operation_id="r0")
        self.assertFalse(identity._decided(self.folder))
        reflection.review(self.state, operation_id="r1", conversations=[{"id": "c", "date": "2026-12-01", "text": "talk"}])
        self.assertTrue(identity._decided(self.folder))
        self.forget(self.only())
        self.assertTrue(identity._decided(self.folder))

    def test_a_file_that_cannot_be_compacted_is_a_failure(self):
        self.note(SECRET)
        item = self.do("suggest", "question", "k", SECRET)["item"]
        with mock.patch.object(memory, "compact", side_effect=sqlite3.OperationalError("database is locked")):
            self.refused("storage_unavailable", self.forget, item, "f")
            self.assertEqual([one["kind"] for one in personal.items(self.state)], ["preference"])
        self.assertEqual(self.forget(item, "f")["outcome"], "forgotten")

    def test_a_value_saved_in_between_is_not_erased(self):
        self.note("seen")
        item, erase = self.only(), memory.erase_note

        def late(*given):  # An earlier version does not know that the note is on its way out.
            with closing(sqlite3.connect(self.folder / "daily.sqlite3")) as db, db:
                db.execute("INSERT OR IGNORE INTO notes(operation_id, profile_id, kind, key, value, created) VALUES ('late', NULL, 'preference', 'style', 'not seen', '2026-12-24')")
            return erase(*given)
        with mock.patch.object(memory, "erase_note", late):
            self.refused("changed", self.forget, item, "f")
        self.assertEqual(self.only()["value"], "not seen")
        self.refused("changed", self.forget, item, "f")


class Stopping(Case):
    """Real processes that end without warning, or work at the same time."""

    def stop_everywhere(self, prepare, name, given, check):
        first = self.state
        for stop in range(1, 60):
            self.state = first.with_name(f"state-{stop}")
            self.state.mkdir()
            prepared = prepare()
            child = self.run_child(name, given(prepared), stop)
            _, err = child.communicate(timeout=120)
            if child.returncode == 0:
                self.assertGreater(stop, 4)
                return
            self.assertEqual(child.returncode, 9, err)
            with self.subTest(stop=stop):
                check(prepared, given(prepared))
        self.fail("The call never came to its end.")

    def test_taking_an_id_out_survives_a_stop_at_every_step(self):
        def prepare():
            self.note(SECRET)
            item = self.only()
            self.do("link", item["item_id"], "idea:a", "related_to", by_model=False)
            self.do("save_layout", "main", {"positions": {item["item_id"]: {"x": 1, "y": 1}}})
            return item

        def check(item, given):
            self.forgotten(item, given)
            self.assertEqual(self.files_with(item["item_id"][5:]), [])
            self.assertRegex(self.only()["start"], "^forgotten:")
        self.stop_everywhere(prepare, "forget", lambda item: {"operation_id": "f", "item_id": item["item_id"], "version": item["version"]}, check)

    def forgotten(self, prepared, given):
        left = [item["item_id"] for item in personal.items(self.state)]  # Any next call finishes it, unless it never began.
        self.assertEqual(self.files_with() == [], prepared["item_id"] not in left)
        done = personal.forget(self.state, **given)
        self.assertEqual((done["outcome"], self.files_with()), ("forgotten", []))
        self.assertTrue(personal.forget(self.state, **given)["replayed"])

    def test_forgetting_a_note_survives_a_stop_at_every_step(self):
        self.stop_everywhere(self.quoted, "forget", lambda item: {"operation_id": "f", "item_id": item["item_id"], "version": item["version"]}, self.forgotten)

    def test_forgetting_a_conversation_survives_a_stop_at_every_step(self):
        def prepare():
            reflection.review(self.state, operation_id="r1", conversations=[self.chat(), {"id": "b", "date": "2026-12-01", "text": "b"}])
            return self.only(value=MISSING)
        self.stop_everywhere(prepare, "forget", lambda item: {"operation_id": "f", "item_id": item["item_id"], "version": item["version"]}, self.forgotten)

    def test_a_confirmation_survives_a_stop_at_every_step(self):
        def check(item, given):
            personal.items(self.state)
            done = personal.decide(self.state, **given)
            self.assertEqual((done["outcome"], [one["value"] for one in personal.items(self.state)], [one["value"] for one in memory.notes(self.state)]), ("confirmed", [SECRET], [SECRET]))
        self.stop_everywhere(lambda: self.do("suggest", "preference", "tone", SECRET)["item"], "decide",
                             lambda item: {"operation_id": "d", "item_id": item["item_id"], "version": item["version"], "decision": "confirm"}, check)

    def test_an_ordinary_call_finishes_it_too(self):
        item = self.quoted()
        self.ended(self.run_child("forget", {"operation_id": "f", "item_id": item["item_id"], "version": item["version"]}, 5), 9)
        self.assertNotEqual(self.files_with(), [])
        self.assertEqual(len(service.preferences(self.state)["preferences"]), 1)
        self.assertEqual(self.files_with(), [])

    def test_a_review_that_already_read_the_note_does_not_save_it(self):
        self.note(SECRET, kind="correction")
        mark = str(self.state.parent / "held")
        child = self.run_child("review", {"operation_id": "late"}, wait=mark)
        until = time.monotonic() + 60
        while not Path(mark + ".ready").exists():
            self.assertTrue(child.poll() is None and time.monotonic() < until)
            time.sleep(0.01)
        self.forget(self.only())
        Path(mark + ".go").write_text("")
        self.assertEqual(self.ended(child)["done"]["corrections"], [])
        self.assertEqual(self.files_with(), [])

    def test_many_processes_at_once(self):
        item = self.quoted()
        given = {"item_id": item["item_id"], "version": item["version"]}
        same = [self.run_child("forget", {"operation_id": "f", **given}) for _ in range(4)]
        same += [self.run_child("remember", {"operation_id": f"n{number}", "kind": "preference", "key": f"k{number}", "value": "v"}) for number in range(3)]
        same += [self.run_child("review", {"operation_id": f"v{number}"}) for number in range(2)]
        answers = [self.ended(child) for child in same]
        self.assertEqual([answer.get("done", answer).get("outcome") for answer in answers[:4]], ["forgotten"] * 4)
        self.assertEqual((self.files_with(), len(memory.notes(self.state))), ([], 4))

    def test_one_suggestion_for_one_request(self):
        answers = [self.ended(child) for child in [self.run_child("suggest", {"operation_id": "s", "kind": "question", "key": "k", "value": "v"}) for _ in range(5)]]
        self.assertEqual(len({answer["done"]["item"]["item_id"] for answer in answers}), 1)
        self.assertEqual((sum(not answer["done"]["replayed"] for answer in answers), len(personal.items(self.state))), (1, 1))
        item = self.only()
        answers = [self.ended(child) for child in [self.run_child("decide", {"operation_id": f"d{number}", "item_id": item["item_id"], "version": item["version"], "decision": "confirm"})
                                                   for number in range(4)]]
        self.assertEqual(sorted(answer.get("code", "done") for answer in answers), ["changed"] * 3 + ["done"])


if __name__ == "__main__":
    unittest.main()
