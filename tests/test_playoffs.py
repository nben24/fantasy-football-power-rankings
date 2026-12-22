import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import column, data_validation, espn_sync, memory, narratives, playoffs, site_build, weekly_run

NAMES = ["One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight"]
REG = 3   # regular-season weeks; playoffs are weeks 4 (quarters), 5, 6

REGULAR = [
    [("One", 150, "Eight", 80), ("Two", 120, "Seven", 90), ("Three", 110, "Six", 100), ("Four", 105, "Five", 95)],
    [("One", 140, "Seven", 85), ("Two", 130, "Eight", 70), ("Three", 100, "Five", 90), ("Four", 99, "Six", 98)],
    [("One", 125, "Two", 120), ("Three", 111, "Four", 101), ("Five", 97, "Six", 92), ("Seven", 88, "Eight", 60)],
]
QUARTERS = [("One", 101, None, 0), ("Two", 102, None, 0), ("Six", 130, "Three", 90), ("Four", 115, "Five", 114),
            ("Seven", 95, "Eight", 94)]
SEMIS = [("One", 90, "Four", 120), ("Six", 99, "Two", 140), ("Three", 100, "Five", 80), ("Seven", 70, "Eight", 75)]
FINAL = [("Four", 111, "Two", 133), ("One", 100, "Six", 90), ("Three", 88, "Seven", 77)]


def client(through, current=None, suffix=""):
    """A fake ESPN league with weeks 1..through played."""
    weeks = (REGULAR + [QUARTERS, SEMIS, FINAL])
    teams = {n: NS(team_name=n + suffix, standing=i + 1, owners=[], scores=[], outcomes=[], mov=[], schedule=[],
                   playoff_pct=100.0) for i, n in enumerate(NAMES)}
    for i, wk in enumerate(weeks):
        for a, sa, b, sb in wk:
            for me, own, opp, theirs in ((a, sa, b, sb), (b, sb, a, sa)):
                if me is None:
                    continue
                t, o = teams[me], teams[opp] if opp else teams[me]
                played = i < through
                t.schedule.append(o)
                t.scores.append(float(own) if played else 0.0)
                t.mov.append(float(own - theirs) if played and opp else 0.0)
                t.outcomes.append(("W" if own > theirs else "L") if played and opp else "U")
        for n, t in teams.items():     # nobody scheduled that week
            if len(t.schedule) == i:
                t.schedule.append(t); t.scores.append(0.0); t.mov.append(0.0); t.outcomes.append("U")
    current = current or through + 1

    def box_scores(week):
        week = min(week, current)      # ESPN's library answers with the current week
        out = []
        for a, sa, b, sb in weeks[week - 1]:
            kind = "NONE"
            if week > REG:
                top = {4: {"One", "Two", "Three", "Four"}, 5: {"One", "Two"}, 6: {"Four"}}[week]
                kind = playoffs.BRACKET if {a, b} & top else "LOSERS_CONSOLATION_LADDER"
            out.append(NS(matchup_type=kind, home_team=teams[a], away_team=teams[b] if b else 0,
                          home_score=float(sa), away_score=float(sb), home_projected=100.0, away_projected=99.0,
                          home_lineup=[], away_lineup=[]))
        return out

    return NS(teams=list(teams.values()), current_week=current, box_scores=box_scores,
              standings_weekly=lambda w: list(teams.values()),
              settings=NS(reg_season_count=REG, playoff_team_count=6, playoff_matchup_period_length=1,
                          matchup_periods={str(i): [i] for i in range(1, 7)}))


def league_through(tmp_path, week, monkeypatch=None):
    memory.LEAGUES_DIR = tmp_path / "leagues"
    lg = {"id": "p", "name": "Playoff League", "weeks": {}, "espn_league_id": "1", "espn_season": 2026}
    for wk in range(1, week + 1):
        data = data_validation.normalize_extracted_data(lg, espn_sync.build_week(client(wk), wk))
        assert data_validation.reconciliation_summary(data_validation.reconcile_week(lg, wk, data))[1] == 0
        data["rankings"] = [{"name": n, "rank": i + 1, "record": "0-0-0", "key_factors": []}
                            for i, n in enumerate(NAMES)]
        memory.save_week(lg, wk, data)
    return lg


