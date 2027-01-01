"""The guides in skills/ name only tools, fields and settings that exist, and promise nothing that Jarvis refuses."""
import ast
import json
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kit import blind, checks, exposure, objections, panel_spec, plan, profiles, protocol, register, scope, specification

GUIDES = {path.parent.name: path.read_text(encoding="utf-8") for path in sorted((ROOT / "skills").glob("*/SKILL.md"))}
# The guides that together lead from a question to a verdict.
PATH = ("jarvis-start", "research-framing", "analysis-recipe", "study")
MOST_WORDS = {"jarvis-start": 1200, "research-framing": 1650, "analysis-recipe": 700, "study": 1300}
# What the installed methods never do. The guides leave these kinds out, because a brief with one of them cannot run.
NOT_OFFERED = {"direction": {"lower_score_long", "before_minus_after"}, "costs": {"deduct_per_event"}, "aggregation": {"median", "sum"}, "weights": {"column"}, "acceptance": {"mean_at_least"}, "stopping": {"sequential"}}
# The arguments that the guides name in words beside a tool.
ARGUMENTS = {
    "jarvis_approve_brief": {"draft_id", "brief_sha256", "reviewer", "carries"}, "jarvis_attach_log": {"training_run_id", "entries", "texts", "cost_basis", "nothing_to_add", "person"},
    "jarvis_blind_packet": {"run_id", "packet_id", "first_row", "to_file"}, "jarvis_blind_compare": {"run_id", "answer"}, "jarvis_blind_resolve": {"run_id", "decision", "reviewer", "note"},
    "jarvis_check_study": {"training_run_id", "confirmation_dataset_id"}, "jarvis_review_packet": {"training_run_id", "packet_id", "first_row", "to_file"}, "jarvis_submit_objections": {"training_run_id", "answer"},
    "jarvis_freeze_training": {"training_run_id", "readiness_sha256", "person", "accepted_warnings"}, "jarvis_register_dataset": {"path", "meta"}, "jarvis_review_recipe": {"run_id", "part"},
    "jarvis_resolve_objection": {"objection_id", "decision", "reviewer", "note"}, "jarvis_run_study": {"order_id", "dataset_id", "partition", "variation_reason", "readiness_sha256", "person", "accepted_warnings"},
    "jarvis_split_dataset": {"training_through", "date_column", "entry_column"}, "jarvis_start_research": {"operation_id", "objective", "max_attempts", "study"},
}


def tools():
    """{tool: its arguments} as server.py declares them. A tool with a second form for one tool set counts with both. A page to look at is no tool."""
    found = {}
    for node in ast.walk(ast.parse((ROOT / "server.py").read_text(encoding="utf-8"))):
        if isinstance(node, ast.FunctionDef) and node.name.startswith("jarvis_") and any(ast.unparse(item).startswith("mcp.tool(") for item in node.decorator_list):
            found.setdefault(node.name, set()).update(item.arg for item in [*node.args.args, *node.args.kwonlyargs])
    return found


def quoted(text):
    return set(re.findall(r"`([^`\n]+)`", text))


def table(text, first):
    """{first cell: the other cells} of the table whose first heading is ``first``, for every such table."""
    found, inside = [], False
    for line in text.splitlines():
        cells = [cell.strip() for cell in re.split(r"(?<!\\)\|", line)[1:-1]]
        if not cells:
            inside = False
        elif cells[0] == first:
            found.append({})
            inside = True
        elif inside and set(cells[0]) - set("-: "):
            found[-1][cells[0]] = cells[1:]
    return found


def named(cell):
    return set(re.findall(r"[a-z_]+", cell))


