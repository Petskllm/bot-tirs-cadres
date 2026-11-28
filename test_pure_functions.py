"""Tests unitaires déterministes des helpers métier sans réseau ni stockage."""
import importlib
import os
import unittest
from unittest.mock import patch

import api_football_validation as api_validation
from api_only_stats import extract
import backtest_bzzoiro as backtest
import tracking
import bot_sportapi
import sportapi_provider as sportapi
from model_rules import (
    cards_market_key,
    cards_selection_label,
    is_attacking_player,
    is_confirmed_lineup,
    lineup_starter_ids,
    resolve_player_lineup,
    select_cards_markets,
    select_player_sot,
    select_team_sot,
)
from tracking import _bucket, _number, _prediction_key, _won
from telegram_message import build_telegram_messages


class TrackingPureFunctionsTests(unittest.TestCase):
    def test_number_accepts_numeric_strings_and_rejects_invalid_values(self):
        self.assertEqual(_number("3.5"), 3.5)
        self.assertEqual(_number(2), 2.0)
        self.assertIsNone(_number(None))
        self.assertIsNone(_number("n/a"))

    def test_bucket_clamps_and_formats_probability(self):
        self.assertEqual(_bucket(0.0), "00-09%")
        self.assertEqual(_bucket(0.47), "40-49%")
        self.assertEqual(_bucket(1.0), "90-99%")
        self.assertEqual(_bucket(-2), "00-09%")

    def test_won_resolves_market_side_and_direction(self):
        actuals = {"total_tirs": 27.0, "home_sot": 4.0, "away_sot": 3.0, "cartons": 4.0,
                   "players": {"p-1": 2.0}}
        row = {"market": "total_tirs", "line": 26.5, "direction": "over"}
        self.assertEqual(_won(row, actuals), (27.0, True))
        self.assertEqual(_won({**row, "direction": "under"}, actuals), (27.0, False))
        self.assertEqual(_won({"market": "tirs_cadres_equipe", "line": 3.5,
                               "side": "home"}, actuals), (4.0, True))
        self.assertEqual(_won({"market": "tirs_cadres_joueur", "line": 1.5,
                               "player_id": "p-1"}, actuals), (2.0, True))
        self.assertEqual(_won({"market": "cartons_over_3_5", "line": 3.5,
                               "direction": "over"}, actuals), (4.0, True))
        self.assertEqual(_won({"market": "cartons_under_4_5", "line": 4.5,
                               "direction": "under"}, actuals), (4.0, True))

    def test_won_reports_unsettleable_rows(self):
        self.assertEqual(_won({"market": "unknown", "line": 1}, {}), (None, None))
        self.assertEqual(_won({"market": "corners"}, {"corners": 8}), (None, None))
        self.assertEqual(_won({"market": "corners", "line": 8}, {}), (None, None))

    def test_prediction_key_separates_model_versions(self):
        base = {"event_id": 42, "market": "tirs_cadres_equipe", "selection": "home +3.5"}
        old = _prediction_key({**base, "model_version": "v2.4"})
        new = _prediction_key({**base, "model_version": "v2.5"})

        self.assertNotEqual(old, new)

    def test_prediction_key_separates_provider_ids(self):
        base = {"event_id": 42, "market": "total_tirs", "selection": "+27"}
        old = _prediction_key({**base, "source": "bzzoiro"})
        new = _prediction_key({**base, "source": "sportapi"})
        self.assertNotEqual(old, new)

    def test_record_predictions_keeps_same_pick_for_each_distinct_github_run(self):
        import json
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            predictions = data_dir / "predictions.jsonl"
            row = {"source": "sportapi", "event_id": 42, "market": "total_tirs",
                   "selection": "+27", "probability": 0.72}
            with patch.object(tracking, "DATA_DIR", data_dir), patch.object(
                tracking, "PREDICTIONS_FILE", predictions
            ):
                with patch.dict(os.environ, {"GITHUB_RUN_ID": "100", "GITHUB_RUN_ATTEMPT": "1"}):
                    self.assertEqual(tracking.record_predictions([row], "sportapi-v1"), 1)
                    self.assertEqual(tracking.record_predictions([row], "sportapi-v1"), 0)
                with patch.dict(os.environ, {"GITHUB_RUN_ID": "101", "GITHUB_RUN_ATTEMPT": "1"}):
                    self.assertEqual(tracking.record_predictions([row], "sportapi-v1"), 1)
            saved = [json.loads(line) for line in predictions.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(saved), 2)
            self.assertEqual([item["github_run_id"] for item in saved], ["100", "101"])

    def test_settlement_skips_matches_that_are_not_yet_mature(self):
        import json
        import tempfile
        from datetime import datetime, timedelta, timezone
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            predictions = data_dir / "predictions.jsonl"
            kickoff = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
            predictions.write_text(json.dumps({
                "source": "sportapi", "event_id": 501, "market": "total_tirs",
                "kickoff": kickoff, "line": 26.5, "direction": "over", "status": "pending",
            }) + "\n", encoding="utf-8")
            with patch.object(tracking, "DATA_DIR", data_dir), patch.object(
                tracking, "PREDICTIONS_FILE", predictions
            ):
                changed = tracking.settle_pending(
                    sportapi_getter=lambda _: self.fail("Ne pas interroger un match récent"),
                )
            self.assertEqual(changed, 0)

    def test_sportapi_actuals_use_documented_team_fields_only(self):
        payload = {"data": {
            "home": {"shots": 13, "shots_on_target": 6, "yellow_cards": 1},
            "away": {"shots": 11, "shots_on_target": 5, "yellow_cards": 2},
        }}
        actuals = tracking._sportapi_actuals(lambda _: payload, 99)
        self.assertEqual(actuals, {
            "total_tirs": 24.0, "cartons": 3.0,
            "home_sot": 6.0, "away_sot": 5.0,
        })
        self.assertNotIn("corners", actuals)
        self.assertNotIn("players", actuals)

    def test_sportapi_settlement_does_not_call_bzzoiro(self):
        import json
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            predictions = data_dir / "predictions.jsonl"
            predictions.write_text(json.dumps({
                "source": "sportapi", "event_id": 101, "market": "total_tirs",
                "selection": "+27", "line": 26.5, "direction": "over", "status": "pending",
            }) + "\n", encoding="utf-8")
            payload = {"data": {
                "home": {"shots": 15, "shots_on_target": 5, "yellow_cards": 1},
                "away": {"shots": 13, "shots_on_target": 4, "yellow_cards": 2},
            }}
            calls = []
            with patch.object(tracking, "DATA_DIR", data_dir), patch.object(
                tracking, "PREDICTIONS_FILE", predictions
            ):
                changed = tracking.settle_pending(
                    lambda _: self.fail("Bzzoiro ne doit pas être appelé"),
                    lambda endpoint: calls.append(endpoint) or payload,
                )
            row = json.loads(predictions.read_text(encoding="utf-8").splitlines()[0])
            self.assertEqual(changed, 1)
            self.assertEqual(calls, ["fixtures/101/stats"])
            self.assertEqual(row["actual_value"], 28.0)
            self.assertTrue(row["won"])

    def test_settlement_skips_rows_without_known_source(self):
        import json
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            predictions = data_dir / "predictions.jsonl"
            rows = [{"event_id": 102, "market": "total_tirs", "line": 26.5,
                     "status": "pending"}]
            predictions.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
            with patch.object(tracking, "DATA_DIR", data_dir), patch.object(
                tracking, "PREDICTIONS_FILE", predictions
            ):
                changed = tracking.settle_pending(
                    lambda _: self.fail("Aucun appel Bzzoiro attendu"),
                    lambda _: self.fail("Aucun appel SportAPI attendu pour une source inconnue"),
                )
            self.assertEqual(changed, 0)
            self.assertEqual([json.loads(line) for line in predictions.read_text().splitlines()], rows)

    def test_bzzoiro_predictions_are_settled_by_their_original_provider(self):
        import json
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            predictions = data_dir / "predictions.jsonl"
            predictions.write_text(json.dumps({
                "source": "bzzoiro", "model_version": "v2.5-negative-binomial",
                "event_id": 101, "market": "total_tirs", "line": 26.5,
                "direction": "over", "probability": 0.7, "status": "pending",
            }) + "\n", encoding="utf-8")
            calls = []

            def getter(endpoint):
                calls.append(endpoint)
                if endpoint.endswith("/stats/"):
                    return {"stats": {
                        "home": {"total_shots": 15, "corner_kicks": 6, "yellow_cards": 2,
                                 "shots_on_target": 5},
                        "away": {"total_shots": 13, "corner_kicks": 5, "yellow_cards": 1,
                                 "shots_on_target": 4},
                    }}
                return {"player_stats": []}

            with patch.object(tracking, "DATA_DIR", data_dir), patch.object(
                tracking, "PREDICTIONS_FILE", predictions
            ):
                changed = tracking.settle_pending(getter=getter)

            row = json.loads(predictions.read_text(encoding="utf-8").splitlines()[0])
            self.assertEqual(changed, 1)
            self.assertEqual(calls, ["events/101/stats/", "events/101/player-stats/"])
            self.assertEqual(row["actual_value"], 28.0)
            self.assertTrue(row["won"])
            self.assertEqual(row["status"], "settled")

    def test_player_settlement_records_actual_minutes(self):
        import json
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            predictions = data_dir / "predictions.jsonl"
            predictions.write_text(json.dumps({
                "source": "bzzoiro", "event_id": 303,
                "market": "tirs_cadres_joueur", "selection": "p-1 +0,5",
                "player_id": "p-1", "line": 0.5, "direction": "over",
                "status": "pending",
            }) + "\n", encoding="utf-8")

            def getter(endpoint):
                if endpoint.endswith("/stats/"):
                    return {"stats": {"home": {}, "away": {}}}
                return {"player_stats": [{
                    "player_id": "p-1", "shots_on_target": 1, "minutes_played": 77,
                }]}

            with patch.object(tracking, "DATA_DIR", data_dir), patch.object(
                tracking, "PREDICTIONS_FILE", predictions
            ):
                changed = tracking.settle_pending(getter=getter)

            row = json.loads(predictions.read_text(encoding="utf-8").splitlines()[0])
            self.assertEqual(changed, 1)
            self.assertTrue(row["won"])
            self.assertEqual(row["actual_minutes_played"], 77.0)

    def test_known_v24_legacy_rows_are_settled_as_bzzoiro(self):
        import json
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            predictions = data_dir / "predictions.jsonl"
            predictions.write_text(json.dumps({
                "model_version": "v2.4-thresholds-65-lineups", "event_id": 202,
                "market": "tirs_cadres_equipe", "line": 3.5, "side": "home",
                "direction": "over", "probability": 0.7, "status": "pending",
            }) + "\n", encoding="utf-8")
            payloads = {
                "events/202/stats/": {"stats": {"home": {"shots_on_target": 4}, "away": {}}},
                "events/202/player-stats/": {"player_stats": []},
            }
            with patch.object(tracking, "DATA_DIR", data_dir), patch.object(
                tracking, "PREDICTIONS_FILE", predictions
            ):
                changed = tracking.settle_pending(getter=payloads.get)
            row = json.loads(predictions.read_text(encoding="utf-8").splitlines()[0])
            self.assertEqual(changed, 1)
            self.assertEqual(row["source"], "bzzoiro")
            self.assertTrue(row["won"])

    def test_reports_do_not_mix_provider_calibration(self):
        import json
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            predictions = data_dir / "predictions.jsonl"
            rows = [
                {"source": provider, "market": "total_tirs", "probability": 0.7,
                 "won": True, "status": "settled"}
                for provider in ("bzzoiro", "sportapi")
            ]
            predictions.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
            with patch.object(tracking, "DATA_DIR", data_dir), \
                 patch.object(tracking, "PREDICTIONS_FILE", predictions), \
                 patch.object(tracking, "REPORT_FILE", data_dir / "report.json"), \
                 patch.object(tracking, "CALIBRATION_FILE", data_dir / "calibration.json"):
                report = tracking.build_reports()
            self.assertEqual(set(report["markets"]), {"bzzoiro:total_tirs", "sportapi:total_tirs"})


