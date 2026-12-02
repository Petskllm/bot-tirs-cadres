from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any

import requests

from bot_tirs_cadres.api.bzzoiro import BzzoiroAPI
from bot_tirs_cadres.api.client import BzzoiroHTTPClient
from bot_tirs_cadres.config import load_config
from bot_tirs_cadres.storage.database import SQLiteStore

UTC = timezone.utc
MIN_PROBABILITY = 0.80
TICKET_LEGS = 10
MAX_FORECAST_AGE = timedelta(hours=48)
FORECAST_HORIZON = timedelta(days=7)


@dataclass(frozen=True)
class Pick:
    event_id: int
    kickoff: datetime
    league: str
    home_team: str
    away_team: str
    market: str
    probability: float


def _parse_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _percent(value: Any) -> float | None:
    """L’API v2 exprime les probabilités de marché en pourcentage (0–100)."""
    try:
        probability = float(value) / 100.0
    except (TypeError, ValueError):
        return None
    return probability if 0.0 <= probability <= 1.0 else None


def _market_candidates(prediction: dict[str, Any]) -> list[tuple[str, float]]:
    markets = prediction.get("markets")
    if not isinstance(markets, dict):
        return []

    candidates: list[tuple[str, float]] = []

    def add(label: str, value: Any) -> None:
        probability = _percent(value)
        if probability is not None:
            candidates.append((label, probability))

    result = markets.get("match_result")
    if isinstance(result, dict):
        home = _percent(result.get("prob_home"))
        draw = _percent(result.get("prob_draw"))
        away = _percent(result.get("prob_away"))
        add("Victoire domicile", result.get("prob_home"))
        add("Match nul", result.get("prob_draw"))
        add("Victoire extérieur", result.get("prob_away"))
        if home is not None and draw is not None and away is not None:
            add("Domicile ou nul (1X)", min(100.0, (home + draw) * 100.0))
            add("Extérieur ou nul (X2)", min(100.0, (away + draw) * 100.0))
            add("Pas de match nul (12)", min(100.0, (home + away) * 100.0))

    over_under = markets.get("over_under")
    if isinstance(over_under, dict):
        for suffix, line in (("15", "1,5"), ("25", "2,5"), ("35", "3,5")):
            over_value = over_under.get(f"prob_over_{suffix}")
            over_probability = _percent(over_value)
            if over_probability is not None:
                add(f"Plus de {line} buts", over_value)
                add(f"Moins de {line} buts", (1.0 - over_probability) * 100.0)

    btts = markets.get("btts")
    if isinstance(btts, dict):
        yes_probability = _percent(btts.get("prob_yes"))
        if yes_probability is not None:
            add("Les deux équipes marquent (oui)", btts.get("prob_yes"))
            add("Les deux équipes marquent (non)", (1.0 - yes_probability) * 100.0)

    corners = markets.get("corners")
    if isinstance(corners, dict):
        for suffix, line in (("85", "8,5"), ("95", "9,5"), ("105", "10,5")):
            over_value = corners.get(f"prob_over_{suffix}")
            over_probability = _percent(over_value)
            if over_probability is not None:
                add(f"Plus de {line} corners", over_value)
                add(f"Moins de {line} corners", (1.0 - over_probability) * 100.0)

    return candidates


def _eligible_prediction(
    prediction: dict[str, Any],
    *,
    now: datetime,
    horizon: timedelta,
    max_age: timedelta,
) -> tuple[dict[str, Any], datetime] | None:
    event = prediction.get("event")
    if not isinstance(event, dict):
        return None
    if str(event.get("status", "")).lower() not in {"notstarted", "upcoming", "scheduled"}:
        return None

    kickoff = _parse_datetime(event.get("event_date"))
    updated_at = _parse_datetime(prediction.get("updated_at"))
    if kickoff is None or updated_at is None:
        return None
    if not now < kickoff <= now + horizon:
        return None
    if updated_at > now + timedelta(minutes=5) or now - updated_at > max_age:
        return None
    if event.get("id") is None:
        return None
    return event, kickoff