class Tools(unittest.TestCase):
    def test_every_tool_a_guide_names_exists(self):
        offered = tools()
        self.assertGreater(len(offered), 50)
        for name, text in GUIDES.items():
            with self.subTest(name):
                # A name with a trailing star or underscore, such as JARVIS_ settings, is no tool.
                self.assertEqual(set(re.findall(r"\bjarvis_[a-z_]*[a-z]\b", text)) - set(offered), set())

    def test_the_number_of_tools_in_the_docs_is_the_real_one(self):
        """All tools of the full set. The tools of a policy are among them."""
        for name in ("README.md", "docs/chatgpt.md", "docs/claude.md", "docs/cursor.md"):
            with self.subTest(name):
                self.assertEqual(re.findall(r"(\d+) (?:MCP )?tools\b", (ROOT / name).read_text(encoding="utf-8")), [str(len(tools()))])

    def test_every_argument_a_guide_names_exists(self):
        offered, text = tools(), "\n".join(GUIDES[name] for name in PATH)
        for tool, arguments in ARGUMENTS.items():
            with self.subTest(tool):
                self.assertIn(tool, text)
                self.assertEqual({one for one in arguments if one not in text}, set(), "no guide names it")
                self.assertEqual(arguments - offered.get(tool, set()), set())

    def test_the_partitions_that_the_guide_names_exist(self):
        run = next(node for node in ast.walk(ast.parse((ROOT / "server.py").read_text(encoding="utf-8"))) if isinstance(node, ast.FunctionDef) and node.name == "jarvis_run_study")
        kinds = next(ast.unparse(item.annotation) for item in run.args.args if item.arg == "partition")
        used = set(re.findall(r'partition: "(\w+)"', GUIDES["study"]))
        self.assertEqual(used, {"training", "holdout", "confirmation"})
        self.assertEqual({one for one in used if repr(one) not in kinds}, set())

    def test_every_guide_and_file_that_a_guide_names_exists(self):
        for name, text in GUIDES.items():
            with self.subTest(name):
                files = {one for one in quoted(text) if re.fullmatch(r"(?:kit|recipes|docs|lab|tests)/[\w./-]+\.\w+", one)}
                self.assertEqual({one for one in files if not (ROOT / one).is_file()}, set())
        self.assertLessEqual({"jarvis-start", "research-framing", "analysis-recipe", "study"} & set(quoted("\n".join(GUIDES.values()))), set(GUIDES))

    def test_the_commands_of_a_second_calculation_exist(self):
        source = (ROOT / "run.py").read_text(encoding="utf-8")
        for command in ("blind-packet", "blind-compare", "blind-resolve", "declare-attempts", "recipe-review"):
            with self.subTest(command):
                self.assertIn(command, "\n".join(GUIDES[name] for name in PATH))
                self.assertIn(f'"{command}"', source)
        self.assertLessEqual({"instructions", "answer_format"}, quoted(GUIDES["study"]))
        self.assertTrue(blind.DECISIONS)

    def test_a_second_calculation_needs_no_command_line(self):
        """A chat has no shell. Whoever reads the command first believes that the step cannot be done there."""
        for name, text in (("study", GUIDES["study"]), ("docs", (ROOT / "docs/study-path.md").read_text(encoding="utf-8"))):
            for tool, command in (("jarvis_blind_packet", "blind-packet"), ("jarvis_blind_compare", "blind-compare"), ("jarvis_blind_resolve", "blind-resolve")):
                with self.subTest(name, tool=tool):
                    self.assertLess(text.index(tool), text.index(command))
        study = GUIDES["study"]
        self.assertLessEqual({"packet_id", "first_row", "next_action"}, quoted(study))
        self.assertIn('`decision: "accept_primary"`', study)
        self.assertIn("accept_primary", blind.DECISIONS)
        self.assertRegex(study, r"only the person can record that, with `jarvis_blind_resolve`")

    def test_the_parts_of_a_recipe_review_are_named(self):
        """The first answer is a summary without the code."""
        node = next(node for node in ast.walk(ast.parse((ROOT / "server.py").read_text(encoding="utf-8"))) if isinstance(node, ast.FunctionDef) and node.name == "jarvis_review_recipe")
        parts = set(re.findall(r"'(\w+)'", ast.unparse(next(item.annotation for item in node.args.args if item.arg == "part"))))
        self.assertGreater(len(parts), 3)
        self.assertEqual(parts - quoted(GUIDES["analysis-recipe"]), set())

    def test_every_command_in_the_docs_exists_with_its_options(self):
        text = (ROOT / "docs/study-path.md").read_text(encoding="utf-8")
        import run
        known = next(action for action in run.parser()._actions if getattr(action, "choices", None) and "study" in action.choices).choices
        given = [one.split() for cell in table(text, "Command")[0] for one in quoted(cell) if not one.startswith("-")]
        self.assertGreater(len(given), 10)
        for name, *words in given:
            with self.subTest(name, words=words):
                self.assertIn(name, known)
                self.assertEqual({word for word in words if word.startswith("-")} - set(known[name]._option_string_actions), set())


