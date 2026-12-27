"""Promises of README.md, of the guides in skills/ and of docs/chatgpt.md, docs/claude.md and docs/cursor.md that had no test.

ACCEPTED and REFUSED were written before the word lists of kit/scope.py were read. SIGNALS, FORMS, SHARES and TOPICS came later: SIGNALS
names what the rows of ACCEPTED rank by, and SHARES looks for a second fault. The expected answer always comes from the guides.
"""
from contextlib import closing, redirect_stdout
from decimal import Decimal
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

import panel_support
import spec_support  # Takes the settings of this machine out of the environment.
from kit import engine, profiles, scope, specification
from kit.store import read
from recipes import paired_event_change

ROOT = spec_support.ROOT
ALL = tuple(scope.ASSET_CLASSES)
RECIPES = {"event": "index-options", "portfolio": "portfolio_rebalance", "prediction": "prediction_rank"}
UNITS = {"event": "percentage points", "portfolio": "percentage points per period", "prediction": "rank correlation"}

# Study type, question, universe and metric. What is measured is what a traded instrument does, so all of this is finance.
ACCEPTED = (
    # event
    ("event", "Do shares of ski resort operators fall after a week without snow?", "Listed ski resort operators", "Five-day share return minus a matched control"),
    ("event", "After a hurricane makes landfall, do property insurers lose value against other insurers?", "US-listed property insurers", "Ten-day abnormal return"),
    ("event", "Does the implied volatility of airline options rise after a volcanic eruption closes airspace?", "Options on listed airlines", "Change in 30-day implied volatility"),
    ("event", "Do orange juice futures rise after a frost warning in Florida?", "Orange juice futures", "Two-day futures return"),
    ("event", "When a drug maker reports a failed clinical trial, do its rivals' shares gain?", "US-listed drug makers", "Three-day excess return over the sector"),
    ("event", "Do shares of a football club fall after it loses a match?", "Listed European football clubs", "Next-day share return minus the local index"),
    ("event", "How do hospital stocks react when a measles outbreak is declared?", "US-listed hospital operators", "Five-day return against matched stocks"),
    ("event", "Do bond spreads of a utility widen after a wildfire near its power lines?", "Bonds of US utilities", "Change in credit spread in basis points"),
    ("event", "Does a dock strike lower the shares of retailers that import most?", "US-listed retailers", "Ten-day return minus matched retailers"),
    ("event", "Does the currency of a country weaken after a surprise election result?", "Emerging-market currencies against the US dollar", "One-week currency return"),
    ("event", "Do shares of carmakers fall after a safety recall that involves injuries?", "Listed carmakers", "Five-day return minus matched carmakers"),
    ("event", "Do restaurant chains lose value after a food poisoning report?", "US-listed restaurant chains", "Twenty-day abnormal return"),
    ("event", "Do bid-ask spreads widen in a company's stock after its chief executive dies?", "US-listed companies", "Change in the bid-ask spread"),
    ("event", "Do natural gas futures rise when a cold wave is forecast for the northeast?", "Natural gas futures", "Three-day futures return"),
    ("event", "Do shares of video game makers rise after a new game gets good reviews from players?", "Listed video game publishers", "Five-day return minus the sector"),
    ("event", "Does trading volume in brewery stocks rise during the World Cup?", "Listed brewers", "Change in daily trading volume"),
    ("event", "Do university hospital bonds lose value when nurses go on strike?", "US municipal bonds of hospitals", "Five-day price change"),
    ("event", "Does a cyber attack on a company lower its share price more when customers' data is stolen?", "US-listed companies", "Five-day abnormal return"),
    ("event", "Do shipping stocks rise when a canal is blocked?", "Listed container shipping companies", "Ten-day return minus the market index"),
    ("event", "Do wheat futures rise after satellite pictures show drought in the plains?", "Wheat futures", "Five-day futures return"),
    # portfolio
    ("portfolio", "Does holding power companies in regions with the hottest weather pay after costs?", "US-listed electric utilities", "Monthly portfolio return after costs"),
    ("portfolio", "Do countries with rising port traffic have better stock indexes in the next month?", "Country equity index futures", "Monthly long-short return after costs"),
    ("portfolio", "Rank currencies by the change in the unemployment rate and hold the best three. Does it earn a return?", "G10 currencies", "Monthly return after costs"),
    ("portfolio", "Do stocks of firms with the most satisfied employees beat the others?", "US-listed companies", "Monthly long-short return"),
    ("portfolio", "Do retailers whose websites gain visitors outperform those that lose visitors?", "US-listed retailers", "Weekly long-short return after costs"),
    ("portfolio", "Rank country bonds by the share of old people in the population. Do the youngest countries win?", "Government bonds of 20 countries", "Quarterly long-short return"),
    ("portfolio", "Do drug makers with more patients in running trials earn more over the next quarter?", "Listed drug makers", "Quarterly return of the top minus the bottom group"),
    ("portfolio", "Rank commodity futures by rainfall in the growing regions and hold the driest.", "Agricultural commodity futures", "Monthly futures return after costs"),
    ("portfolio", "Does a portfolio of firms with low carbon emissions beat one with high emissions?", "European listed companies", "Monthly return difference after costs"),
    ("portfolio", "Sort countries by electricity use and hold the stock markets where it grows fastest.", "Country stock index funds", "Monthly portfolio return"),
    ("portfolio", "Do real estate trusts in cities with falling crime earn more?", "US-listed real estate investment trusts", "Quarterly long-short return"),
    ("portfolio", "Rank airlines by the number of passengers carried last month. Does the top half win?", "Listed airlines", "Monthly return of the long-short portfolio"),
    ("portfolio", "Does buying coins with the most active developers pay?", "Top 50 cryptocurrencies", "Weekly return after costs"),
    ("portfolio", "Do sports betting stocks rise in months with more televised matches?", "Listed betting companies", "Monthly portfolio return minus the index"),
    ("portfolio", "Does holding currencies of countries with calm politics earn more than holding those with unrest?", "Emerging-market currencies", "Monthly long-short currency return"),
    ("portfolio", "Rank food producers by the spread of bird flu near their farms and sell the worst hit.", "Listed poultry and egg producers", "Weekly long-short return after costs"),
    ("portfolio", "Do firms that hire the most graduates have better returns in the next year?", "Listed companies in Japan", "Annual return of the top minus the bottom fifth"),
    ("portfolio", "Rank countries by industrial production growth and hold their equity futures.", "Equity index futures of 15 countries", "Monthly return after costs"),
    ("portfolio", "Does a portfolio of stocks picked by the mood of social media posts make money?", "US large-cap stocks", "Daily portfolio return after costs"),
    ("portfolio", "Do companies in towns with better schools have higher stock returns?", "US-listed small companies", "Monthly long-short return"),
    # prediction
    ("prediction", "Does the count of ships waiting at ports order next month's returns of freight stocks?", "Listed freight companies", "Rank correlation with the next month's return"),
    ("prediction", "Do night lights seen from space predict which country's stock market does best?", "Country equity indexes", "Rank correlation with the next quarter's index return"),
    ("prediction", "Does the number of flu cases predict returns of pharmacy stocks?", "Listed pharmacy chains", "Rank correlation of the score and the next week's return"),
    ("prediction", "Can the temperature forecast rank power futures by their next-week price change?", "Regional electricity futures", "Rank correlation with next-week futures return"),
    ("prediction", "Do app downloads rank internet stocks by next-month return?", "Listed internet companies", "Rank correlation with next-month return"),
    ("prediction", "Does inflation surprise rank currencies by their later return?", "G10 currencies", "Rank correlation with the one-month currency return"),
    ("prediction", "Does the poll lead of the governing party order the later returns of government bonds?", "Government bonds of 12 countries", "Rank correlation with one-month bond return"),
    ("prediction", "Do worker injuries per site predict which mining stocks do worst?", "Listed mining companies", "Rank correlation with next-quarter stock return"),
    ("prediction", "Does soil moisture rank grain futures by their return over the next month?", "Corn, wheat and soybean futures", "Rank correlation with next-month futures return"),
    ("prediction", "Does the share of students who search for a brand predict the stock of its owner?", "Listed consumer brands", "Rank correlation with next-month stock return"),
    ("prediction", "Do consumer confidence scores order the later returns of country equity funds?", "Country exchange-traded funds", "Rank correlation with next-month fund return"),
    ("prediction", "Does electricity use by factories rank industrial metals by later price change?", "Industrial metals futures", "Rank correlation with next-month price change"),
    ("prediction", "Does the number of hospital admissions rank health insurers by next-month return?", "US-listed health insurers", "Rank correlation with next-month return"),
    ("prediction", "Can road traffic near shops predict the returns of retail stocks?", "US-listed retailers", "Rank correlation with the return after the count"),
    ("prediction", "Does GDP growth rank country bond markets by the next quarter's return?", "Government bonds of 20 countries", "Rank correlation with next-quarter bond return"),
    ("prediction", "Do wins of sponsored teams predict the shares of sportswear makers?", "Listed sportswear makers", "Rank correlation with next-week share return"),
    ("prediction", "Does pollen count order the later returns of allergy drug makers?", "Listed drug makers", "Rank correlation with next-week return"),
    ("prediction", "Does the tone of a central bank speech rank rate futures by later price change?", "Interest rate futures", "Rank correlation with the next-day futures return"),
    ("prediction", "Do active wallet addresses rank crypto tokens by next-week return?", "Top 40 crypto tokens", "Rank correlation with next-week return"),
    ("prediction", "Does wind speed at wind farms predict the volatility of power stocks?", "Listed wind power producers", "Rank correlation with next-week realized volatility"),
)