class ShotOnTargetModelRulesTests(unittest.TestCase):
    @staticmethod
    def probabilities(values):
        def calculate(mean, variance, line, samples):
            return values[line], 1 - values[line]
        return calculate

    def test_team_selector_uses_production_threshold_and_best_line(self):
        profile = {"average": 11.99, "variance": 10, "samples": 10}
        selected = select_team_sot(profile, self.probabilities({3.5: 0.75, 4.5: 0.76}))
        self.assertEqual(selected, (4.5, 0.76))

    def test_team_selector_can_reject_short_bzzoiro_history(self):
        profile = {"average": 11, "variance": 10, "samples": 9}
        self.assertIsNone(select_team_sot(
            profile, self.probabilities({3.5: 0.8, 4.5: 0.76}), min_samples=10
        ))

    def test_team_selector_rejects_mean_at_cutoff_and_probability_below_cutoff(self):
        probability_fn = self.probabilities({3.5: 0.749, 4.5: 0.74})
        self.assertIsNone(select_team_sot(
            {"average": 12, "variance": 10, "samples": 8}, probability_fn
        ))
        self.assertIsNone(select_team_sot(
            {"average": 11, "variance": 10, "samples": 8}, probability_fn
        ))

    def test_player_selector_enforces_samples_minutes_hit_rate_and_position(self):
        base = {
            "average": 1.2, "variance": 1, "samples": 8,
            "avg_minutes": 75, "hit_rate": 0.55, "position": "Forward",
        }
        probability_fn = self.probabilities({0.5: 0.70, 1.5: 0.65})
        self.assertEqual(select_player_sot(base, probability_fn), (0.5, 0.70))
        for changes in (
            {"samples": 7}, {"avg_minutes": 74.99}, {"hit_rate": 0.49},
            {"position": "Defender"}, {"position": ""},
        ):
            with self.subTest(changes=changes):
                self.assertIsNone(select_player_sot({**base, **changes}, probability_fn))

    def test_player_selector_falls_back_to_over_15_only_when_eligible(self):
        profile = {
            "average": 1.2, "variance": 1, "samples": 8,
            "avg_minutes": 75, "hit_rate": 0.50, "position": "AM",
        }
        probability_fn = self.probabilities({0.5: 0.69, 1.5: 0.65})
        self.assertEqual(select_player_sot(profile, probability_fn), (1.5, 0.65))

    def test_player_predictions_require_confirmed_lineup_metadata(self):
        self.assertTrue(is_confirmed_lineup({
            "available": {"lineups": True}, "lineup_status": "confirmed",
        }))
        for availability in (
            {"available": {"lineups": True}, "lineup_status": "predicted"},
            {"available": {"lineups": False}, "lineup_status": "confirmed"},
            None,
        ):
            with self.subTest(availability=availability):
                self.assertFalse(is_confirmed_lineup(availability))

    def test_player_lineup_falls_back_to_last_official_starters_with_warning(self):
        starters, source = resolve_player_lineup(
            {"available": {"lineups": True}, "lineup_status": "predicted"},
            set(), {"player-1", 2},
        )
        self.assertEqual(starters, {"player-1", "2"})
        self.assertEqual(source, "dernière composition officielle connue — à vérifier")

    def test_confirmed_current_lineup_has_precedence_over_previous_lineup(self):
        starters, source = resolve_player_lineup(
            {"available": {"lineups": True}, "lineup_status": "confirmed"},
            {"current-player"}, {"previous-player"},
        )
        self.assertEqual(starters, {"current-player"})
        self.assertEqual(source, "composition confirmée")

    def test_lineup_starter_extractor_tolerates_null_and_malformed_payloads(self):
        self.assertEqual(lineup_starter_ids({"lineups": None}), set())
        self.assertEqual(lineup_starter_ids(None), set())
        self.assertEqual(lineup_starter_ids({"home": None, "away": {"players": "bad"}}), set())

    def test_cards_selector_includes_over_35_and_under_45_with_sample_guard(self):
        profile = {"average": 4.0, "variance": 2.0, "samples": 8}
        probability_fn = self.probabilities({3.5: 0.80, 4.5: 0.20})
        selections = select_cards_markets(profile, probability_fn)
        self.assertEqual(selections, [(3.5, "over", 0.80), (4.5, "under", 0.8)])
        self.assertEqual(cards_market_key(3.5, "over"), "cartons_over_3_5")
        self.assertEqual(cards_selection_label(3.5, "over"), "+3,5")
        self.assertEqual(cards_selection_label(4.5, "under"), "-4,5")
        self.assertEqual(select_cards_markets({**profile, "samples": 5}, probability_fn), [])

    def test_position_filter_accepts_attacking_midfielder_not_defender(self):
        self.assertTrue(is_attacking_player("Attacking Midfielder"))
        self.assertFalse(is_attacking_player("Centre Back"))


