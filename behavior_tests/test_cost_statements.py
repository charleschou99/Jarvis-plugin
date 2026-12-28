"""Statements about costs in ordinary words, and how the check of the costs reads each of them.

Every statement names what a round trip costs in basis points. Two numbers stand where the words leave open whether the amount is paid at every
transaction or once for the round trip. FIRST was written before the reader knew ordinary words, SECOND and THIRD after two versions of it, each before that version
had read them. Of FIRST the few fixed phrases of before read 15 of 43 correctly, of SECOND 18 of 54 and of THIRD 10 of 38.
"""
import unittest

import checks_support as support
from kit import checks, cost_words

FIRST = [
    ("12 bps every time we trade", 24),
    ("We pay 12 basis points on each order.", 24),
    ("The broker takes 0.12% of every fill.", 24),
    ("12 bps per leg", 24),
    ("Opening and closing each cost 12 bps.", 24),
    ("12 bps to open the position and another 12 bps to close it.", 24),
    ("12 bps when we buy and the same again when we sell.", 24),
    ("12 bps per transaction, so a round trip costs 24 bps.", 24),
    ("24 bps for getting in and out together", 24),
    ("24 bps covers the purchase and the sale", 24),
    ("24 bps in total for entry and exit", 24),
    ("The 24 bps are for the complete trade, opening and closing included.", 24),
    ("24 bps a round turn", 24),
    ("12 bps per side, not per round trip", 24),
    ("24 bps per round trip, not per side", 24),
    ("This is not a round-trip figure: 12 bps are charged on each transaction", 24),
    ("12 bps are paid on entry and once more on exit", 24),
    ("Each of the two transactions costs 12 bps", 24),
    ("Every purchase and every sale costs 12 bps", 24),
    ("A full round trip sets us back by 24 bps", 24),
    ("There and back it comes to 0.24 percent", 24),
    ("12 bps in each direction", 24),
    ("12 bps per execution, quotes from 2019", 24),
    ("24 bps, half of it at the entry and half at the exit", 24),
    ("12 bps one way, which makes 24 bps both ways together", 24),
    ("About 24 bps", (24, 48)),
    ("24 bps of trading costs, from quoted spreads", (24, 48)),
    ("24 bps per trade", (24, 48)),
    ("The 24 basis points include both the buy and the sell", 24),
    ("It costs 12 bps to get in. Getting out costs another 12 bps.", 24),
    ("We assumed 12 bps for every order we send, commission and slippage included", 24),
    ("12 bps at both ends", 24),
    ("Round-trip costs of 24 bps (12 bps on each side)", 24),
    ("Half-spread of 8 bps plus 4 bps commission, each charged twice per round trip", 24),
    ("24 bps once per event, with nothing more at the exit", 24),
    ("The cost is 12 bps, and a round trip pays it twice", 24),
    ("No fee is charged for closing. Opening costs 24 bps.", 24),
    ("12 bps are charged whenever a position is opened or closed", 24),
    ("The commission is per order and comes to 12 bps", 24),
    ("The 12 bps are the price of a single transaction; a round trip needs two", 24),
    ("24 bps all in, from the opening order to the closing one", 24),
    ("The figure of 24 bps is meant for both sides together", 24),
    ("6 bps for the spread and 6 bps for the commission, both on every order", 24),
]
SECOND = [
    ("We are charged 9 bps for every single execution, whichever way it goes.", 18),
    ("Per fill: 9 bps", 18),
    ("9 bps/side", 18),
    ("Each trip through the market, that is each order, costs 9 bps.", 18),
    ("The desk pays 9 bps going in and 9 bps coming out.", 18),
    ("Commission 4 bps and slippage 5 bps on every fill", 18),
    ("Nine tenths aside, the fee schedule says 0.09% on each purchase and on each sale", 18),
    ("You lose 9 bps crossing the spread to open and lose it again to close.", 18),
    ("Buying costs 9 bps; selling costs the same.", 18),
    ("Our cost model takes off 9 bps whenever shares change hands.", 18),
    ("Both the buy order and the sell order are charged 9 bps.", 18),
    ("The 9 bps fee applies to all orders, opening ones and closing ones", 18),
    ("9 bps, payable on the way in as well as on the way out", 18),
    ("It is 9 bps for one transaction, and we make two per event", 18),
    ("A flat 9 bps is deducted on entry. The exit is charged likewise.", 18),
    ("9 bps in and 9 bps out", 18),
    ("9 bps per leg, two legs per event", 18),
    ("18 bps for the pair of orders", 18),
    ("18 bps cover everything from the purchase to the sale", 18),
    ("The whole journey, in and back out, costs 18 bps", 18),
    ("18 bps is what one complete buy and sell costs", 18),
    ("18 bps round-turn commission", 18),
    ("Total cost of entering and leaving: 18 bps", 18),
    ("18 bps, counting the opening and the closing order together", 18),
    ("18 bps per event; this is not charged again at the exit", 18),
    ("The fee is paid only once, at the opening, and is 18 bps", 18),
    ("9 bps for each of the two orders, 18 bps in sum", 18),
    ("18 bps per completed trade", 18),
    ("18 bps for a roundtrip, never per order", 18),
    ("Not 18 bps each way but 18 bps for the round trip", 18),
    ("We do not pay 9 bps per round trip; we pay it on each leg", 18),
    ("18 bps, not to be doubled, since it already holds the exit", 18),
    ("The quoted spread is 18 bps, and we pay half of it on each side", 18),
    ("The full spread of 18 bps is lost over a round trip, half at each end", 18),
    ("9 bps of half-spread, no commission", 18),
    ("Costs were set to 18 bps", (18, 36)),
    ("18 bps, the average of dealer quotes in 2018", (18, 36)),
    ("We used 18 bps for each trade", (18, 36)),
    ("Transaction costs of 18 bps", (18, 36)),
    ("Trading fees: 0.18 percent of the notional", (18, 36)),
    ("18 bps on entry and exit", (18, 36)),
    ("Stamp duty of 10 bps on the purchase only and 4 bps commission on each order", 18),
    ("Slippage is 5 bps each way and the clearing fee is 8 bps per round trip", 18),
    ("9 bps charged by the exchange per matched order", 18),
    ("The trade costs 9 bps at the start and the same amount at the end", 18),
    ("9 bps a side", 18),
    ("9 bps, twice per event", 18),
    ("18 bps both ways combined", 18),
    ("18 bps for buying and selling taken together", 18),
    ("There is a 9 bps charge on each and every order", 18),
    ("The round trip costs double the 9 bps that one order costs", 18),
    ("Entry 9 bps, exit 9 bps", 18),
    ("9 bps each to buy and to sell", 18),
    ("In total 18 bps: 9 for the entry, 9 for the exit", 18),
]
THIRD = [
    ("Every order that reaches the market costs us 7 bps", 14),
    ("7 bps slippage per market order, no commission", 14),
    ("Expect to give up 7 bps on the opening trade and 7 bps on the closing trade.", 14),
    ("7 bps each for entry and exit", 14),
    ("We cross the spread at both ends, at 7 bps a time", 14),
    ("7 bps a time, two times per event", 14),
    ("7 bps per direction (buy or sell)", 14),
    ("Fees of 7 bps apply to purchases as well as to sales", 14),
    ("7 bps per share bought or sold", 14),
    ("The seven-basis-point fee, 0.07%, is due per execution", 14),
    ("0.07% on each transaction, thus 0.14% for a round trip", 14),
    ("The broker bills every ticket at 7 bps", 14),
    ("7 bps when the position is put on, and again 7 bps when it is taken off", 14),
    ("Half of the 14 bps spread is paid on each order", 14),
    ("14 bps to get in and out", 14),
    ("14 bps per round-trip trade", 14),
    ("14 bps is the sum of what the entry and the exit cost", 14),
    ("For one entry and one exit together we pay 14 bps", 14),
    ("14 bps (round trip), i.e. 7 bps one-way", 14),
    ("14 bps, with commission on both orders already in it", 14),
    ("14 bps is charged a single time per event, not on each order", 14),
    ("The all-in round-turn figure is 14 bps", 14),
    ("14 bps for opening and later closing one position", (14, 28)),
    ("14 bps of slippage", (14, 28)),
    ("An allowance of 14 bps was made for costs", (14, 28)),
    ("14 bps per trade, commissions included", (14, 28)),
    ("Costs of 14 bps are taken off the change of each event", 14),
    ("14 bps, from the 2017 fee table of the exchange", (14, 28)),
    ("Neither the entry nor the exit is free: each takes 7 bps", 14),
    ("7 bps is not the full cost but the cost of one side", 14),
    ("The cost of one side is 7 bps", 14),
    ("Per side 7 bps, per round trip 14 bps", 14),
    ("7 bps for each half of the round trip", 14),
    ("3 bps commission per order plus 8 bps for the spread over the round trip", 14),
    ("Impact of 5 bps per fill and a 4 bps fee per round trip", 14),
    ("7 bps, applied to both the buy and the sell", 14),
    ("7 bps go to the broker at each of the two trades", 14),
    ("The estimate, 14 bps, already counts the purchase and the sale", 14),
]