# The same fields. Nothing traded is measured.
REFUSED = (
    ("event", "Does blood pressure of patients fall after they start a low-salt diet?", "US equities", "Change in systolic blood pressure"),
    ("event", "Do pupils sleep longer after school starts one hour later?", "Pupils of 30 schools", "Change in hours of sleep"),
    ("event", "Does the number of road accidents fall after a speed limit is lowered?", "City streets in Sweden", "Change in accidents per month"),
    ("event", "Do bees leave the hive more often after rain?", "Bee hives in three valleys", "Change in flights per hour"),
    ("event", "Does a new checkout page raise the share of visitors who finish an order?", "Visitors of a web shop", "Change in conversion rate"),
    ("event", "Do football players run less after a red card?", "Players of the first division", "Change in distance run per minute"),
    ("event", "Does river water get warmer after a dam is built?", "Rivers in Norway", "Change in water temperature"),
    ("event", "Do nurses take fewer sick days after a shift change?", "Nurses of two hospitals", "Change in sick days per month"),
    ("event", "Does the crash rate of an app fall after an update?", "Users of a phone app", "Change in crashes per session"),
    ("event", "Do voters trust the government less after a scandal?", "Voters in five countries", "Change in the trust score of a survey"),
    ("event", "Does a tax on sugar lower the weight of children?", "Children in primary schools", "Change in body mass index"),
    ("event", "Do whales dive deeper after a ship passes?", "Humpback whales", "Change in dive depth in metres"),
    ("event", "Does the unemployment rate fall after a minimum wage is raised?", "US counties", "Change in the unemployment rate"),
    ("event", "Do stock traders have a higher heart rate after a market crash?", "Traders at one bank", "Change in heart rate"),
    ("portfolio", "Which mix of vegetables gives the highest harvest per field?", "Farm fields in Kenya", "Harvest in tonnes per hectare"),
    ("portfolio", "Does a set of the ten best teachers raise exam marks?", "Teachers of a district", "Mean exam mark"),
    ("portfolio", "Which group of vaccines protects old people best?", "People over 70", "Infections per thousand people"),
    ("portfolio", "Does choosing players by sprint speed win more matches?", "Players of a handball league", "Share of matches won"),
    ("portfolio", "Which selection of trees stores the most carbon?", "Forest plots in Brazil", "Tonnes of carbon per hectare"),
    ("portfolio", "Does a bundle of three exercises lower back pain?", "Office workers with back pain", "Pain score after eight weeks"),
    ("portfolio", "Which bus routes should run more often to shorten waiting?", "Bus routes in Madrid", "Mean waiting time in minutes"),
    ("portfolio", "Does picking servers by free memory lower response time?", "Servers of a data centre", "Response time in milliseconds"),
    ("portfolio", "Which combination of drugs lowers cholesterol most?", "Patients with high cholesterol", "Cholesterol in milligrams per decilitre"),
    ("portfolio", "Do classes with fewer pupils learn to read faster?", "Primary school classes", "Reading score"),
    ("portfolio", "Which set of recipes do guests rate highest?", "Guests of a canteen", "Mean rating from one to ten"),
    ("portfolio", "Does planting the seeds with the largest size give taller plants?", "Sunflower seeds", "Plant height in centimetres"),
    ("prediction", "Does age predict how long patients stay in hospital?", "Patients of a clinic", "Rank correlation with days in hospital"),
    ("prediction", "Do cloud pictures predict rainfall on the next day?", "Weather stations in India", "Rank correlation with millimetres of rain"),
    ("prediction", "Does the number of words a child knows predict later school marks?", "Children aged four", "Rank correlation with marks at age ten"),
    ("prediction", "Can typing speed predict the number of software bugs?", "Programmers of one company", "Rank correlation with bugs per month"),
    ("prediction", "Does wingspan predict how far a bird migrates?", "Songbirds of Europe", "Rank correlation with kilometres flown"),
    ("prediction", "Do poll results predict the vote share of parties?", "Parties in German elections", "Rank correlation with the vote share"),
    ("prediction", "Does training load predict injuries of runners?", "Marathon runners", "Rank correlation with injuries in the next month"),
    ("prediction", "Does ocean temperature predict the number of storms?", "Ocean regions", "Rank correlation with storms per season"),
    ("prediction", "Do page views predict how long readers stay on a news site?", "Articles of a news site", "Rank correlation with minutes read"),
    ("prediction", "Does the age of a pipe predict when it leaks?", "Water pipes of a city", "Rank correlation with leaks per year"),
    ("prediction", "Does the distance to a star predict its brightness?", "Stars of one catalogue", "Rank correlation with brightness"),
    ("prediction", "Do sleep hours predict the test score of students?", "Students of a university", "Rank correlation with the test score"),
    ("prediction", "Does GDP growth predict life expectancy?", "Countries of the world", "Rank correlation with life expectancy"),
    ("prediction", "Does the size of a brain area predict memory in old people?", "Volunteers over 65", "Rank correlation with a memory score"),
)

