"""The sign-off page: a decision only a person can record, on a page that shows what they vouch for.

Everything is invented. Tests drive the page over HTTP on a free loopback port and assert on
returned data, status codes and reason codes, never on wording.
"""
from hashlib import sha256
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
from unittest.mock import patch
from urllib.parse import urlencode, urlsplit

from claim_fixtures import DATASET, FIXTURES, TRAINING_THROUGH, ClaimTestCase
from kit import dataset_proposals, exploration, receipts, recompute, signoff, source_approvals
from kit.refusals import Refused


HIDDEN_PAGE = """<!doctype html><html><head><title>Quorum circular</title></head><body>
<p>The exchange lists weekly contracts on ZEPH.</p>
<!-- planted comment: margin is 41 percent -->
<span style="display:none">planted span: volume rose 93 percent</span>
<img src="chart.png" alt="planted alt: 58 contracts">
<p>Zero\u200bwidth joins here.</p>
<script>var planted = "script 17";</script>
</body></html>
"""


class SignoffTestCase(ClaimTestCase):
    def setUp(self):
        super().setUp()
        environment = patch.dict(os.environ, {"JARVIS_SIGNOFF_BROWSER": "0"})
        environment.start()
        self.addCleanup(environment.stop)
        self.addCleanup(signoff._stop)

    # -- HTTP, as a browser on this computer would send it

    def http(self, method, url, form=None, origin=True, headers=()):
        parts = urlsplit(url)
        connection = HTTPConnection(parts.hostname, parts.port, timeout=15)
        try:
            sent = dict(headers)
            body = None
            if form is not None:
                body = urlencode(form)
                sent["Content-Type"] = "application/x-www-form-urlencoded"
            if origin is True:
                sent.setdefault("Origin", f"http://{parts.netloc}")
            elif origin:
                sent["Origin"] = origin
            connection.request(method, parts.path, body=body, headers=sent)
            response = connection.getresponse()
            return response.status, response.getheader("X-Jarvis-Signoff-Reason"), response.read().decode()
        finally:
            connection.close()

    def token(self, url):
        status, _, page = self.http("GET", url)
        self.assertEqual(status, 200, page)
        return re.search(r'name="token" value="([0-9a-f]{64})"', page)[1]

    # -- invented material

    def dataset_proposal(self, fixture="contracts_clean.csv", dataset_id=DATASET):
        path = self.copy(fixture)
        return dataset_proposals.propose(self.state, dataset_id=dataset_id, kind="observations",
                                         source="Invented exchange export", version="1", path=path,
                                         proposed_by="agent")

    def source_proposal(self, text=HIDDEN_PAGE, name="circular.html"):
        path = self.work / name
        path.write_text(text, encoding="utf-8", newline="\n")
        return path, source_approvals.propose(self.state, path=path, locator="fixture://quorum/circular",
                                              proposed_by="agent")

    def approved_dataset_on_page(self):
        proposal = self.dataset_proposal()
        asked = signoff.request(self.state, "dataset", proposal["proposal_id"])
        status, _, _ = self.http("POST", asked["url"], {"token": self.token(asked["url"]), "decision": "approved"})
        self.assertEqual(status, 303)
        return proposal