class TelegramMessageTests(unittest.TestCase):
    def test_long_market_sections_are_chunked_without_dropping_predictions(self):
        picks = [f"Pronostic {index}: " + ("x" * 60) for index in range(4)]
        messages = build_telegram_messages(
            "En-tête du bot\nDate du jour",
            [("🚩 CORNERS :", picks), ("🟨 CARTONS :", ["Plus de 3,5"])],
            max_chars=160,
        )
        combined = "\n".join(messages)
        self.assertGreater(len(messages), 1)
        self.assertTrue(all(len(message) <= 160 for message in messages))
        for pick in picks:
            self.assertIn(pick, combined)
        self.assertIn("Plus de 3,5", combined)
        self.assertIn("CORNERS : (suite)", combined)


class DailyEventsTests(unittest.TestCase):
    def test_fetches_each_league_and_deduplicates_daily_fixtures(self):
        with patch.dict(os.environ, {"BZZOIRO_TOKEN": "test-token", "DRY_RUN": "1"}, clear=False):
            bzzoiro = importlib.import_module("test_bzzoiro")
        calls = []

        class Response:
            status_code = 200

            def __init__(self, results):
                self.results = results

            def json(self):
                return {"results": self.results}

        def fake_get(url, **kwargs):
            calls.append(url)
            if "league_id=1" in url:
                return Response([{"id": 10, "event_date": "2026-11-26T16:00:00Z"},
                                 {"id": 11, "event_date": "2026-11-26T21:00:00Z"}])
            return Response([{"id": 11, "event_date": "2026-11-26T21:00:00Z"},
                             {"id": 12, "event_date": "2026-11-26T22:00:00Z"}])

        with patch.object(bzzoiro.requests, "get", side_effect=fake_get):
            payload, error = bzzoiro.get_daily_events(
                "2026-11-26", league_ids=["1", "2"]
            )
        self.assertIsNone(error)
        self.assertEqual({event["id"] for event in payload["results"]}, {10, 11, 12})
        self.assertEqual(len(calls), 2)
        self.assertTrue(all("date_from=2026-11-26&date_to=2026-11-26" in url for url in calls))

    def test_fetches_next_pages_beyond_two_hundred_matches(self):
        with patch.dict(os.environ, {"BZZOIRO_TOKEN": "test-token", "DRY_RUN": "1"}, clear=False):
            bzzoiro = importlib.import_module("test_bzzoiro")
        calls = []

        class Response:
            status_code = 200

            def __init__(self, results, next_page=None):
                self.results = results
                self.next_page = next_page

            def json(self):
                return {"results": self.results, "next": self.next_page}

        def fake_get(url, **kwargs):
            calls.append(url)
            if "league_id=1" in url and "offset=0" in url:
                return Response([{"id": index} for index in range(200)], next_page="more")
            if "league_id=1" in url and "offset=200" in url:
                return Response([{"id": 199}], next_page="more")
            if "league_id=1" in url and "offset=201" in url:
                return Response([{"id": 200}])
            return Response([{"id": 300}])

        with patch.object(bzzoiro.requests, "get", side_effect=fake_get):
            payload, error = bzzoiro.get_daily_events(
                "2026-11-26", league_ids=["1", "2"]
            )
        self.assertIsNone(error)
        self.assertEqual(len(payload["results"]), 202)
        self.assertEqual(len(calls), 4)
        self.assertTrue(any("offset=201" in url for url in calls))