# What each portfolio and prediction study above ranks by, in the same order.
SIGNALS = (
    "mean temperature", "port traffic", "unemployment rate", "employee satisfaction", "website visitors", "share of old people", "patients in trials", "rainfall",
    "carbon emissions", "electricity use", "crime rate", "passengers carried", "active developers", "televised matches", "political unrest", "bird flu cases",
    "graduates hired", "industrial production growth", "mood of social media posts", "school test scores",
    "ships waiting at ports", "night lights", "flu infection rate", "temperature forecast", "app downloads", "inflation surprise", "poll lead", "worker injuries", "soil moisture",
    "students searching for the brand", "consumer confidence", "factory electricity use", "hospital admissions", "road traffic", "GDP growth", "team wins", "pollen count",
    "tone of the speech", "active wallet addresses", "wind speed",
)
FORMS = (
    ("question", "Rank {universe} by {signal}. Does the top third earn more than the bottom third?"),
    ("question", "Does {signal} predict the later return of {universe}?"),
    ("hypothesis", "The first by {signal} return more later than the last."),
    ("test", "Sort the instruments by {signal} at each decision and compare the later returns."),
)

# Name and scope of a topic that says what trades, and the market that it names.
TOPICS = (
    ("Takeovers", "Listed shares around takeover bids", "equities"), ("Index changes", "US-listed companies that join an index", "equities"),
    ("Company bonds", "Corporate bond spreads after rating changes", "credit"), ("Grain weather", "Wheat futures and corn futures after dry weeks", "commodities"),
    ("Auctions", "Treasury futures around auctions", "rates"), ("Central banks", "Exchange rates after rate decisions", "fx"),
    ("Stock options", "Options on single stocks before earnings", "listed-options"), ("Fear", "VIX futures after large falls", "volatility-futures"),
    ("Coins", "Bitcoin and ethereum spot prices", "crypto"), ("Funds", "Exchange-traded funds at the month end", "etfs"),
    ("Shop visits", "Do visitors of shops foretell the share prices of retailers?", "equities"), ("Clinical trials", "Stock returns of drug makers and the patients in their trials", "equities"),
)