def info_for(week, **kw):
    return playoffs.snapshot(client(week, **kw), week)


def test_the_regular_season_has_no_bracket():
    assert playoffs.snapshot(client(3), 3) is None
    assert "playoffs" not in espn_sync.build_week(client(3), 3)


def test_a_bye_is_alive_and_a_loser_is_out():
    """The first playoff column mocked two byes for not playing and called a
    team that had just lost its quarterfinal 'still in the playoffs'."""
    st = playoffs.status(info_for(4))
    assert st["byes"] == ["One", "Two"]
    assert st["alive"] == ["One", "Two", "Four", "Six"]
    assert st["out_now"] == ["Three", "Five"]


def test_rounds_are_named_from_the_final_backwards():
    assert [info_for(w)["round"] for w in (4, 5, 6)] == ["Quarterfinals", "Semifinals", "Championship"]


def test_next_round_comes_from_espn_once_it_has_moved_on():
    assert {(g["a"], g["b"]) for g in info_for(4)["next"]} == {("One", "Four"), ("Six", "Two")}


def test_next_round_is_never_this_weeks_games_in_disguise():
    """Asked for a future week, ESPN's library returns the current one."""
    assert info_for(4, current=4)["next"] == []
    final = info_for(5, current=5)["next"]
    assert [{g["a"], g["b"]} for g in final] == [{"Four", "Two"}]


def test_the_final_crowns_a_champion():
    info = info_for(6)
    st = playoffs.status(info)
    assert (st["champion"], st["runner_up"], st["alive"]) == ("Two", "Four", [])
    assert playoffs.results_line(info) == "Two beat Four to win the league."


def test_espn_decides_a_tied_playoff_game():
    c = client(4)
    four = next(t for t in c.teams if t.team_name == "Four")
    assert playoffs._won(four, 4, 100.0, 100.0) is True


def test_playoff_games_do_not_change_records(tmp_path):
    lg = league_through(tmp_path, 4)
    rec = {t["name"]: t["record"] for t in lg["weeks"]["4"]["teams"]}
    assert rec["Four"] == "2-1-0" and rec["Six"] == "0-3-0"


def test_a_playoff_game_that_moved_a_record_fails_the_checks(tmp_path):
    lg = league_through(tmp_path, 3)
    data = data_validation.normalize_extracted_data(lg, espn_sync.build_week(client(4), 4))
    next(t for t in data["teams"] if t["name"] == "Four")["record"] = "3-1-0"
    failed = [r for r in data_validation.reconcile_week(lg, 4, data) if r["status"] == "fail"]
    assert [(r["team"], r["check"]) for r in failed] == [("Four", "record")]


def test_bracket_names_are_cleaned_like_every_other_name(tmp_path):
    lg = league_through(tmp_path, 3)
    data = data_validation.normalize_extracted_data(lg, espn_sync.build_week(client(4, suffix=" "), 4))
    p = data["playoffs"]
    used = {n for g in p["games"] + p["next"] + p["season_games"] for n in (g["a"], g["b"]) if n}
    assert used == set(NAMES) and set(p["seeds"]) == set(NAMES[:6])


def test_facts_state_the_stakes(tmp_path):
    lg = league_through(tmp_path, 4)
    facts = playoffs.build_facts(lg, 4, lg["weeks"]["4"]["rankings"])
    assert "ELIMINATED, season over: Three" in facts
    assert "FIRST-ROUND BYES" in facts and "(1) One" in facts
    assert "CONSOLATION GAMES" in facts
    assert "playoff odds" not in facts and "spots in the rankings" not in facts