class Fields(unittest.TestCase):
    def test_the_evidence_plan_table_is_complete(self):
        rows = table(GUIDES["research-framing"], "Field")[0]
        self.assertEqual({field for cell in rows for field in quoted(cell)}, {*plan.FIELDS, *plan.OPTIONAL})

    def test_the_example_of_an_evidence_plan_is_accepted(self):
        blocks = re.findall(r"```json\n(.*?)```", GUIDES["research-framing"], re.S)
        self.assertEqual(len(blocks), 1)
        example = json.loads(blocks[0])
        plan.validate(example)
        method = json.loads((ROOT / "recipes/portfolio_rebalance.json").read_text(encoding="utf-8"))
        self.assertIsNone(plan.conflicts(example, {"analysis_method": method}))

    def test_the_fields_of_a_request_exist(self):
        line = next(line for line in GUIDES["research-framing"].splitlines() if line.startswith("A study that can run needs"))
        fields = quoted(line) - {"request", "min_sample_size", "mean_excess_above"}
        self.assertLessEqual({"question", "hypothesis", "analysis_method", "evidence_plan", "specification", "validation_criteria"}, fields)
        self.assertEqual(fields - profiles.FIELDS, set())
        # The tool refuses a field that its own form does not have, even if the rest of Jarvis would read it.
        form = next(node for node in ast.parse((ROOT / "server.py").read_text(encoding="utf-8")).body if isinstance(node, ast.ClassDef) and node.name == "ResearchRequest")
        self.assertEqual(fields - {node.target.id for node in form.body if isinstance(node, ast.AnnAssign)}, set())

    def test_the_protocol_table_is_complete(self):
        rows = table(GUIDES["research-framing"], "Field")[1]
        self.assertEqual({field for cell in rows for field in re.findall(r"[a-z_]+", cell.replace(", optional", ""))}, {*protocol.FIELDS, *protocol.OPTIONAL})
        self.assertEqual(set(protocol.LIMITS) - named(rows["limits"][0]), set())
        self.assertIn("searches_not_counted", protocol.GAPS)

    def check_clauses(self, clauses, tables, typed=()):
        """Every clause is named, with each kind that can run and the fields of that kind. ``*`` marks the ones that must be typed."""
        rows = {}
        for one in tables:
            rows.update({field.rstrip("*"): (field, " ".join(cells)) for cell, cells in one.items() for field in cell.split(", ")})
        self.assertEqual(set(clauses) - set(rows), set())
        for name, kinds in clauses.items():
            mark, cell = rows[name]
            with self.subTest(name):
                self.assertEqual(mark.endswith("*"), name in {*specification._MUST_BE_TYPED, *typed})
                for kind in set(kinds) - NOT_OFFERED.get(name, set()):
                    self.assertIn(kind, named(cell))
                    self.assertEqual({field.rstrip("?") for field in kinds[kind][1]} - named(cell), set(), kind)
                self.assertEqual(NOT_OFFERED.get(name, set()) & named(cell), set())

    def test_the_clause_tables_are_complete(self):
        common, event, panel = table(GUIDES["research-framing"], "Clause")
        self.check_clauses(specification.CLAUSES, [common, event])
        self.assertEqual({field.rstrip("*") for cell in {**common, **event} for field in cell.split(", ")}, set(specification.CLAUSES))
        for column, study_type in enumerate(("portfolio", "prediction")):
            own = {clause: [cells[0] if cells[1] == "the same" or cells[1].startswith("the same,") else cells[1]] if column else [cells[0]] for clause, cells in panel.items()}
            with self.subTest(study_type):
                # test_promises_e tries out each of them.
                self.check_clauses(panel_spec.CLAUSES[study_type], [common, own], ("timestamps", "score", "entry_exit", "stopping"))
                self.assertEqual({field.rstrip("*") for cell in {**common, **own} for field in cell.split(", ")}, set(panel_spec.CLAUSES[study_type]))

    def test_a_clause_that_the_guide_leaves_out_could_not_run(self):
        """Otherwise the guide would hide a choice that a person has."""
        method = json.loads((ROOT / "recipes/portfolio_rebalance.json").read_text(encoding="utf-8"))
        applied = panel_spec._applied({"metric": "m", "validation_criteria": {"mean_excess_above": "0", "min_sample_size": 1}}, method, "portfolio")
        event = specification._paired_event_change({"metric": "m", "unit": "u", "validation_criteria": {"mean_excess_above": "0", "min_sample_size": 1}},
                                                   {"before": "a", "after": "b", "benchmark": {"kind": "zero"}})
        for name, kinds in NOT_OFFERED.items():
            for does in (applied, event):
                self.assertNotIn(does[name]["kind"], kinds, name)
        cells = {field.rstrip("*"): cells[0] for cell, cells in table(GUIDES["research-framing"], "Clause")[1].items() for field in cell.split(", ")}
        wanted = {"comparator": {"add"}, "direction": {"decrease"}}
        self.assertEqual({name: named(cells[name]) & words for name, words in wanted.items()}, {name: set() for name in wanted})
        self.assertRegex(GUIDES["research-framing"], r"If a fall is expected, swap the `before` and `after` columns and turn the sign of the control")

    def test_every_typed_kind_of_an_event_that_the_guide_offers_can_run(self):
        """The tables are read as a model reads them that has nothing else: one specification for each kind of comparison."""
        event = table(GUIDES["research-framing"], "Clause")[1]
        offered = {field.rstrip("*"): cells[0] for cell, cells in event.items() for field in cell.split(", ")}
        for rule in ({"kind": "zero"}, {"kind": "matched_control", "name": "The sector", "column": "control"}):
            for expected in re.search(r"expected \((.*?)\)", offered["direction"])[1].split(", "):
                brief = {"metric": "abnormal return", "unit": "percentage points", "benchmark": rule, "validation_criteria": {"mean_excess_above": "0", "min_sample_size": 20}}
                method = {"module": "paired_event_change", "before": "a", "after": "b", "benchmark": rule}
                clauses = {name: {"kind": "not_applicable", "reason": "None."} for name in specification.CLAUSES} | {
                    "mechanism": {"kind": "statement", "text": "Slow."}, "falsifier": {"kind": "statement", "text": "No change."}, "units": {"kind": "unit", "unit": brief["unit"]},
                    "identity": {"kind": "unique_column", "column": "event_id"}, "direction": {"kind": "after_minus_before", "expected": expected},
                    "outcome": {"kind": "paired_change", "measure": brief["metric"], "before": "a", "after": "b"},
                    "comparator": {**rule, **({"operation": re.search(r"operation \((\w+)\)", offered["comparator"])[1]} if len(rule) > 1 else {})},
                    "aggregation": {"kind": "arithmetic_mean", "by": re.search(r"by \((\w+)\)", offered["aggregation"])[1]}, "weights": {"kind": "equal"},
                    "entry_exit": {"kind": "observation_pair", "entry": "a", "exit": "b", "horizon": "One day"}, "costs": {"kind": "not_applied", "reason": "Stated."},
                    "splits": {"kind": "chronological", "column": "day", "training_through": "2020-12-31"}, "acceptance": {"kind": "mean_above", "value": "0", "min_sample_size": 20},
                    "stopping": {"kind": "fixed_sample"}, "tolerance": {"kind": "absolute", "per_event": "0.001", "total": "0.001"}}
                with self.subTest(rule["kind"], expected=expected):
                    self.assertIsNone(specification.conflicts(clauses, brief, method))

    def test_the_rule_operations_are_complete(self):
        line = next(line for line in GUIDES["research-framing"].splitlines() if line.startswith("A rule is"))
        self.assertEqual(set(specification._OPS) - named(line), set())

    def test_the_settings_of_every_study_type_are_named_with_an_example_that_works(self):
        text = GUIDES["analysis-recipe"]
        rows = table(text, "Study type")[0]
        self.assertEqual({field for cell in rows for field in quoted(cell)}, set(plan.STUDY_TYPES))
        for cell, (_, module, example) in rows.items():
            study_type, module, path = cell.strip("`"), module.strip("`"), example.strip("`")
            with self.subTest(study_type):
                self.assertEqual(scope.capabilities(module)["study_type"], study_type)
                method = json.loads((ROOT / path).read_text(encoding="utf-8"))
                self.assertEqual(method["module"], module)
                if study_type in panel_spec.UNITS:
                    panel_spec.require_settings(method, study_type, panel_spec.UNITS[study_type])
                    self.assertIn(panel_spec.UNITS[study_type], quoted(text))
                    line = next(line for line in text.splitlines() if line.startswith(f"- **{study_type.capitalize()}**"))
                    wanted = {*panel_spec._NEEDED[study_type], "exit_cost_column" if study_type == "portfolio" else "session_column"}
                    self.assertEqual(wanted - quoted(line) - {"score", "required_inputs", "checks"}, set())

    def test_a_method_with_the_settings_that_the_guide_names_is_ready(self):
        """A client without the files of Jarvis has nothing but the words of the guide."""
        text = GUIDES["analysis-recipe"]
        words = {word for one in quoted(text) for word in re.findall(r"[a-z_]+", one)}
        for study_type, (_, _, example) in table(text, "Study type")[0].items():
            method = json.loads((ROOT / example.strip("`")).read_text(encoding="utf-8"))
            known = {name: value for name, value in method.items() if name in words}
            brief = {"metric": method["measure"], "benchmark": method["benchmark"], "unit": panel_spec.UNITS.get(study_type.strip("`"), "percentage points")}

            def ready(settings):
                return profiles.execution_readiness({**brief, "analysis_method": {**settings, **profiles.implementation(settings)}})
            with self.subTest(study_type):
                self.assertEqual(ready(known), "ready")
                for name in ("measure", "required_inputs", "checks"):
                    self.assertNotEqual(ready({key: value for key, value in known.items() if key != name}), "ready", name)
        self.assertLessEqual({"id", "outputs", "allow_missing", "evidence"}, words)

    def test_the_brief_is_shown_only_when_it_can_run(self):
        text = GUIDES["research-framing"]
        self.assertLess(text.index("If `execution_readiness` is not `ready`"), text.index("Then show the brief"))
        self.assertLess(text.index("Then show the brief"), text.index("only when the person explicitly agrees"))

    def test_what_the_study_guide_names_is_what_the_checks_read(self):
        text = GUIDES["study"]
        entry = re.search(r'`\{("at".*?)\}`', text)[1]
        self.assertEqual(set(re.findall(r'"([a-z_]+)"', entry)), {"at", "what", "rows_through", "result_seen", "design"})
        self.assertLessEqual({"earlier_look", "one_bet", "too_little_data"}, quoted(text) & set(checks.CODES))
        self.assertLessEqual({objections.UPHELD, objections.REJECTED, objections.NOT_TESTABLE, *objections.DECISIONS}, quoted(text))
        self.assertEqual(objections.MOST_ROUNDS, 3)
        self.assertIn("at most three rounds", text)

    def test_the_findings_in_the_docs_are_those_of_the_checks(self):
        rows = table((ROOT / "docs/study-path.md").read_text(encoding="utf-8"), "Finding")[0]
        shown = {code for cell in rows for code in quoted(cell)}
        self.assertEqual(set(checks.CODES) - shown, set())
        source = "\n".join(path.read_text(encoding="utf-8") for path in (ROOT / "kit").glob("*.py"))
        self.assertEqual({code for code in shown if f'"{code}"' not in source}, set())

    def test_every_finding_says_what_the_person_can_do(self):
        for heading in ("Finding", "Refusal"):
            for cell, others in table((ROOT / "docs/study-path.md").read_text(encoding="utf-8"), heading)[0].items():
                with self.subTest(cell):
                    self.assertEqual(len(others), 2 if heading == "Finding" else 1)
                    self.assertGreater(len(others[-1].split()), 3)

    def test_every_reason_against_opening_and_against_later_data_is_explained(self):
        """What is left after the findings: why an opening was refused, and why later data was not used."""
        text = (ROOT / "docs/study-path.md").read_text(encoding="utf-8")
        source = (ROOT / "kit/readiness.py").read_text(encoding="utf-8")
        found = set(re.findall(r'_blocker\("([a-z_]+)"', source))
        self.assertLessEqual({"decision_missing", "readiness_stale", "waiting_for_custodian", "holdout_missed", "confirmation_used"}, found)
        self.assertEqual(found - quoted(text), set())
        later = set(re.findall(r'_blocker\("([a-z_]+)"', source[source.index("def confirmation("):]))
        self.assertGreater(len(later), 10)
        self.assertEqual(later - {code for cell in table(text, "Refusal")[0] for code in quoted(cell)}, set())

    def test_the_grade_is_read_from_the_result_and_quoted(self):
        """An answer that words the grade itself says more or less than the record."""
        verdict = GUIDES["study"][GUIDES["study"].index("## 7. The verdict"):]
        self.assertRegex(verdict, r"`jarvis_get_run`[^#]*Quote the `statement` in its `grade` word for word")
        self.assertIn('result["grade"] = graded', (ROOT / "kit/engine.py").read_text(encoding="utf-8"))

    def test_later_data_is_asked_about_before_it_is_used(self):
        study = GUIDES["study"]
        self.assertLess(study.index("`confirmation_dataset_id`"), study.index('`partition: "confirmation"`'))

    def test_every_finding_before_the_second_decision_is_explained(self):
        rows = table((ROOT / "docs/study-path.md").read_text(encoding="utf-8"), "Finding")[0]
        shown = {code for cell in rows for code in quoted(cell)}
        source = (ROOT / "kit/readiness.py").read_text(encoding="utf-8")
        collected = source[:source.index("def _collect(")]  # What follows says why an answer was not accepted or later data was not used.
        found = set(re.findall(r'_(?:blocker|warning)\("([a-z_]+)"', collected))
        self.assertGreater(len(found), 10)
        self.assertEqual(found - shown, set())

    def test_every_table_has_the_same_number_of_cells_in_each_row(self):
        """A lost bar hides a cell from the reader, and nothing else notices it."""
        for path in [*(ROOT / "skills").glob("*/SKILL.md"), *(ROOT / "docs").glob("*.md"), ROOT / "README.md", ROOT / "CONTRIBUTING.md"]:
            width = None
            for number, line in enumerate(re.sub(r"```.*?```", lambda block: "\n" * block[0].count("\n"), path.read_text(encoding="utf-8"), flags=re.S).splitlines(), 1):
                cells = len(re.findall(r"(?<!\\)\|", line)) if line.startswith("|") else None
                with self.subTest(path.name, line=number):
                    self.assertIn(width, (None, cells) if cells else (width,))
                width = cells

    def test_the_description_of_a_new_file_is_complete(self):
        line = next(line for line in GUIDES["jarvis-start"].splitlines() if "jarvis_register_dataset" in line)
        self.assertEqual(set(register.REQUIRED) - quoted(line), set())

    def test_the_columns_that_identify_a_row_are_named(self):
        """A file with other names for them is refused, or its holdout could be used twice without a word."""
        line = next(line for line in GUIDES["jarvis-start"].splitlines() if "jarvis_register_dataset" in line)
        who = set(exposure.WHO) & quoted(line)
        windows = [pair for pair in exposure.WINDOWS if set(pair) <= quoted(line)]
        self.assertGreater(len(who), 2)
        self.assertEqual(len(windows), 2)
        for name in who:
            for found in (dict.fromkeys(("start", "end")), *(dict(zip(pair, ("2020-01-02", "2020-02-02"))) for pair in windows), {"source_event_id": "7"}):
                with self.subTest(name, columns=list(found)):
                    self.assertEqual(exposure.event_keys({"day": "2020-02-02", name: "A", **found}, "day")[3], None not in found.values())


