"""Keep the reach of a validation visible wherever a saved decision is used."""
from daily import reflection, service
from graph import project
from holdout_fixtures import JournalCase, known
from kit import interpretations, research_cycle, retrieval, views


class HistorySurfaces(JournalCase):
    def setUp(self):
        super().setUp()
        self.real("panel", known())
        run = self.desk.holdout("panel")
        self.assertEqual(self.desk.validate(run), "validated")
        self.state, self.rid = self.desk.state, run["run_id"]
        self.finding, = interpretations.recall(self.state, run_id=self.rid)["findings"]

    def test_confirmed_scope_survives_projection(self):
        check = self.finding["history_check"]
        self.assertEqual((check["status"], check["scope"]), ("verified", "selected_register"))
        self.assertIn("selected register", check["statement"])
        question = self.finding["question"]
        match, = retrieval.search(self.state, query=question)["candidates"]
        self.assertEqual((match["conclusion"], match["history_check"]), ("validated", check))
        training, = retrieval.search(self.state, query=question.replace("holdout", "training"))["candidates"]
        self.assertEqual(training["design"]["partition"], "training")
        self.assertEqual(training["sibling_runs"][0]["history_check"], check)
        self.assertEqual(research_cycle.recommendation(self.finding)["history_check"], check)
        view = views.build_view(self.state, run_ids=[self.rid])
        self.assertEqual(view["runs"][0]["history_check"], check)
        self.assertIn(check["statement"], view["text_fallback"])
        node, = (n for n in project.project(self.state)["nodes"].values() if n["kind"] == "conclusion")
        self.assertEqual((node["evidence"], node["supports_conclusions"]), ("unverified", False))
        self.assertIn("selected history", node["why_not"])
        service.remember(self.state, operation_id="pause", profile_id=self.finding["profile_id"],
                         kind="priority", key="priority", value="paused")
        paused = retrieval.search(self.state, query=question)
        self.assertEqual(set(paused["paused_matches"][0]), {"profile_id", "question", "conclusion", "attempts_note"})
        self.assertIn(check["statement"], paused["warnings"])

    def test_old_briefing_follows_the_selected_history(self):
        def replay():
            return service.daily(self.state, operation_id="morning")["items"][0]["latest_outcome"]

        original = replay()
        self.assertEqual(original["history_check"], self.finding["history_check"])
        review = reflection.review(self.state, operation_id="review")
        self.assertIn("selected history", review["interpretations"][0]["verification_scope"])
        self.share_register("different")
        changed = replay()
        self.assertEqual((changed["conclusion"], changed["history_check"]["status"]), ("inconclusive", "uncertain"))
        self.assertEqual(changed["when_saved"]["conclusion"], "validated")
        prior = reflection.get_reflection(self.state, revision=1)["interpretations"][0]
        self.assertEqual((prior["verification_status"], prior["details"]["conclusion"]), ("historical", "inconclusive"))
        view = views.build_view(self.state, run_ids=[self.rid])
        self.assertFalse(view["runs"][0]["plotted"])
        self.share_register()
        self.assertEqual(replay(), original)