# Universe or population of a study of shares. The quantity beside the companies is only how they were chosen or ranked.
SHARES = (
    ("US-listed airlines", "Airlines that do not hedge crude oil"),
    ("US-listed exporters", "Exporters ranked by their exposure to exchange rates"),
    ("US-listed homebuilders", "Homebuilders ranked by how much they react to the yield curve"),
    ("US-listed gold miners, ranked by their cost against the gold price", ""),
    ("Listed food producers whose costs follow wheat prices", ""),
    ("Listed companies with bonds that trade at high credit spreads", ""),
    ("US-listed banks", "Banks sorted by the share of government bonds they own"),
    ("Listed payment companies", "Companies sorted by how much bitcoin they hold"),
    ("US-listed insurers", "Insurers sorted by their use of credit default swaps"),
    ("Listed travel companies", "Companies sorted by the share of sales in foreign currencies"),
    ("US-listed trucking companies", "Companies sorted by the number of trucks and drivers"),
    ("US-listed hospital operators", "Operators sorted by the number of beds"),
    ("Listed car makers", "Makers sorted by the share of electric cars they sell"),
    ("US-listed utilities", "Utilities sorted by the age of their power plants"),
)

# Ordinary measures of each kind that analysis-recipe names, each with a unit in which people state it.
MEASURES = (
    ("abnormal return", "percentage points"), ("five-day excess return", "percent"), ("log return", "basis points"), ("change in the share price", "dollars"),
    ("price gap at the open", "percent"), ("premium over the offer price", "percent"), ("bid-ask spread", "cents"), ("bid-ask spread", "basis points"),
    ("credit spread", "basis points"), ("yield to maturity", "basis points"), ("implied volatility", "IV points"), ("realized volatility", "percentage points"),
    ("30-day volatility", "percent"), ("volatility skew", "volatility points"), ("trading volume", "shares"), ("share turnover", "percent"),
    ("open interest", "contracts"), ("order book liquidity", "dollars"), ("market depth", "shares"), ("dollar volume", "USD"),
)