class BacktestProfileTests(unittest.TestCase):
    def test_last_official_starters_handles_null_lineup_payload(self):
        events = [{"id": "event-without-lineups", "home_team_id": 7}]
        with patch.object(backtest, "prior_events", return_value=events), patch.object(
            backtest, "cached_get", return_value={"lineups": None}
        ):
            self.assertEqual(backtest.last_official_starters(7, None), set())

    def test_team_profile_skips_events_with_stats_explicitly_unavailable(self):
        events = [
            {"id": "unavailable", "home_team_id": 7},
            {"id": "available", "home_team_id": 7},
        ]

        def cached_get(endpoint):
            if endpoint.endswith("/availability/"):
                return {"available": {"stats": endpoint.split("/")[1] != "unavailable"}}
            if endpoint.endswith("/stats/"):
                return {"stats": {"home": {"shots_on_target": 5}}}
            return {}

        with patch.object(backtest, "prior_events", return_value=events), patch.object(
            backtest, "cached_get", side_effect=cached_get
        ):
            result = backtest.profile(7, "home", None, None)

        self.assertEqual(result["shots_on_target"]["samples"], 1)
        self.assertEqual(result["shots_on_target"]["average"], 5.0)

    def test_player_profile_matches_production_eligibility_inputs(self):
        events = [{"id": f"event-{index}"} for index in range(8)]

        def cached_get(endpoint):
            if endpoint.endswith("/availability/"):
                return {"available": {"player_stats": True}}
            if endpoint.endswith("/player-stats/"):
                player_id = endpoint.split("/")[1]
                return {"player_stats": [{
                    "player_id": "p1", "team_id": 7, "minutes_played": 90,
                    "shots_on_target": 1, "position": "Forward",
                }]}
            return {}

        with patch.object(backtest, "prior_events", return_value=events), patch.object(
            backtest, "cached_get", side_effect=cached_get
        ):
            result = backtest.player_profiles(7, None, None)

        self.assertEqual(result["p1"]["samples"], 8)
        self.assertEqual(result["p1"]["avg_minutes"], 90)
        self.assertEqual(result["p1"]["hit_rate"], 1)
        self.assertEqual(result["p1"]["position"], "forward")