def test_superlatives_only_cover_the_regular_season():
    lines = "\n".join(playoffs.season_superlatives(info_for(6)))
    assert "highest score: One, 150.0 in week 1" in lines
    assert "lowest score: Eight, 60.0 in week 3" in lines


def test_numbers_missing_from_the_facts_are_caught():
    col = {"headline": "x", "storylines": [{"title": "t", "text": "Won by 45, scored 160, and lost 3 times."}], "awards": []}
    assert playoffs.unsupported_numbers(col, "scored 159.88, won by 44.28") == ["45", "3"]


def test_two_week_rounds_stop_rather_than_guess():
    c = client(4)
    c.settings.playoff_matchup_period_length = 2
    with pytest.raises(ValueError):
        playoffs.snapshot(c, 4)


def _fake_writer(monkeypatch, calls):
    def fake(system, user, tool):
        calls.append(tool["name"])
        return {"headline": "Seeds Mean Nothing",
                "storylines": [{"title": "Three Is Out", "teams": ["Three", "Nobody"], "text": "Go home."}],
                "awards": [{"title": "Champ", "team": "Two", "reason": "Won it."}]}
    monkeypatch.setattr(narratives, "_call_forced_tool", fake)


def test_a_playoff_week_is_written_as_storylines_not_a_ranking(tmp_path, monkeypatch):
    calls = []
    _fake_writer(monkeypatch, calls)
    lg = league_through(tmp_path, 4)
    out = column.write_week(lg, 4, lg["weeks"]["4"])
    assert set(calls) == {"record_playoff_column"}
    assert out["tiers"] == [] and out["team_writeups"] == []
    assert out["storylines"][0]["teams"] == ["Three"]
    assert out["awards"] == [], "season awards belong to the championship week"
    text = playoffs.format_text("Playoff League", 4, lg["weeks"]["4"], "---")
    assert "🛋️ Bye: (1) One, (2) Two" in text and "NEXT WEEK: SEMIFINALS" in text
    assert "POWER RANKINGS" not in text


def test_the_site_shows_the_bracket_and_still_no_managers(tmp_path, monkeypatch):
    _fake_writer(monkeypatch, [])
    lg = league_through(tmp_path, 6)
    for t in lg["weeks"]["6"]["teams"]:
        t["manager"] = "Real Person"
    column.write_week(lg, 6, lg["weeks"]["6"])
    lg["site_published_week"] = 6
    data = site_build.league_data(lg)
    p = data["weeks"][-1]["playoffs"]
    assert p["champion"] == "Two" and [r["name"] for r in p["rounds"]] == ["Quarterfinals", "Semifinals", "Championship"]
    assert "Real Person" not in str(data)
    site_build.build_site(tmp_path / "out", [lg])
    assert (tmp_path / "out" / lg["site_slug"] / "og" / "week-6.png").exists()


def test_a_bye_does_not_hold_up_the_early_run():
    """Byes stay undecided on ESPN until it rolls the week over."""
    assert weekly_run.week_is_final(client(4, current=4), 4) is True
    assert weekly_run.week_is_final(client(3, current=4), 4) is False


def test_the_tuesday_run_stops_after_the_championship(tmp_path, monkeypatch):
    lg = league_through(tmp_path, 6)
    lg["weeks"]["6"]["writeups"] = {"team_writeups": []}
    memory.save_league(lg)
    monkeypatch.setattr(espn_sync, "connect", lambda *a, **k: client(6))
    r = weekly_run.run_league("p")
    assert (r.status, r.detail) == ("skipped", "season is over")


def test_a_story_that_never_says_who_it_is_about_is_caught():
    col = {"storylines": [
        {"title": "Wrong Twice", "teams": ["BIG RIG", "Rowdy Rhonda"], "text": "You won anyway. Rhonda is next."},
        {"title": "Canción Rolls", "teams": ["CANCIÓN ❤️"], "text": "Again."}]}
    assert playoffs.unnamed_teams(col) == ['"Wrong Twice" never names BIG RIG']