def design(kind, question, universe, metric, unit=None, **more):
    """A design as it is saved: the installed method of its study type with this measure."""
    method = {**read(ROOT / "recipes" / f"{RECIPES[kind]}.json"), "measure": metric}
    return {"question": question, "universe": universe, "metric": metric, "unit": unit or UNITS[kind], "analysis_method": method, **more}


def answer(request, assets=ALL):
    """None if the scope takes this design, or the refusal."""
    try:
        scope.check(request, assets)
    except scope.ScopeError as refusal:
        return f"{refusal.code}: {refusal}"
    return None


class Finance(unittest.TestCase):
    """README.md: "Jarvis takes new research about financial markets only. The market comes from the topic and from the universe you state"."""

    def test_the_tables_are_large_and_cover_every_study_type(self):
        """README.md: "a paired event study, a rebalanced portfolio or a rank prediction". A table that lost rows would prove less."""
        self.assertEqual((len(set(ACCEPTED)), len(set(REFUSED)), len(SIGNALS)), (60, 40, 40))
        self.assertEqual({row[0] for row in ACCEPTED}, {row[0] for row in REFUSED})
        self.assertEqual({row[0] for row in ACCEPTED}, set(RECIPES))

    def test_a_study_of_traded_instruments_is_accepted_whatever_the_signal(self):
        """README.md: "The market comes from the topic and from the universe you state". The signal may come from anywhere."""
        for kind, question, universe, metric in ACCEPTED:
            with self.subTest(question, study_type=kind):
                self.assertIsNone(answer(design(kind, question, universe, metric)))

    def test_a_study_of_anything_else_is_refused(self):
        """README.md: "A question about something else, such as patients' blood pressure, is refused". It is refused before a method is chosen too."""
        for kind, question, universe, metric in REFUSED:
            for name, request in (("with a method", design(kind, question, universe, metric)), ("idea only", {"question": question, "universe": universe, "metric": metric})):
                with self.subTest(question, study_type=kind, form=name):
                    self.assertIsNotNone(answer(request), "it was accepted")

    def test_an_instrument_may_be_ranked_by_any_quantity(self):
        """skills/analysis-recipe: "Holding what a score picks earns a return after costs" and "A score orders later outcomes". Neither limits the score."""
        for (kind, _, universe, metric), signal in zip((row for row in ACCEPTED if row[0] != "event"), SIGNALS):
            for field, form in FORMS:
                text = form.format(universe=universe, signal=signal)
                with self.subTest(text, study_type=kind, field=field):
                    self.assertIsNone(answer(design(kind, "Does the ranking pay?", universe, metric, **{field: text})
                                             if field != "question" else design(kind, text, universe, metric)))

    def test_a_mechanism_may_name_the_signal(self):
        """skills/research-framing: the clause "mechanism" is a "statement: text" of the idea, so it names what the score holds."""
        for (kind, _, universe, metric), signal in zip((row for row in ACCEPTED if row[0] != "event"), SIGNALS):
            said = {"mechanism": {"kind": "statement", "text": f"The market learns of {signal} only weeks later."}}
            with self.subTest(signal, study_type=kind):
                self.assertIsNone(answer(design(kind, "Does the ranking pay?", universe, metric, specification=said)))

    def test_a_topic_whose_scope_names_its_instruments_needs_no_market(self):
        """skills/jarvis-create-topic: "Without it, Jarvis reads the market from `base_topic` or a scope that names its instruments"."""
        with TemporaryDirectory() as folder:
            for number, (name, about, market) in enumerate(TOPICS):
                with self.subTest(name, scope=about):
                    try:
                        found = profiles.create_topic(Path(folder), f"topic-{number}", name, about)["market"]
                    except ValueError as refusal:
                        self.fail(f"it was refused: {refusal}")
                    self.assertIn(market, found)

    def test_a_column_may_have_the_name_of_its_signal(self):
        """skills/analysis-recipe: "set every column to its name in the data". A score column is named after what it holds."""
        for (kind, question, universe, metric), signal in zip((row for row in ACCEPTED if row[0] != "event"), SIGNALS):
            column = signal.lower().replace(" ", "_")
            request = design(kind, "Does the ranking pay?", universe, metric)
            method = request["analysis_method"]
            request["analysis_method"] = {**method, "score": {"kind": "column", "column": column},
                                          "required_inputs": [column if name == "score" else name for name in method["required_inputs"]]}
            with self.subTest(column, study_type=kind):
                self.assertIsNone(answer(request))

    def test_how_the_shares_were_chosen_does_not_change_their_market(self):
        """README.md: "The market comes from the topic and from the universe you state, such as "US-listed airlines"". Oil in the text makes them no commodity."""
        for universe, population in SHARES:
            for market in (None, ["equities"]):  # README.md: "You can also set `market`, a list of asset classes within the topic's market."
                with self.subTest(universe, population=population, market=market):
                    request = design("portfolio", "Do the first in this ranking earn more than the last?", universe, "Monthly return after costs", population=population,
                                     **({"market": market} if market else {}))
                    self.assertIsNone(answer(request, scope.TOPIC_ASSETS["equity-events"]))

    def test_the_known_example_is_refused_under_every_study_type(self):
        """README.md: "patients' blood pressure, is refused even when its universe says "US equities""."""
        for kind in RECIPES:
            with self.subTest(kind):
                found = answer(design(kind, "Does the new diet lower patients' blood pressure?", "US equities", "Monthly return"))
                self.assertRegex(found or "", "^subject: ")

    def test_every_kind_of_market_measure_is_accepted(self):
        """skills/analysis-recipe: "The metric has to be a kind of return, price, spread, volatility or liquidity"."""
        for metric, unit in MEASURES:
            with self.subTest(metric, unit=unit):
                self.assertIsNone(answer(design("event", "What happens after the news?", "US-listed companies", metric, unit)))
        for metric in ("number of employees", "customer satisfaction", "carbon emissions", "revenue growth forecast error"):
            with self.subTest(refused=metric):
                self.assertRegex(answer(design("event", "What happens after the news?", "US-listed companies", metric)) or "", "^measure: ")

    def test_each_named_kind_of_market_can_be_the_market_of_a_topic(self):
        """README.md lists what can trade: "equities, etfs, equity-indexes, listed-options, volatility-futures, commodities, rates, credit, fx or crypto"."""
        named = "equities etfs equity-indexes listed-options volatility-futures commodities rates credit fx crypto".split()
        with TemporaryDirectory() as folder:
            for market in named:
                with self.subTest(market):
                    topic = profiles.create_topic(Path(folder), "t-" + market, "Topic " + market, "A test of " + market, market=[market])
                    self.assertEqual(topic["market"], [market])
                    saved = profiles.create_profile(Path(folder), "t-" + market, {"question": f"Do the losers of last month in {market} recover?", "market": [market]}, "o-" + market)
                    self.assertEqual(saved["research"]["market"], [market])