# Statements that a second reviewer wrote before looking at the reader, of those that the version for the first three lists had read wrongly or not at all.
REVIEWED = [
    ("Costs are 0.0010 of the notional per side.", 20),
    ("Costs are 0.0010 of the notional for a round trip.", 10),
    ("Trading is assumed to cost 0.0008 of traded value each way.", 16),
    ("We charge 15 bps when the position is opened and nothing when it is closed.", 15),
    ("8 basis points are subtracted once per trade for both the buy and the sell.", 8),
    ("To open and to close a position costs 24 bps in all.", 24),
    ("Cost per round trip: brokerage 10 bps, impact 4 bps.", 14),
    ("Per side: spread 4 bps, commission 1 bp.", 10),
    ("Spread 4 bps, commission 2 bps, both per side.", 12),
    ("Slippage 5 bps, commission 7 bps, each on both orders.", 24),
    ("12 bps + 12 bps for in and out.", 24),
    ("Single-trip cost 6 bps.", 12),
    ("For a complete in-and-out trade the desk quotes 21 bps.", 21),
    ("The full in-and-out costs us 17 bps.", 17),
    ("All costs for getting into and out of a position come to 23 bps.", 23),
    ("Costs were set to 8 bps for each trade leg.", 16),
    ("Trading costs: 15 bps per side; financing is ignored.", 30),
    ("We take 30 bps per round trip instead of the quoted 15 bps.", 30),
]