class ApiOnlyPureFunctionsTests(unittest.TestCase):
    def test_extract_matches_teams_and_supported_statistic_aliases(self):
        statistics = [
            {"team": {"name": "Home"}, "statistics": [
                {"type": "Total Shots", "value": 12},
                {"type": "Shots on Target", "value": 5},
                {"type": "Corner Kicks", "value": 7},
            ]},
            {"team": {"name": "Away"}, "statistics": [
                {"type": "Shots on Goal", "value": 2},
                {"type": "Yellow Cards", "value": None},
            ]},
        ]
        self.assertEqual(extract(statistics, "Home"), {
            "total_shots": 12, "shots_on_target": 5, "corners": 7,
            "yellow_cards": None, "red_cards": None,
        })
        self.assertEqual(extract(statistics, "Away")["shots_on_target"], 2)
        self.assertEqual(extract(statistics, "Missing"), {})


class ApiFootballDiagnosticTests(unittest.TestCase):
    def test_diagnostic_includes_provider_error_but_redacts_api_key(self):
        secret = "test-api-key-never-print"
        with patch.dict("os.environ", {"API_FOOTBALL_KEY": secret}), patch.object(
            api_validation, "_api_get", side_effect=RuntimeError(f"quota error echoed {secret}")
        ):
            result = api_validation.diagnose_api_football("2026-11-24")

        fixture_result = result["endpoints"]["fixtures"]
        self.assertFalse(fixture_result["ok"])
        self.assertEqual(fixture_result["error"], "RuntimeError")
        self.assertIn("quota error echoed [REDACTED]", fixture_result["message"])
        self.assertNotIn(secret, repr(result))