class Signs(unittest.TestCase):
    def test_turning_the_sign_of_the_score_holds_the_opposite(self):
        """skills/analysis-recipe: "The higher score is always held long. For the opposite, turn the sign: `0 - $name`"."""
        rows = panel_support.panel(periods=14, seed=11, edge=0.02)
        for row in rows:  # Without costs one book is exactly the other turned round.
            row.update(trade_cost="0", hold_cost="0")
        for weighting in ({"kind": "long_short", "per_side": 2}, {"kind": "sign"}):
            results = []
            for text in ("$score", "0 - $score"):
                method = panel_support.settings("portfolio", weighting=weighting, score={"kind": "formula", "formula": text}, score_inputs=["score"])
                results.append(Decimal(panel_support.run(method, rows)["mean_excess_change"]))
            with self.subTest(weighting["kind"]):
                self.assertGreater(results[0], 0, "a higher score goes with a higher return in these rows")
                self.assertAlmostEqual(results[0], -results[1], places=15)

    def test_a_score_whose_sign_is_turned_predicts_the_opposite(self):
        """skills/analysis-recipe, the same sentence for a prediction."""
        rows = panel_support.panel(periods=14, seed=12, kind="prediction", edge=0.02)
        results = [Decimal(panel_support.run(panel_support.settings("prediction", score={"kind": "formula", "formula": text}, score_inputs=["score"]), rows)["mean_excess_change"])
                   for text in ("$score", "0 - $score")]
        self.assertGreater(results[0], 0)
        self.assertAlmostEqual(results[0], -results[1], places=15)

    def test_an_expected_fall_is_tested_with_swapped_columns(self):
        """skills/research-framing: "If a fall is expected, swap the `before` and `after` columns and turn the sign of the control in the data"."""
        rows = [{"event_id": str(number), "cohort": "one", "first": str(10 + number), "second": str(8 + number % 3), "control": control, "turned": turned}
                for number, (control, turned) in enumerate((("0.5", "-0.5"), ("-0.25", "0.25"), ("0", "0"), ("1", "-1"), ("-2", "2")))]
        means = []
        for before, after, control in (("first", "second", "control"), ("second", "first", "turned")):
            method = {"module": "paired_event_change", "measure": "share price", "before": before, "after": after, "benchmark": {"kind": "matched_control", "name": "Peers", "column": control}}
            means.append(Decimal(paired_event_change.evaluate({"question": "Q", "unit": "dollars", "risk": "R", "data_decisions": [], "analysis_method": method}, rows)["mean_excess_change"]))
        self.assertLess(means[0], 0)
        self.assertEqual(means[0], -means[1])


