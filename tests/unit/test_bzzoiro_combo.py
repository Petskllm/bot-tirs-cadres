from datetime import datetime, timedelta, timezone

from bot_tirs_cadres.bzzoiro_combo import Pick, format_ticket, select_picks

UTC = timezone.utc
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


def prediction(event_id: int, *, probability: float = 90.0, status: str = "notstarted", age_hours: int = 1):
    return {
        "updated_at": (NOW - timedelta(hours=age_hours)).isoformat(),
        "event": {
            "id": event_id,
            "status": status,
            "event_date": (NOW + timedelta(hours=6 + event_id)).isoformat(),
            "league_name": "Ligue test",
            "home_team": f"Domicile {event_id}",
            "away_team": f"Extérieur {event_id}",
        },
        "markets": {
            "match_result": {
                "prob_home": 35.0,
                "prob_draw": 25.0,
                "prob_away": 40.0,
            },
            "over_under": {
                "prob_over_15": probability,
                "prob_over_25": 65.0,
                "prob_over_35": 30.0,
            },
            "btts": {"prob_yes": 55.0},
            "corners": {"prob_over_85": None, "prob_over_95": None, "prob_over_105": None},
        },
        # La confidence top-1 1X2 n’est pas la probabilité de la jambe choisie.
        "model": {"confidence": 0.40},
    }


def odds(event_id: int, market: str, outcome: str, price: float, line: float | None = None):
    row = {"event_id": event_id, "market": market, "outcome": outcome, "decimal_odds": price}
    if line is not None:
        row["line"] = line
    return row


def test_select_picks_uses_market_probability_and_requires_80_percent():
    rows = [prediction(1, probability=80.0), prediction(2, probability=79.9)]
    picks = select_picks(
        rows,
        odds_by_event={1: [odds(1, "over_under_15", "over", 1.20, 1.5)]},
        now=NOW,
        count=10,
    )
    assert len(picks) == 1
    assert picks[0].event_id == 1
    assert picks[0].market == "Plus de 1,5 buts"
    assert picks[0].probability == 0.8
    assert picks[0].decimal_odds == 1.20


def test_select_picks_uses_double_chance_when_it_is_the_strongest_market():
    row = prediction(1, probability=65.0)
    row["markets"]["match_result"] = {
        "prob_home": 45.0,
        "prob_draw": 37.0,
        "prob_away": 18.0,
    }
    picks = select_picks(
        [row],
        odds_by_event={1: [odds(1, "double_chance", "1X", 1.20)]},
        now=NOW,
    )
    assert len(picks) == 1
    assert picks[0].market == "Domicile ou nul (1X)"
    assert picks[0].probability == 0.82
    assert picks[0].decimal_odds == 1.20


def test_select_picks_keeps_only_one_market_per_match_and_orders_by_probability():
    rows = [prediction(1, probability=92.0), prediction(1, probability=97.0), prediction(2, probability=88.0)]
    odds_by_event = {
        event_id: [odds(event_id, "over_under_15", "over", 1.30, 1.5)]
        for event_id in (1, 2)
    }
    picks = select_picks(rows, odds_by_event=odds_by_event, now=NOW, count=10)
    assert [pick.event_id for pick in picks] == [1, 2]
    assert picks[0].probability == 0.97


def test_select_picks_rejects_started_stale_and_out_of_window_predictions():
    started = prediction(1, status="inprogress")
    stale = prediction(2, age_hours=49)
    too_far = prediction(3)
    too_far["event"]["event_date"] = (NOW + timedelta(days=8)).isoformat()
    picks = select_picks([started, stale, too_far], odds_by_event={}, now=NOW)
    assert picks == []


def test_select_picks_rejects_prices_below_120_and_can_use_an_alternative_market():
    row = prediction(1, probability=80.0)
    row["markets"]["match_result"] = {
        "prob_home": 75.0,
        "prob_draw": 15.0,
        "prob_away": 10.0,
    }
    prices = {
        1: [
            odds(1, "double_chance", "1X", 1.19),
            odds(1, "over_under_15", "over", 1.25, 1.5),
        ]
    }
    picks = select_picks([row], odds_by_event=prices, now=NOW)
    assert len(picks) == 1
    assert picks[0].market == "Plus de 1,5 buts"
    assert picks[0].decimal_odds == 1.25


def test_select_picks_rejects_missing_or_mismatched_market_odds():
    row = prediction(1, probability=90.0)
    prices = {1: [odds(1, "over_under_25", "over", 1.50, 2.5)]}
    assert select_picks([row], odds_by_event=prices, now=NOW) == []


def test_select_picks_matches_the_exact_corners_line():
    row = prediction(1, probability=65.0)
    row["markets"]["corners"] = {
        "prob_over_85": 78.0,
        "prob_over_95": 88.0,
        "prob_over_105": 76.0,
    }
    prices = {1: [odds(1, "total_corners", "over", 1.50, 8.5)]}
    assert select_picks([row], odds_by_event=prices, now=NOW) == []
    prices[1].append(odds(1, "total_corners", "over", 1.22, 9.5))
    picks = select_picks([row], odds_by_event=prices, now=NOW)
    assert len(picks) == 1
    assert picks[0].market == "Plus de 9,5 corners"
    assert picks[0].decimal_odds == 1.22


def test_format_ticket_refuses_to_fill_missing_legs_with_weaker_picks():
    pick = Pick(
        event_id=1,
        kickoff=NOW + timedelta(hours=1),
        league="Ligue test",
        home_team="A",
        away_team="B",
        market="Plus de 1,5 buts",
        probability=0.9,
        decimal_odds=1.25,
    )
    message = format_ticket([pick])
    assert "PAS DE COMBINÉ" in message
    assert "1/10" in message
    assert "Aucune sélection plus faible" in message


def test_format_ticket_marks_it_as_separate_from_existing_shots_bot():
    picks = [
        Pick(i, NOW + timedelta(hours=i), "Ligue test", f"A{i}", f"B{i}", "X2", 0.9, 1.25)
        for i in range(10)
    ]
    message = format_ticket(picks)
    assert "COMBINÉ BZZOIRO — 10 MATCHS" in message
    assert "Flux séparé des pronostics tirs cadrés du bot." in message
    assert "cote consensus ≥ 1,20" in message
    assert "cote Bzzoiro 1,25" in message
    assert "différer de ton bookmaker" in message
    assert "1." in message and "10." in message
