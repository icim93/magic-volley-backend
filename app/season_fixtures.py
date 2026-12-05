"""Calendario ufficiale FIPAV 2026/27: import idempotente e sincronizzazione una tantum del 5 dicembre."""
import json
import logging
import re
from datetime import datetime
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.orm import Session

from app import models

logger = logging.getLogger(__name__)

SEASON = "2026/2027"
TEAM_NAME = "MAGIC VOLLEY ADELFIA A.S.D."
TEAM_CATEGORY = "Prima Divisione Femminile"
DATA_PATH = Path(__file__).parent / "data" / "calendario_2026_2027.json"
LOCK_KEY = 2026270181


def _normalize(value: str) -> str:
    """Confronto insensibile a maiuscole, punti e spazi nei nomi squadra."""
    return re.sub(r"[^a-z0-9]", "", (value or "").casefold())


def _resolve_team(db: Session) -> models.Team:
    """Collega le gare solo alla Prima Divisione Femminile della stagione."""
    teams = db.query(models.Team).filter(models.Team.season == SEASON).all()

    def is_first_division(team: models.Team) -> bool:
        category = _normalize(team.category)
        name = _normalize(team.name)
        first = ("primadivisione", "1adivisione", "1divisione")
        return any(value in category or value in name for value in first) and (
            "maschile" not in category and "maschile" not in name
        )

    matches = [team for team in teams if is_first_division(team)]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise ValueError("Piu' squadre Prima Divisione Femminile 2026/2027: import sospeso")

    team = models.Team(
        name="Magic Volley Adelfia - Prima Divisione Femminile",
        category=TEAM_CATEGORY,
        season=SEASON,
        description="Campionato Prima Divisione Femminile 2026/2027",
        is_active=True,
    )
    db.add(team)
    db.flush()
    return team

SYNC_TAG = "Sync FIPAV 2026-12-05"
NUMBER_RE = re.compile(r"Gara FIPAV n\.\s*(\d+)", re.I)


def _pair(home, away, is_home):
    return (_normalize(home), _normalize(away), bool(is_home))


def _sync_match(match, fixture):
    """Applica lo snapshot una sola volta, poi conserva le modifiche admin."""
    if SYNC_TAG in (match.notes or ""):
        return False
    if fixture.get("status") != "played" and (
        match.status == models.MatchStatus.played
        or match.home_sets is not None
        or match.away_sets is not None
    ):
        logger.warning("Gara FIPAV %s: risultato presente ma non nello snapshot; conservato", fixture["match_number"])
        return False

    new_date = datetime.fromisoformat(fixture["match_date"])
    if match.match_date != new_date and fixture.get("status") != "played":
        match.reminder_sent = False
    match.match_date = new_date
    match.home_team_name = fixture["home_team_name"]
    match.away_team_name = fixture["away_team_name"]
    match.is_home = fixture["is_home"]
    match.location = fixture["location"]
    match.status = models.MatchStatus(fixture.get("status", "scheduled"))
    match.home_sets = fixture.get("home_sets")
    match.away_sets = fixture.get("away_sets")
    match.set_scores = fixture.get("set_scores")
    notes = match.notes or ""
    if not NUMBER_RE.search(notes):
        notes = " · ".join(filter(None, [notes, f"Prima Divisione Femminile {SEASON} · Giornata {fixture['round']} · Gara FIPAV n. {fixture['match_number']}"]))
    match.notes = " · ".join(filter(None, [notes, SYNC_TAG]))
    return True


def seed_magic_volley_2026_27(db: Session) -> dict:
    fixtures = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    if len(fixtures) != 18 or len({f["match_number"] for f in fixtures}) != 18:
        raise ValueError("Il calendario ufficiale deve contenere 18 gare distinte")

    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": LOCK_KEY})

    try:
        team = _resolve_team(db)
        existing = db.query(models.Match).filter(models.Match.home_team_id == team.id).all()
        known_ids = {}
        unnumbered = []
        for match in existing:
            numbers = set(map(int, NUMBER_RE.findall(match.notes or "")))
            if not numbers:
                unnumbered.append(match)
            for number in numbers:
                known_ids.setdefault(number, []).append(match)

        created = updated = conflicts = 0
        # Il numero FIPAV e' l'identita'. La 198 e la 243 hanno la stessa
        # coppia casa/ospite nello snapshot: non vanno mai accorpate.
        for fixture in fixtures:
            number = fixture["match_number"]
            pair = _pair(fixture["home_team_name"], fixture["away_team_name"], fixture["is_home"])
            numbered = known_ids.get(number, [])
            if len(numbered) > 1:
                conflicts += 1
                logger.warning("Gara FIPAV %s: duplicati preesistenti, nessuna modifica", number)
                continue
            match = numbered[0] if numbered else None
            if match is None:
                pairs = {pair}
                if number == 198:
                    pairs.add(_pair(fixture["away_team_name"], fixture["home_team_name"], False))
                candidates = [m for m in unnumbered if _pair(m.home_team_name, m.away_team_name, m.is_home) in pairs]
                # Date precedenti delle gare riprogrammate.
                old_dates = {187: "2026-11-08T11:00:00", 192: "2026-11-14T18:00:00",
                             198: "2026-11-22T19:30:00", 209: "2026-12-06T09:30:00"}
                dates = {datetime.fromisoformat(fixture["match_date"]).date()}
                if number in old_dates:
                    dates.add(datetime.fromisoformat(old_dates[number]).date())
                exact = [m for m in candidates if m.match_date.date() in dates]
                if len(exact) == 1:
                    match = exact[0]
                elif not exact and len(candidates) == 1 and number not in (198, 243):
                    match = candidates[0]
                elif candidates:
                    conflicts += 1
                    logger.warning("Gara FIPAV %s: corrispondenza ambigua, nessuna modifica", number)
                    continue
                if match is not None:
                    unnumbered.remove(match)

            if match is not None:
                updated += int(_sync_match(match, fixture))
                continue

            match = models.Match(
                home_team_id=team.id,
                home_team_name=fixture["home_team_name"],
                away_team_name=fixture["away_team_name"],
                is_home=fixture["is_home"],
                match_date=datetime.fromisoformat(fixture["match_date"]),
                location=fixture["location"],
                status=models.MatchStatus(fixture.get("status", "scheduled")),
                home_sets=fixture.get("home_sets"),
                away_sets=fixture.get("away_sets"),
                set_scores=fixture.get("set_scores"),
                notes=f"Prima Divisione Femminile {SEASON} · Giornata {fixture['round']} · Gara FIPAV n. {number} · {SYNC_TAG}",
            )
            db.add(match)
            created += 1

        db.commit()
        logger.warning("FIPAV sync 2026-12-05 completato: nuove=%s aggiornate=%s conflitti=%s", created, updated, conflicts)
        return {"created": created, "existing": len(fixtures) - created, "updated": updated, "conflicts": conflicts, "team_id": team.id}
    except Exception:
        db.rollback()
        raise