class Clauses(unittest.TestCase):
    def test_only_the_marked_clauses_have_to_be_typed(self):
        """skills/research-framing: "A clause can also be `not_applicable` or `judgement` with a `reason`, but not those marked *"."""
        guide = (ROOT / "skills/research-framing/SKILL.md").read_text(encoding="utf-8")
        common, _, rest = guide.partition("## The specification")[2].partition("## A protocol")[0].partition("**Event** studies")
        event, _, panel = rest.partition("**Portfolio** and **prediction** studies")
        stars = [{cell.strip().rstrip("*"): cell.strip().endswith("*") for line in part.splitlines() if line.startswith("| ") for cell in line.split("|")[1].split(",")} for part in (common, event, panel)]
        method = read(ROOT / "recipes/index-options.json")
        brief = spec_support.request_for(spec_support.example())
        self.assertIsNone(specification.conflicts(spec_support.example(), {**brief, "analysis_method": method}, method), "the example has to fit first")
        studies = [("event", spec_support.example(), {**brief, "analysis_method": method}, method)]
        for kind in ("portfolio", "prediction"):
            settings = panel_support.settings(kind)
            typed = panel_support.specification(settings)
            studies.append((kind, typed, panel_support.request(settings, typed), settings))
        for kind, typed, request, settings in studies:
            marked = {**stars[0], **stars[1 if kind == "event" else 2]}
            for name in set(typed) - {"study_type"}:
                for untyped in ("not_applicable", "judgement"):
                    found = specification.conflicts({**typed, name: {"kind": untyped, "reason": "A person looks at it."}}, request, settings)
                    with self.subTest(name, study_type=kind, kind=untyped):
                        self.assertEqual(found is not None, marked[name], found)