class Read(unittest.TestCase):
    studies = {}

    def said(self, cost, text):
        """"stop", "ask" or "fine" for an event study that charges this many basis points."""
        study = self.studies.setdefault(cost, support.events(12, cost=f"{cost / 100:.4f}", effect=5))
        found = [item["severity"] for item in checks._costs(*study, support.context(study[0], study[2], cost_basis=text)) if item["code"] in ("costs_wrong", checks.NOT_CHECKED)]
        return "stop" if checks.BLOCKER in found else "ask" if found else "fine"

    def expect(self, statements):
        for text, cost in statements:
            low, high = cost if isinstance(cost, tuple) else (cost, cost)
            right = "ask" if low != high else "fine"
            for charged, wanted in ((low / 2, "stop"), (low, right), (high, right), (2 * high, "stop")):
                with self.subTest(text=text, charged=charged):
                    self.assertEqual(self.said(charged, text), wanted)

    def test_first(self):
        self.expect(FIRST)

    def test_second(self):
        self.expect(SECOND)

    def test_third(self):
        self.expect(THIRD)

    def test_statements_of_a_reviewer(self):
        self.expect(REVIEWED)

    def test_a_count_is_no_amount(self):
        """"0.001 of the notional" is a fraction, and "3 of the amounts" is none."""
        self.assertEqual([item["high"] for item in cost_words.stated_costs("Costs are 0.001 of the notional. They fell in 3 of the value stocks.")], [0.001])

    def test_a_comma_joins_different_parts_and_not_a_part_inside_a_whole(self):
        for text, charged, wanted in (("Spread 10 bps, commission 5 bps, for each round trip", 15, "fine"), ("Per round trip: spread 10 bps, commission 5 bps", 10, "stop"),
                                      ("Spread and commission for a round trip: 15 bps, of which commission 5 bps", 15, "fine")):
            with self.subTest(text=text, charged=charged):
                self.assertEqual(self.said(charged, text), wanted)

    def test_both_readings_are_named(self):
        study = support.events(12, cost="0.24", effect=5)
        found, = [item for item in checks._costs(*study, support.context(study[0], study[2], cost_basis="24 bps from quoted spreads")) if item["code"] == "costs_wrong"]
        self.assertEqual((found["severity"], found["evidence"]["read_as"], found["evidence"]["right_if"], found["evidence"]["wrong_if"]), ("warning", "trip", 0.24, 0.48))
        for words in ("0.24", "0.48", "round trip", "every transaction"):
            self.assertIn(words, found["statement"])

    def test_the_plan_leaves_an_open_amount_to_the_basis(self):
        study = support.events(12, cost="0.24", effect=5)
        for plan, codes in (("Earlier studies had costs of 24 bps.", []), ("Earlier studies had costs of 24 bps on every order.", ["costs_wrong"]), ("Earlier studies had costs of 12 bps on every order.", [])):
            context = support.context(study[0], study[2], cost_basis="24 bps for a round trip", plan={"claim": "confirm", "effect_basis": plan})
            self.assertEqual([item["code"] for item in checks._costs(*study, context)], codes, plan)

    def test_a_portfolio_charges_each_unit_of_changed_weight(self):
        for text, charged, severities in (("5 bps on every order", 5, []), ("5 bps on every order", 2.5, ["blocker"]), ("10 bps for the way in and out together", 5, []), ("10 bps", 5, ["warning"]), ("10 bps", 10, []), ("10 bps", 2.5, ["blocker"])):
            study = support.panel("portfolio", 13, trade=repr(charged / 10_000), ic=0.3)
            found = [item["severity"] for item in checks._costs(*study, support.context(study[0], study[2], cost_basis=text)) if item["code"] == "costs_wrong"]
            self.assertEqual(found, severities, (text, charged))

    def test_parts_that_are_named_together_for_a_round_trip(self):
        """The words after the last part speak of the whole cost. For one side that stays open, because a spread is often given for both."""
        for text, charged, wanted in (("9 bps spread and 6 bps commission for a round trip", 15, "fine"), ("9 bps spread and 6 bps commission for a round trip", 7.5, "stop"), ("9 bps spread and 6 bps commission for a round trip", 30, "stop"),
                                      ("Slippage of 9 bps plus fees of 6 bps per round trip", 15, "fine"), ("6 bps commission per order plus 3 bps spread for the round trip", 15, "fine"), ("6 bps commission per order plus 3 bps spread for the round trip", 9, "stop")):
            with self.subTest(text=text, charged=charged):
                self.assertEqual(self.said(charged, text), wanted)

    def test_the_words_of_each_amount(self):
        for text, paid in (("12 bps each way", ["side"]), ("12 bps", [None]), ("24 bps a round trip", ["trip"]), ("12 bps on each side, so 24 bps for a round trip", ["side", "trip"]),
                           ("8 bps for the spread and 4 bps commission each way", [None, "side"]), ("8 bps for the spread and 4 bps commission, both each way", ["side", "side"])):
            self.assertEqual([item["paid"] for item in cost_words.stated_costs(text)], paid, text)


if __name__ == "__main__":
    unittest.main()