class SportAPIProviderTests(unittest.TestCase):
    def test_team_profiles_read_only_documented_fields(self):
        fixture = {"id": 12, "home_id": 7, "away_id": 9, "league_id": 4}
        stats = {
            "home": {"shots": 14, "shots_on_target": 6, "fouls": 16, "yellow_cards": 3},
            "away": {"shots": 8, "shots_on_target": 2, "fouls": 10, "yellow_cards": 1},
        }
        events = [
            {"event_type": "yellow_card", "team_side": "home", "player_name": "Player A"},
            {"event_type": "yellow_card", "team_side": "away", "player_name": "Player B"},
        ]
        with patch.object(sportapi, "_prior_fixtures", return_value=[fixture]), patch.object(
            sportapi, "fixture_stats", return_value=stats
        ), patch.object(sportapi, "fixture_events", return_value=events):
            shot = sportapi.get_team_shot_profile.__wrapped__(7, "home", 4, "2026-11-26")
            cards = sportapi.get_team_card_profile.__wrapped__(7, "home", 4, "2026-11-26")
        self.assertEqual(shot["total_shots"]["average"], 14)
        self.assertEqual(shot["shots_on_target"]["average"], 6)
        self.assertEqual(cards["yellow_cards"]["average"], 3)
        self.assertEqual(cards["fouls"]["average"], 16)
        self.assertEqual(cards["top_card_players"], [("Player A", 1)])

    def test_model_form_exposes_weighted_5_and_10_match_features(self):
        fixtures = [
            {"id": 12, "home_id": 7, "away_id": 9},
            {"id": 11, "home_id": 8, "away_id": 7},
        ]
        stats = {
            12: {"home": {"shots": 14, "shots_on_target": 6, "fouls": 16, "yellow_cards": 3},
                 "away": {"shots": 8, "shots_on_target": 2, "fouls": 10, "yellow_cards": 1}},
            11: {"home": {"shots": 10, "shots_on_target": 4, "fouls": 12, "yellow_cards": 2},
                 "away": {"shots": 7, "shots_on_target": 3, "fouls": 9, "yellow_cards": 1}},
        }
        with patch.object(sportapi, "_prior_fixtures", return_value=fixtures), patch.object(
            sportapi, "fixture_stats", side_effect=lambda fid: stats[fid]
        ):
            result = sportapi.get_team_model_form.__wrapped__(7, "home", 4, "2026-11-26")
        self.assertAlmostEqual(result["shots_for_5"], (14 * 2.96 + 7 * 0.962) / (2.96 + 0.962))
        self.assertEqual(result["shots_for_10"], result["shots_for_5"])
        self.assertAlmostEqual(result["shots_against_5"], (8 * 2.96 + 10 * 0.962) / (2.96 + 0.962))
        self.assertIn("yellow_for_10", result)
        self.assertIn("fouls_against_5", result)