class Promises(unittest.TestCase):
    def test_no_guide_promises_more_than_a_past_holdout_can_give(self):
        for name in PATH:
            with self.subTest(name):
                sentences = [sentence for item in checks.promises(GUIDES[name], ["exploratory", "historical_holdout"]) if (sentence := item["sentence"])]
                # What is left says only when a result can be validated, never that this one will be.
                self.assertEqual([sentence for sentence in sentences if not re.search(r"\b(?:only|never|refuses)\b", sentence, re.I)], [])
        for name in ("research-framing", "study"):
            self.assertRegex(GUIDES[name], r"(?s)`historical_holdout`.{0,80}\bmost\b")
            self.assertRegex(GUIDES[name], r"`confirmed`.*after the approval")

    def test_a_promise_about_a_past_holdout_would_be_found(self):
        self.assertTrue(checks.promises("If the holdout agrees, the strategy will be validated.", ["exploratory", "historical_holdout"]))

    def test_there_are_two_decisions_and_the_person_makes_them(self):
        start, framing, study = (GUIDES[name] for name in ("jarvis-start", "research-framing", "study"))
        self.assertEqual(re.findall(r"\*\*(First|Second) decision", start), ["First", "Second"])
        self.assertRegex(framing, r"`jarvis_approve_brief\([^`]*\)` only when the person explicitly agrees")
        self.assertRegex(study, r"Only after a clear yes to this screen call `jarvis_freeze_training`")
        # The checks and the review come before the holdout is opened.
        order = [study.index(f"`{tool}`") for tool in ("jarvis_create_work_order", "jarvis_attach_log", "jarvis_blind_packet", "jarvis_blind_compare", "jarvis_review_packet", "jarvis_submit_objections", "jarvis_check_study", "jarvis_freeze_training")]
        self.assertEqual(order, sorted(order))
        self.assertLess(study.index("jarvis_freeze_training"), study.index('`partition: "holdout"`'))
        self.assertLess(study.index('`partition: "holdout"`'), study.index('`partition: "confirmation"`'))

    def test_the_guides_speak_of_study_types_and_not_of_markets(self):
        markets = re.compile(r"\b(?:crypto\w*|bitcoin|coins?|forex|fx|currenc\w+|futures?|vix|equit\w+|stocks?|shares?|options?|bonds?|credit|commodit\w+|tickers?|etfs?)\b", re.I)
        for name in ("research-framing", "analysis-recipe", "study", "jarvis-start"):
            with self.subTest(name):
                words = re.sub(r"`[^`\n]*`", "", GUIDES[name])
                self.assertEqual(markets.findall(words), [])

    def test_the_guides_stay_short(self):
        for name, most in MOST_WORDS.items():
            with self.subTest(name):
                self.assertLessEqual(len(GUIDES[name].split()), most)


if __name__ == "__main__":
    unittest.main()