class PageDecisions(SignoffTestCase):
    def test_dataset_approved_on_page_is_approved_with_channel_review_page(self):
        proposal = self.dataset_proposal()
        asked = signoff.request(self.state, "dataset", proposal["proposal_id"])
        self.assertLessEqual({"request_id", "sha256", "url", "shows"}, set(asked))
        self.assertEqual(urlsplit(asked["url"]).hostname, "127.0.0.1")
        self.assertIsNone(signoff.status(self.state, asked["request_id"])["decision"])

        token = self.token(asked["url"])
        status, _, _ = self.http("POST", asked["url"], {"token": token, "decision": "approved"})
        self.assertEqual(status, 303)
        found = signoff.status(self.state, asked["request_id"])
        self.assertEqual((found["decision"], found["channel"], found["by"]), ("approved", "review_page", "person"))
        self.assertEqual((found["kind"], found["subject_id"]), ("dataset", proposal["proposal_id"]))
        self.assertIsNotNone(dataset_proposals.approval(self.state, DATASET))
        recorded = signoff.decisions(self.state, "dataset", proposal["proposal_id"])
        self.assertEqual([(item["channel"], item["current"]) for item in recorded], [("review_page", True)])

        again, reason, _ = self.http("POST", asked["url"], {"token": token, "decision": "declined"})
        self.assertEqual((again, reason), (409, "already_decided"))

    def test_decision_without_the_secret_is_refused(self):
        proposal = self.dataset_proposal()
        asked = signoff.request(self.state, "dataset", proposal["proposal_id"])
        for form in ({"decision": "approved"}, {"decision": "approved", "token": "0" * 64},
                     {"decision": "approved", "token": asked["sha256"]}):
            status, reason, _ = self.http("POST", asked["url"], form)
            self.assertEqual((status, reason), (403, "bad_token"), form)
        self.assertIsNone(signoff.status(self.state, asked["request_id"])["decision"])
        self.assertIsNone(dataset_proposals.approval(self.state, DATASET))

    def test_another_site_cannot_post_the_form(self):
        proposal = self.dataset_proposal()
        asked = signoff.request(self.state, "dataset", proposal["proposal_id"])
        token = self.token(asked["url"])
        for origin, headers in (("http://planted.example", {}), (None, {}),
                                (True, {"Sec-Fetch-Site": "cross-site"})):
            status, _, _ = self.http("POST", asked["url"], {"token": token, "decision": "approved"},
                                     origin=origin, headers=headers)
            self.assertEqual(status, 403, origin)
        parts = urlsplit(asked["url"])
        status, _, _ = self.http("GET", asked["url"], headers={"Host": f"localhost:{parts.port}"})
        self.assertEqual(status, 403)
        self.assertIsNone(signoff.status(self.state, asked["request_id"])["decision"])

    def test_decision_for_a_stale_request_is_refused(self):
        path, proposal = self.source_proposal("A plain invented notice about QUOR.\n", "notice.txt")
        asked = signoff.request(self.state, "source", proposal["proposal_id"])
        token = self.token(asked["url"])
        path.write_text("A plain invented notice about ZEPH.\n", encoding="utf-8", newline="\n")
        status, reason, _ = self.http("POST", asked["url"], {"token": token, "decision": "approved"})
        self.assertEqual((status, reason), (409, "stale_request"))
        found = signoff.status(self.state, asked["request_id"])
        self.assertEqual((found["decision"], found["current"]), (None, False))
        self.assertIsNone(source_approvals.approval(self.state, proposal["proposal_id"]))

    def test_secret_is_not_returned_or_written(self):
        proposal = self.dataset_proposal()
        asked = signoff.request(self.state, "dataset", proposal["proposal_id"])
        token = self.token(asked["url"])
        secret = signoff._servers[signoff._key(self.state)]["secret"]
        self.http("POST", asked["url"], {"token": token, "decision": "approved"})
        returned = json.dumps([asked, signoff.status(self.state, asked["request_id"]),
                               signoff.request(self.state, "dataset", proposal["proposal_id"]),
                               signoff.decisions(self.state, "dataset", proposal["proposal_id"])])
        for needle in (token, secret.hex()):
            self.assertNotIn(needle, returned)
        for file in Path(self.state).rglob("*"):
            if file.is_file():
                data = file.read_bytes()
                for needle in (token.encode(), secret.hex().encode(), secret):
                    self.assertNotIn(needle, data, file.name)

    def test_chat_decisions_are_never_review_page(self):
        proposal = self.dataset_proposal()
        recorded = signoff.record_chat(self.state, "dataset", proposal["proposal_id"],
                                       sha256=proposal["proposal_sha256"])
        self.assertEqual((recorded["channel"], recorded["by"]), ("chat", "assistant"))
        signoff.record_chat(self.state, "source", "f" * 32, decision="declined")
        for kind, subject in (("dataset", proposal["proposal_id"]), ("source", "f" * 32)):
            self.assertEqual({item["channel"] for item in signoff.decisions(self.state, kind, subject)}, {"chat"})
        with self.assertRaises(Refused) as caught:
            signoff.record_chat(self.state, "claim", "mean_dte")
        self.assertEqual(caught.exception.reason, "signing_needs_review_page")
        with self.assertRaises(Refused) as caught:
            signoff.record_chat(self.state, "dataset", proposal["proposal_id"], decision="signed")
        self.assertEqual(caught.exception.reason, "invalid_decision")

    def test_decline_records_and_approves_nothing(self):
        proposal = self.dataset_proposal()
        asked = signoff.request(self.state, "dataset", proposal["proposal_id"])
        status, _, _ = self.http("POST", asked["url"], {"token": self.token(asked["url"]), "decision": "declined"})
        self.assertEqual(status, 303)
        self.assertEqual(signoff.status(self.state, asked["request_id"])["decision"], "declined")
        self.assertIsNone(dataset_proposals.approval(self.state, DATASET))

    def test_old_tab_is_refused_after_a_restart(self):
        proposal = self.dataset_proposal()
        asked = signoff.request(self.state, "dataset", proposal["proposal_id"])
        token = self.token(asked["url"])
        signoff._stop(self.state)
        restarted = signoff.status(self.state, asked["request_id"])
        self.assertIsNotNone(restarted["url"])
        status, reason, _ = self.http("POST", restarted["url"], {"token": token, "decision": "approved"})
        self.assertEqual((status, reason), (403, "bad_token"))
        status, _, _ = self.http("POST", restarted["url"],
                                 {"token": self.token(restarted["url"]), "decision": "approved"})
        self.assertEqual(status, 303)


