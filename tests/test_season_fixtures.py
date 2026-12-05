"""Test dell'import calendario con SQLite isolato (nessun DB di produzione)."""
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import models
from app.database import Base
from app.season_fixtures import seed_magic_volley_2026_27


def test_import_18_matches_once_and_preserves_results():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    try:
        first = seed_magic_volley_2026_27(session)
        assert first["created"] == 18
        assert session.query(models.Match).count() == 18
        games = session.query(models.Match).all()
        assert sum(1 for match in games if match.is_home) == 10
        assert sum(1 for match in games if not match.is_home) == 8
        assert len({m.notes.split('Gara FIPAV n. ')[1].split(' ')[0] for m in games}) == 18
        assert sum(m.status == models.MatchStatus.played for m in games) == 4
        assert sum(m.home_sets or 0 for m in games) == 2
        assert sum(m.away_sets or 0 for m in games) == 12
        assert any("Gara FIPAV n. 270" in (m.notes or "") for m in games)

        first_match = next(m for m in games if "Gara FIPAV n. 181" in m.notes)
        assert first_match.status == models.MatchStatus.played
        assert (first_match.home_sets, first_match.away_sets) == (1, 3)
        assert first_match.set_scores == "26-24, 29-31, 20-25, 11-25"
        first_match.set_scores = "26-24, 29-31, 20-25, 11-25"
        session.commit()
        second = seed_magic_volley_2026_27(session)
        assert second["created"] == 0
        assert second["existing"] == 18
        assert session.query(models.Match).count() == 18
        session.refresh(first_match)
        assert first_match.status == models.MatchStatus.played
        assert (first_match.home_sets, first_match.away_sets) == (1, 3)
    finally:
        session.close()
        engine.dispose()


def test_existing_scheduled_181_receives_official_result_without_touching_other_matches():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    try:
        team = models.Team(name="Prima Divisione Femminile", category="Prima Divisione Femminile", season="2026/2027")
        session.add(team)
        session.flush()
        match = models.Match(
            home_team_id=team.id,
            home_team_name="MAGIC VOLLEY ADELFIA A.S.D.",
            away_team_name="EUREKA GAS&POWER RAINBOW SPORT",
            is_home=True,
            match_date=__import__("datetime").datetime(2026, 10, 31, 18),
            status=models.MatchStatus.scheduled,
        )
        session.add(match)
        session.commit()
        result = seed_magic_volley_2026_27(session)
        session.refresh(match)
        assert result["created"] == 17
        assert match.status == models.MatchStatus.played
        assert (match.home_sets, match.away_sets) == (1, 3)
        assert match.set_scores == "26-24, 29-31, 20-25, 11-25"
        assert session.query(models.Match).count() == 18

        # Un risultato amministrativo successivo non deve essere sovrascritto.
        match.home_sets = 2
        match.away_sets = 3
        session.commit()
        seed_magic_volley_2026_27(session)
        session.refresh(match)
        assert (match.home_sets, match.away_sets) == (2, 3)
    finally:
        session.close()
        engine.dispose()


def test_sync_existing_rescheduled_and_reversed_fixtures():
    from datetime import datetime
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    try:
        seed_magic_volley_2026_27(session)
        games = {int(m.notes.split("Gara FIPAV n. ")[1].split(" ")[0]): m for m in session.query(models.Match).all()}
        old = games[198]
        return_game = games[243]
        original_id = old.id
        return_id = return_game.id
        old.notes = old.notes.split(" · Sync FIPAV")[0]
        old.home_team_name, old.away_team_name = old.away_team_name, old.home_team_name
        old.is_home = False
        old.match_date = datetime(2026, 11, 22, 19, 30)
        old.status = models.MatchStatus.scheduled
        old.home_sets = old.away_sets = old.set_scores = None
        games[187].notes = games[187].notes.split(" · Sync FIPAV")[0]
        games[187].match_date = datetime(2026, 11, 8, 11)
        games[187].reminder_sent = True
        session.commit()
        result = seed_magic_volley_2026_27(session)
        assert result["created"] == 0
        assert result["updated"] == 2
        assert result["conflicts"] == 0
        assert session.query(models.Match).count() == 18
        assert old.id == original_id and return_game.id == return_id
        assert old.is_home and return_game.is_home
        assert old.status == models.MatchStatus.played
        assert (old.home_sets, old.away_sets) == (0, 3)
        assert old.match_date == datetime(2026, 11, 22, 18)
        assert return_game.match_date == datetime(2027, 2, 6, 18)
        assert games[187].match_date == datetime(2027, 1, 6, 17, 30)
        assert games[187].reminder_sent is False
        games[187].match_date = datetime(2027, 1, 6, 18)
        session.commit()
        result = seed_magic_volley_2026_27(session)
        assert result["created"] == result["updated"] == result["conflicts"] == 0
        assert games[187].match_date == datetime(2027, 1, 6, 18)
    finally:
        session.close()
        engine.dispose()