class SportAPIModelInferenceTests(unittest.TestCase):
    def test_exported_logistic_inference_uses_scaled_features_and_missing_indicators(self):
        model = {"features": ["a", "b"], "medians": [5.0, 10.0],
                 "indicator_indices": [1], "scaler_mean": [0.0, 0.0, 0.0],
                 "scaler_scale": [1.0, 1.0, 1.0], "coefficients": [0.0, 0.0, 2.0],
                 "intercept": 0.0}
        probability = bot_sportapi.model_probability(model, {"a": 2.0, "b": None})
        self.assertAlmostEqual(probability, 1 / (1 + __import__("math").exp(-2)))

    def test_uncovered_competitions_get_only_supported_league_flags(self):
        flags = bot_sportapi._league_features("F1")
        self.assertEqual(flags["league_F1"], 1.0)
        self.assertEqual(sum(flags.values()), 1.0)

    def test_allowed_competitions_prioritize_major_leagues_and_uefa_cups(self):
        for name in ("Premier League", "La Liga", "Serie A", "Bundesliga", "Ligue 1",
                     "UEFA Champions League", "Europa League", "UEFA Europa League"):
            with self.subTest(name=name):
                self.assertTrue(bot_sportapi.is_allowed_league(name))
        for name in ("UEFA Conference League", "Süper Lig", "Turkish Super Lig",
                     "Eredivisie", "EFL Championship", "Primeira Liga", "Ligue 2",
                     "Serie B", "League One"):
            with self.subTest(name=name):
                self.assertFalse(bot_sportapi.is_allowed_league(name))


if __name__ == "__main__":
    unittest.main()