class WhatIsShown(SignoffTestCase):
    def test_hidden_text_in_a_saved_html_source_is_shown_and_marked(self):
        _, proposal = self.source_proposal()
        asked = signoff.request(self.state, "source", proposal["proposal_id"])
        _, material, _ = signoff.current_material(self.state, asked["request_id"])
        marked = {(item["hidden"], item["text"].strip()) for item in material["text"] if item["hidden"]}
        self.assertIn(("comment", "planted comment: margin is 41 percent"), marked)
        self.assertIn(("hidden element", "planted span: volume rose 93 percent"), marked)
        self.assertIn(("attribute", 'alt="planted alt: 58 contracts"'), marked)
        self.assertIn(("script", 'var planted = "script 17";'), marked)
        self.assertIn(("invisible character", "U+200B"), marked)
        self.assertTrue({"comment", "hidden element", "attribute", "script", "invisible character"}
                        <= set(material["hidden"]))
        _, _, page = self.http("GET", asked["url"])
        for planted in ("margin is 41 percent", "volume rose 93 percent", "planted alt: 58 contracts", "script 17"):
            self.assertIn(planted, page)
        self.assertNotIn("<script>", page)
        status, _, whole = self.http("GET", asked["url"] + "/file")
        self.assertEqual((status, whole), (200, HIDDEN_PAGE))

    def test_dataset_shows_edges_and_unpicked_rows(self):
        proposal = self.dataset_proposal()
        asked = signoff.request(self.state, "dataset", proposal["proposal_id"])
        _, material, _ = signoff.current_material(self.state, asked["request_id"])
        rows = [item["row"] for item in material["sample_rows"]]
        count = proposal["row_count"]
        self.assertTrue({1, 2, 3, count - 2, count - 1, count} <= set(rows))
        self.assertLessEqual(len(rows), signoff.SAMPLE_EDGE * 2 + signoff.SAMPLE_RANDOM)
        self.assertEqual(material["assistant_says"]["source"], "Invented exchange export")
        self.assertEqual([item["column"] for item in material["columns"]], proposal["columns"])
        self.assertEqual(signoff.request(self.state, "dataset", proposal["proposal_id"])["request_id"],
                         asked["request_id"])

    def test_flags_need_the_persons_answer_on_the_page(self):
        proposal = self.dataset_proposal("membership_placeholder.csv", "desk-members")
        self.assertTrue(proposal["flags"])
        asked = signoff.request(self.state, "dataset", proposal["proposal_id"])
        status, reason, _ = self.http("POST", asked["url"], {"token": self.token(asked["url"]),
                                                             "decision": "approved"})
        self.assertEqual((status, reason), (400, "unacknowledged_flag"))
        self.assertIsNone(signoff.status(self.state, asked["request_id"])["decision"])
        answers = {"answer-" + flag["flag_id"]: "Looked at it; the column is a placeholder."
                   for flag in proposal["flags"]}
        status, _, _ = self.http("POST", asked["url"], {"token": self.token(asked["url"]),
                                                        "decision": "approved", **answers})
        self.assertEqual(status, 303)
        self.assertIsNotNone(dataset_proposals.approval(self.state, "desk-members"))

    def test_freeze_then_claim_signed_on_the_page(self):
        self.approved_dataset_on_page()
        exploration.split(self.state, DATASET, training_through=TRAINING_THROUGH)
        with self.assertRaises(Refused) as caught:
            signoff.request(self.state, "freeze", DATASET, choices={})
        self.assertEqual(caught.exception.reason, "invalid_choices")
        choices = {"claims": ["mean_dte"], "window": "weekly contracts"}
        asked = signoff.request(self.state, "freeze", DATASET, choices=choices)
        status, _, _ = self.http("POST", asked["url"], {"token": self.token(asked["url"]), "decision": "approved"})
        self.assertEqual(status, 303)
        self.assertEqual(exploration.frozen(self.state, DATASET)["choices"], choices)
        self.assertEqual(signoff.status(self.state, asked["request_id"])["channel"], "review_page")

        self.catalog = dataset_proposals.catalog(self.state)
        self.record_dte("mean_dte", decimals=1)
        with self.assertRaises(Refused) as caught:
            signoff.request(self.state, "claim", "mean_dte")
        self.assertEqual(caught.exception.reason, "not_recalculated")
        self.assertTrue(receipts.regenerate(self.state, "mean_dte")["identical"])
        # A chat tool keeps each second calculation under <state>/claims/programs/<sha256>.py.
        verifier = (FIXTURES / "dte_verifier.py").read_bytes()
        stored = self.state / "claims" / "programs" / (sha256(verifier).hexdigest() + ".py")
        stored.parent.mkdir(parents=True, exist_ok=True)
        stored.write_bytes(verifier)
        issued = recompute.packet(self.state, ["mean_dte"])
        recompute.submit(self.state, issued["packet_id"], "mean_dte", stored, submitted_by="Second analyst")
        asked = signoff.request(self.state, "claim", "mean_dte")
        _, material, _ = signoff.current_material(self.state, asked["request_id"])
        record = receipts.claim(self.state, "mean_dte")
        attempt = recompute.status(self.state, "mean_dte")["attempts"][-1]
        self.assertEqual(material["first_calculation"]["text"], Path(record["script_path"]).read_text(encoding="utf-8"))
        self.assertEqual(material["second_calculation"]["sha256"], attempt["script_sha256"])
        self.assertEqual(material["value"], record["value"])
        self.assertEqual([item["dataset_id"] for item in material["data"]], [DATASET])
        status, _, _ = self.http("POST", asked["url"], {"token": self.token(asked["url"]), "decision": "approved"})
        self.assertEqual(status, 303)
        signed = signoff.decisions(self.state, "claim", "mean_dte", notes=material["notes"])
        self.assertEqual([(item["channel"], item["by"], item["current"]) for item in signed],
                         [("review_page", "person", True)])

    def test_unknown_kind_and_request(self):
        with self.assertRaises(Refused) as caught:
            signoff.request(self.state, "brief", "x")
        self.assertEqual(caught.exception.reason, "unknown_kind")
        with self.assertRaises(Refused) as caught:
            signoff.status(self.state, "0" * 32)
        self.assertEqual(caught.exception.reason, "unknown_request")


if __name__ == "__main__":
    import unittest
    unittest.main()