class Records(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name)

    def test_the_idea_that_was_saved_last_comes_first(self):
        """README.md: "`jarvis_list_profiles` returns a short summary of each idea, most recently saved first". A new revision is a save."""
        ids = {}
        for name, question in (("a", "Do airlines drift after earnings?"), ("b", "Do banks gap after a stress test?"), ("c", "Do miners reverse after a strike?")):
            ids[name] = profiles.create_profile(self.state, "equity-events", {"question": question, "universe": "US-listed companies"}, name)["profile_id"]
            time.sleep(0.03)
        order = lambda: [next(name for name, one in ids.items() if one == item["profile_id"]) for item in profiles.list_profiles(self.state)]
        self.assertEqual(order(), ["c", "b", "a"])
        profiles.revise_profile(self.state, ids["a"], {"window": "Ten sessions"}, 1, "later")
        self.assertEqual(order(), ["a", "c", "b"])
        self.assertEqual(profiles.list_profiles(self.state)[0]["revision"], 2)

    def test_an_approval_without_a_name_is_labelled_researcher(self):
        """README.md: "The reviewer label defaults to `Researcher` when omitted". In the chat tool and in the terminal command that README.md shows."""
        import server
        self.enterContext(patch.dict(os.environ, {"JARVIS_STATE_DIR": str(self.state)}))
        def terminal(draft, fingerprint):
            with patch.object(sys, "argv", ["server.py", "approve", draft, "--hash", fingerprint]), redirect_stdout(io.StringIO()):
                server.main()

        for number, (name, decide) in enumerate((("chat", server.jarvis_approve_brief), ("terminal", terminal))):
            request = {**read(ROOT / "examples/equity-request.json"), "question": f"Do shares drift after event {number}?", "hypothesis": f"They drift after event {number}.",
                       "window": f"{number + 2} sessions after the event"}
            draft = engine.operate(self.state, "framing", request=request, operation_id=name, topic="equity-events")
            decide(draft["run_id"], draft["output"]["brief_sha256"])
            with self.subTest(name):
                with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db:
                    approved, = db.execute("SELECT status, output FROM runs WHERE action='approve' AND parent=?", (draft["run_id"],)).fetchall()
                self.assertEqual((approved[0], json.loads(approved[1])["reviewer"]), ("ok", "Researcher"))

    def test_a_setting_that_was_cleared_can_be_stated_again_and_one_that_was_left_out_stays(self):
        """README.md: "A stated idea setting overrides the topic default ... To clear an inherited setting, revise the profile with that setting blank"."""
        profiles.create_topic(self.state, "desk", "Desk", "Listed shares", defaults={"risk": "Sector overlap", "window": "Five sessions"}, market=["equities"])
        saved = profiles.create_profile(self.state, "desk", {"question": "Do airlines drift after earnings?", "universe": "US-listed airlines", "window": "Two sessions"}, "one")
        self.assertEqual((saved["research"]["risk"], saved["research"]["window"]), ("Sector overlap", "Two sessions"))
        steps = (({"risk": " "}, "", "Two sessions"), ({"window": "Ten sessions"}, "", "Ten sessions"), ({"risk": "Few events"}, "Few events", "Ten sessions"))
        for revision, (change, risk, window) in enumerate(steps, 1):
            saved = profiles.revise_profile(self.state, saved["profile_id"], change, revision, f"step-{revision}")
            with self.subTest(change):
                self.assertEqual(((saved["research"]["risk"] or "").strip(), saved["research"]["window"]), (risk, window))


if __name__ == "__main__":
    unittest.main()
