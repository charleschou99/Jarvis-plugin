"""A client that never reads the words of a refusal: it finds a stable code beside them, as data and as text, on the way from the file to the verdict."""
import ast
import asyncio
import json
import unittest

import server
from kit import store
from tests.test_study_mcp import CUTOFFS, ENDS, PERSON, ROOT, Desk, study_of


class Codes(Desk):
    async def code(self, client, tool, code, **arguments):
        """The refusal carries this code twice, and says the same in both places. Returns the findings."""
        found = await client.call_tool(tool, arguments)
        self.assertTrue(found.is_error, f"{tool} accepted it")
        self.assertEqual(found.structured_content["code"], code, found.content[0].text[:600])
        self.assertEqual(json.loads(found.content[-1].text)["code"], code)
        self.assertNotIn('"code"', found.content[0].text)  # The first text stays the one for a person.
        return found.structured_content.get("findings", [])

    def test_the_way_from_the_file_to_the_holdout(self):
        async def walk():
            async with self.server() as client:
                rows = study_of("portfolio")[1]
                for number, (name, change, words) in enumerate((("late", {"available_at": rows[45]["exit_date"]}, "availability"), ("decided", {"decision_date": rows[45]["exit_date"]}, "decision"))):
                    with self.subTest(name):
                        await self.registered(client, name, [*rows[:45], {**rows[45], **change}, *rows[46 + number * 20:]], ENDS["portfolio"])
                        finding, = await self.code(client, "jarvis_split_dataset", "future_data", dataset_id=name, date_column=ENDS["portfolio"], training_through=CUTOFFS["portfolio"])
                        self.assertEqual((finding["code"], finding["severity"], bool(finding["fix"])), ("future_data", "blocker", True))
                        self.assertIn(words, finding["statement"])
                await self.code(client, "jarvis_split_dataset", "dataset_unknown", dataset_id="nowhere", date_column="date", training_through="2013-12-31")
                await self.code(client, "jarvis_split_dataset", "request_invalid", dataset_id=["x"], date_column="date", training_through="2013-12-31")
                at = await self.trained(client)
                run = {"training_run_id": at["training"]}
                await self.code(client, "jarvis_check_study", "record_unknown", training_run_id="f" * 32)
                await self.code(client, "jarvis_blind_packet", "packet_unknown", run_id=at["training"], packet_id="f" * 32)
                shut = await client.call_tool("jarvis_freeze_training", {**run, "readiness_sha256": "0" * 64, "person": PERSON})
                self.assertTrue(shut.is_error)
                self.assertEqual({item["code"] for item in shut.structured_content["findings"]}, {"earlier_work_not_stated", "independent_calculation_missing"})
                self.assertEqual(set(json.loads(shut.content[-1].text)["codes"]), {"earlier_work_not_stated", "independent_calculation_missing"})
                await self.code(client, "jarvis_run_study", "not_frozen", order_id=at["order"], dataset_id="one", partition="holdout")
        asyncio.run(walk())

    def test_an_approval_is_not_carried_to_another_design(self):
        async def walk():
            async with self.server() as client:
                await self.trained(client)
                first = self.journal("SELECT id FROM runs WHERE action='approve'")[0][0]
                base, rows, _ = study_of("event")
                idea = self.draft["output"]["profile_id"]
                revised = await self.get(client, "jarvis_revise_profile", profile_id=idea, changes={"round_trip_cost": "0.10"}, expected_revision=1, operation_id="again")
                self.assertTrue(revised)
                again = await self.get(client, "jarvis_frame_brief", profile_id=idea, operation_id="again")
                finding, = await self.code(client, "jarvis_approve_brief", "changed_design", draft_id=again["run_id"], brief_sha256=again["output"]["brief_sha256"], carries=first)
                self.assertEqual((finding["code"], finding["evidence"]["changed"]), ("changed_design", ["round_trip_cost"]))
        asyncio.run(walk())


class NextStep(unittest.TestCase):
    def test_the_next_step_follows_from_the_code_and_not_from_the_words(self):
        for code, step in server.AFTER.items():
            self.assertEqual(server.next_after(store.coded(code, "Other words than today."), "jarvis_check_study"), step)
        for code in server.NEW_PACKET:
            self.assertIn("without packet_id for a new packet", server.next_after(store.coded(code, "Other words than today."), "jarvis_blind_packet"))
        self.assertEqual(server.next_after(store.coded("request_invalid", "The stored record is damaged. Unknown run ID."), "jarvis_attach_log"), "Correct that and call jarvis_attach_log again.")

    def test_every_code_of_the_server_is_explained(self):
        self.assertEqual({*server.AFTER, *server.NEW_PACKET} - set(store.REFUSALS), set())
        for name, position in (("server.py", {"refused": 1, "coded": 0}), ("run.py", {"coded": 0})):
            for node in ast.walk(ast.parse((ROOT / name).read_text(encoding="utf-8"))):
                if isinstance(node, ast.Call) and (at := position.get(getattr(node.func, "id", None))) is not None and isinstance(node.args[at], ast.Constant):
                    self.assertIn(node.args[at].value, store.REFUSALS, f"{name} line {node.lineno}")


if __name__ == "__main__":
    unittest.main()