def select_picks(
    predictions: list[dict[str, Any]],
    *,
    now: datetime | None = None,
    min_probability: float = MIN_PROBABILITY,
    count: int = TICKET_LEGS,
    horizon: timedelta = FORECAST_HORIZON,
    max_age: timedelta = MAX_FORECAST_AGE,
) -> list[Pick]:
    """Choisit au plus un marché par match; aucune jambe sous le seuil n’est ajoutée."""
    now = (now or datetime.now(UTC)).astimezone(UTC)
    best_by_event: dict[int, Pick] = {}

    for prediction in predictions:
        eligible = _eligible_prediction(prediction, now=now, horizon=horizon, max_age=max_age)
        if eligible is None:
            continue
        event, kickoff = eligible
        candidates = [
            (label, probability)
            for label, probability in _market_candidates(prediction)
            if probability >= min_probability
        ]
        if not candidates:
            continue
        market, probability = max(candidates, key=lambda item: item[1])
        event_id = int(event["id"])
        pick = Pick(
            event_id=event_id,
            kickoff=kickoff,
            league=str(event.get("league_name") or "Compétition non précisée"),
            home_team=str(event.get("home_team") or "Domicile"),
            away_team=str(event.get("away_team") or "Extérieur"),
            market=market,
            probability=probability,
        )
        previous = best_by_event.get(event_id)
        if previous is None or pick.probability > previous.probability:
            best_by_event[event_id] = pick

    ordered = sorted(
        best_by_event.values(),
        key=lambda pick: (-pick.probability, pick.kickoff, pick.event_id),
    )
    return ordered[: max(0, count)]


def format_ticket(picks: list[Pick], *, min_probability: float = MIN_PROBABILITY) -> str:
    threshold = f"{min_probability:.0%}"
    if len(picks) < TICKET_LEGS:
        return (
            "BZZOIRO — PAS DE COMBINÉ\n"
            f"Seulement {len(picks)}/{TICKET_LEGS} matchs distincts ont une probabilité de marché d’au moins {threshold}.\n"
            "Aucune sélection plus faible n’a été ajoutée. Relance le workflow plus tard si tu veux réessayer."
        )

    lines = [
        "COMBINÉ BZZOIRO — 10 MATCHS",
        f"10 rencontres distinctes; probabilité du marché sélectionné ≥ {threshold}.",
        "Flux séparé des pronostics tirs cadrés du bot.",
        "",
    ]
    for index, pick in enumerate(picks[:TICKET_LEGS], 1):
        kickoff = pick.kickoff.astimezone(UTC).strftime("%d/%m %H:%M UTC")
        lines.extend(
            [
                f"{index}. {pick.league} — {pick.home_team} / {pick.away_team} ({kickoff})",
                f"   {pick.market} — {pick.probability:.0%}",
            ]
        )
    lines.extend(
        [
            "",
            "Pronostics probabilistes, pas une garantie ni des recommandations de mise. Cotes bookmaker non incluses.",
        ]
    )
    return "\n".join(lines)


def _send_telegram(text: str) -> None:
    token = os.getenv("TELEGRAM_TOKEN")
    chat_id = os.getenv("CHAT_ID")
    if not token or not chat_id:
        raise RuntimeError("Secrets TELEGRAM_TOKEN et CHAT_ID requis pour l’envoi Telegram.")
    response = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={"chat_id": chat_id, "text": text},
        timeout=20,
    )
    response.raise_for_status()


def build_message(api: BzzoiroAPI, *, now: datetime | None = None) -> str:
    now = (now or datetime.now(UTC)).astimezone(UTC)
    predictions = api.list_predictions(
        date_from=now.date(),
        date_to=(now + FORECAST_HORIZON).date(),
        max_predictions=1000,
    )
    picks = select_picks(predictions, now=now)
    return format_ticket(picks)


def main() -> int:
    dry_run = os.getenv("DRY_RUN", "1").strip().lower() in {"1", "true", "yes"}
    config = load_config(require_token=True)
    store = SQLiteStore(config.cache_path)
    api = BzzoiroAPI(BzzoiroHTTPClient(config, store))
    message = build_message(api)
    print(message)
    if not dry_run:
        _send_telegram(message)
        print("Message du combiné Bzzoiro envoyé dans Telegram.")
    else:
        print("DRY_RUN actif : aucun message Telegram envoyé.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
