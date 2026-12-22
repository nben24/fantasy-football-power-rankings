"""The playoff column: storylines about the bracket, not a ranking.

Once the regular season ends there is nothing left to rank. Run through the
weekly pipeline, the first playoff week mocked the top two seeds for "not
playing" (they had byes), said a team that had just been knocked out was
"still in the playoffs", and counted playoff games in regular-season records.
The writer had never been told any of it.

So the bracket is worked out here, from ESPN, and handed over as fact:

    snapshot      what ESPN says about the bracket (no LLM)
    status        who advanced, who is out, who rested (no LLM)
    build_facts   the above plus what happened to each team (no LLM)
    write_column  LLM call #1 writes storylines, #2 checks and sharpens them

Results, byes and next week's games are printed by code in every view, so the
prose never has to carry them.
"""

import json
import re
import unicodedata

from src import memory, narratives, occurrences, prompts

BRACKET = "WINNERS_BRACKET"
FORMAT = "playoffs"
ROUND_NAMES = {0: "Championship", 1: "Semifinals", 2: "Quarterfinals"}


# --- what ESPN says -------------------------------------------------------------

def _regular_season_weeks(client) -> int | None:
    n = getattr(getattr(client, "settings", None), "reg_season_count", None)
    return n if isinstance(n, int) and n > 0 else None


def final_week(client) -> int | None:
    """The championship week, or None if ESPN didn't say."""
    periods = getattr(getattr(client, "settings", None), "matchup_periods", None)
    if not isinstance(periods, dict) or not periods:
        return None
    return max(int(k) for k in periods)


def is_playoff_week(client, week: int) -> bool:
    reg = _regular_season_weeks(client)
    return reg is not None and week > reg


def round_name(week: int, last_week: int) -> str:
    return ROUND_NAMES.get(last_week - week, f"Playoffs, week {week}")


def _won(team, week: int, own, opp) -> bool:
    # ESPN breaks playoff ties itself, so its result outranks the score.
    outcomes = getattr(team, "outcomes", None) or []
    if len(outcomes) >= week and outcomes[week - 1] in ("W", "L"):
        return outcomes[week - 1] == "W"
    return own > opp


def _games(client, week: int, played: bool) -> list[dict]:
    out = []
    for box in client.box_scores(week):
        sides = [(t, s) for t, s in ((box.home_team, box.home_score), (box.away_team, box.away_score)) if t]
        if not sides:
            continue
        game = {"type": getattr(box, "matchup_type", None) or "NONE",
                "a": sides[0][0].team_name, "b": None, "sa": None, "sb": None, "winner": None}
        if len(sides) == 2:
            (ta, sa), (tb, sb) = sides
            game["b"] = tb.team_name
            if played:
                game.update(sa=round(sa, 2), sb=round(sb, 2),
                            winner=ta.team_name if _won(ta, week, sa, sb) else tb.team_name)
        out.append(game)
    return out


def _season_games(client, through: int) -> list[dict]:
    """Every game so far from ESPN's own schedule. The stored weeks can't
    stand in for this: some came from screenshots under older team names."""
    out, seen = [], set()
    for t in client.teams:
        for i, opp in enumerate((getattr(t, "schedule", None) or [])[:through]):
            key = (i, frozenset((id(t), id(opp))))
            if opp is t or key in seen:
                continue
            seen.add(key)
            out.append({"week": i + 1, "a": t.team_name, "b": opp.team_name,
                        "sa": round(t.scores[i], 2), "sb": round(opp.scores[i], 2)})
    return sorted(out, key=lambda g: g["week"])


def snapshot(client, week: int) -> dict | None:
    """The bracket as of `week`, or None in the regular season."""
    last = final_week(client)
    if not is_playoff_week(client, week) or last is None or week > last:
        return None
    settings = client.settings
    if getattr(settings, "playoff_matchup_period_length", 1) not in (1, None):
        # Better no column than one that calls a half-finished round final.
        raise ValueError("This league plays multi-week playoff rounds, which aren't supported yet.")
    reg = _regular_season_weeks(client)

    bracket = []
    for wk in range(reg + 1, week + 1):
        games = _games(client, wk, played=True)
        if wk == week:
            this_week = games
        bracket.append({"week": wk, "round": round_name(wk, last),
                        "games": [g for g in games if g["type"] == BRACKET]})

    upcoming = []
    if week < last:
        # box_scores() silently answers with the current week when asked for a
        # later one, so only ask once ESPN has moved on.
        if int(client.current_week) > week:
            upcoming = [g for g in _games(client, week + 1, played=False) if g["type"] == BRACKET]
        elif week + 1 == last:
            finalists = [g["winner"] for g in bracket[-1]["games"] if g["winner"]]
            if len(finalists) == 2:
                upcoming = [{"type": BRACKET, "a": finalists[0], "b": finalists[1],
                             "sa": None, "sb": None, "winner": None}]

    n_seeds = int(getattr(settings, "playoff_team_count", 0) or 0)
    return {
        "round": round_name(week, last), "week": week, "final_week": last, "regular_season_weeks": reg,
        "seeds": {t.team_name: t.standing for t in client.teams if t.standing and t.standing <= n_seeds},
        "games": this_week, "bracket": bracket, "next": upcoming,
        "season_games": _season_games(client, week),
    }


def rename(info: dict, fix) -> dict:
    """Apply `fix` to every team name, so they match the rest of the week."""
    def game(g):
        for k in ("a", "b", "winner"):
            if g.get(k):
                g[k] = fix(g[k])
    info["seeds"] = {fix(k): v for k, v in info["seeds"].items()}
    # `games` and `bracket` share dicts straight after a pull; fix each once.
    lists = [info["games"], info["next"], info["season_games"], *(r["games"] for r in info["bracket"])]
    for g in {id(g): g for lst in lists for g in lst}.values():
        game(g)
    return info


# --- who is still alive -----------------------------------------------------------

def status(info: dict) -> dict:
    now = [g for g in info["games"] if g["type"] == BRACKET]
    advanced = [g["winner"] for g in now if g["b"] and g["winner"]]
    out = [g["b"] if g["winner"] == g["a"] else g["a"] for g in now if g["b"] and g["winner"]]
    byes = [g["a"] for g in now if not g["b"]]
    by_seed = lambda names: sorted(names, key=lambda n: info["seeds"].get(n, 99))  # noqa: E731
    done = info["week"] == info["final_week"]
    earlier = [g["b"] if g["winner"] == g["a"] else g["a"]
               for r in info["bracket"] if r["week"] < info["week"]
               for g in r["games"] if g["b"] and g["winner"]]
    return {"champion": advanced[0] if done and advanced else None,
            "runner_up": out[0] if done and out else None,
            "alive": [] if done else by_seed(advanced + byes),
            "byes": by_seed(byes), "out_now": by_seed(out), "out_earlier": by_seed(earlier)}


def _seeded(info: dict, name: str) -> str:
    seed = info["seeds"].get(name)
    return f"({seed}) {name}" if seed else name


def results_line(info: dict) -> str:
    """One plain sentence of results, for link previews."""
    st = status(info)
    if st["champion"]:
        return f"{st['champion']} beat {st['runner_up']} to win the league."
    names = st["alive"]
    listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    return f"Still alive: {listed}. Knocked out: {', '.join(st['out_now'])}."


# --- facts for the writer ----------------------------------------------------------

def _meetings(info: dict, a: str, b: str, before: int = 99) -> str:
    met = [g for g in info["season_games"] if {g["a"], g["b"]} == {a, b} and g["week"] < before]
    if not met:
        return "had not played each other this season"
    parts = []
    for g in met:
        hi, lo = (("a", "sa"), ("b", "sb")) if g["sa"] >= g["sb"] else (("b", "sb"), ("a", "sa"))
        parts.append(f"week {g['week']}: {g[hi[0]]} won {g[hi[1]]}-{g[lo[1]]}")
    return "met earlier this season -- " + "; ".join(parts)


def _recent_form(info: dict, name: str, n: int = 4) -> str:
    rows = []
    for g in info["season_games"]:
        if name in (g["a"], g["b"]):
            own, opp, other = ((g["sa"], g["sb"], g["b"]) if g["a"] == name else (g["sb"], g["sa"], g["a"]))
            rows.append(f"W{g['week']} {'beat' if own > opp else 'lost to'} {other} {own}-{opp}")
    return "; ".join(rows[-n:])


def season_superlatives(info: dict) -> list[str]:
    """Regular-season bests and worsts, computed so the wrap-up can't guess."""
    games = [g for g in info["season_games"] if g["week"] <= info["regular_season_weeks"]]
    if not games:
        return []
    sides = [(g["sa"], g["a"], g["b"], g["week"]) for g in games] + \
            [(g["sb"], g["b"], g["a"], g["week"]) for g in games]
    hi, lo = max(sides), min(sides)
    margin = lambda g: abs(g["sa"] - g["sb"])  # noqa: E731
    big, close = max(games, key=margin), min(games, key=margin)
    win = lambda g: (g["a"], g["b"]) if g["sa"] >= g["sb"] else (g["b"], g["a"])  # noqa: E731

    totals, wins, expected = {}, {}, {}
    for wk in {g["week"] for g in games}:
        scores = {t: s for s, t, _, w in sides if w == wk}
        for t, s in scores.items():
            totals[t] = totals.get(t, 0) + s
            others = [o for n, o in scores.items() if n != t]
            expected[t] = expected.get(t, 0) + sum(s > o for o in others) / max(1, len(others))
    for g in games:
        wins[win(g)[0]] = wins.get(win(g)[0], 0) + 1
    luck = {t: wins.get(t, 0) - expected[t] for t in totals}
    lucky, robbed = max(luck, key=luck.get), min(luck, key=luck.get)
    most, least = max(totals, key=totals.get), min(totals, key=totals.get)
    return [
        f"highest score: {hi[1]}, {hi[0]} in week {hi[3]} against {hi[2]}",
        f"lowest score: {lo[1]}, {lo[0]} in week {lo[3]} against {lo[2]}",
        f"biggest blowout: {win(big)[0]} beat {win(big)[1]} by {margin(big):.2f} in week {big['week']}",
        f"closest game: {win(close)[0]} beat {win(close)[1]} by {margin(close):.2f} in week {close['week']}",
        f"most total points: {most}, {totals[most]:.0f}",
        f"fewest total points: {least}, {totals[least]:.0f}",
        f"luckiest: {lucky}, {luck[lucky]:.1f} more wins than its weekly scores earned",
        f"unluckiest: {robbed}, {abs(luck[robbed]):.1f} fewer wins than its weekly scores earned",
    ]


def previous_columns(league: dict, week: int) -> list[str]:
    out = []
    for w in memory.sorted_week_numbers(league):
        wr = (memory.get_week(league, w) or {}).get("writeups") or {}
        if w < week and wr.get("format") == FORMAT:
            out += [f"week {w}: {s['title']} -- {s['text']}" for s in wr.get("storylines", [])]
    return out


def build_facts(league: dict, week: int, rankings: list[dict], context_text: str = "") -> str:
    week_data = memory.get_week(league, week) or {}
    info = week_data["playoffs"]
    st = status(info)
    detected = occurrences.detect(league, week, rankings)
    records = {t["name"]: narratives.tidy_record(t.get("record")) for t in week_data.get("teams", [])}
    proj = {}
    for m in week_data.get("matchups", []):
        proj[m["team_a"]], proj[m["team_b"]] = m.get("projected_a"), m.get("projected_b")
    happened = lambda n: occurrences.format_for_prompt(detected, n)  # noqa: E731

    L = [f"LEAGUE: {league.get('name')}", f"WEEK {week}: {info['round'].upper()} "
         f"(the regular season ended after week {info['regular_season_weeks']}; the championship is "
         f"week {info['final_week']})", ""]
    if league.get("league_notes"):
        L += ["PERSISTENT LEAGUE NOTES:", league["league_notes"], ""]
    if context_text:
        L += ["FROM THE COMMISSIONER (true; a setup for a joke, not something to report back):", context_text, ""]

    L.append(f"{info['round'].upper()} RESULTS. Win or go home:")
    for g in info["games"]:
        if g["type"] != BRACKET or not g["b"]:
            continue
        loser, sw, sl = (g["b"], g["sa"], g["sb"]) if g["winner"] == g["a"] else (g["a"], g["sb"], g["sa"])
        fate = "WON THE LEAGUE" if st["champion"] else "advances"
        L.append(f"  {_seeded(info, g['winner'])} {sw} beat {_seeded(info, loser)} {sl}")
        L.append(f"     {g['winner']} {fate}. {'Lost the final' if st['champion'] else 'ELIMINATED, season over'}: {loser}.")
        if proj.get(g["winner"]) is not None and proj.get(loser) is not None:
            L.append(f"     projected: {g['winner']} {proj[g['winner']]}, {loser} {proj[loser]}")
        L.append(f"     before this week they {_meetings(info, g['winner'], loser, week)}")
        for n in (g["winner"], loser):
            L.append(f"     {n} (regular season {records.get(n)}) -- {happened(n)}")
            L.append(f"        last four games: {_recent_form(info, n)}")
    L.append("")

    if st["byes"]:
        L.append("FIRST-ROUND BYES. Earned by finishing as a top seed. These teams did not play, "
                 "cannot have won or lost this week, and are through to the next round:")
        for n in st["byes"]:
            L += [f"  {_seeded(info, n)} (regular season {records.get(n)})",
                  f"     last four games: {_recent_form(info, n)}"]
        L.append("")

    if info["next"]:
        L.append(f"NEXT WEEK, {round_name(week + 1, info['final_week']).upper()}:")
        for g in info["next"]:
            if g["b"]:
                L.append(f"  {_seeded(info, g['a'])} vs {_seeded(info, g['b'])} ({_meetings(info, g['a'], g['b'])})")
        L.append("")
    if st["alive"]:
        L += [f"STILL ALIVE: {', '.join(st['alive'])}", ""]
    if st["out_earlier"]:
        L += [f"KNOCKED OUT IN AN EARLIER ROUND: {', '.join(st['out_earlier'])}", ""]

    rest = [g for g in info["games"] if g["type"] != BRACKET and g["b"]]
    if rest:
        L.append("CONSOLATION GAMES. These teams cannot win the league; nothing was at stake:")
        for g in rest:
            loser, sw, sl = (g["b"], g["sa"], g["sb"]) if g["winner"] == g["a"] else (g["a"], g["sb"], g["sa"])
            L.append(f"  {g['winner']} {sw} beat {loser} {sl}")
            for n in (g["winner"], loser):
                L.append(f"     {n} (regular season {records.get(n)}) -- {happened(n)}")
        L.append("")

    scored = sorted(((s, n) for m in week_data.get("matchups", [])
                     for n, s in ((m["team_a"], m.get("score_a")), (m["team_b"], m.get("score_b")))
                     if s is not None), reverse=True)
    L.append("SCOREBOARD, teams that played, highest first. Read placement claims off this list only:")
    L += [f"  #{i} {n} {s}" for i, (s, n) in enumerate(scored, 1)] + [""]

    if st["champion"]:
        L += ["REGULAR-SEASON SUPERLATIVES, computed. The only season-long claims allowed:",
              *(f"  {s}" for s in season_superlatives(info)), ""]

    seen, stories = set(), []
    for r in rankings:
        for s in memory.relevant_storylines_for_team(league, r["name"], week, narratives.STORYLINES_PER_TEAM):
            if s["id"] not in seen:
                seen.add(s["id"])
                stories.append(f"  \"{s['title']}\" ({', '.join(s['teams'])})")
                stories += [f"      W{e['week']}: {e['description']}" for e in s["events"]]
    if stories:
        L += ["RUNNING STORYLINES FROM THE REGULAR SEASON (odds and streaks in these are as of their week):",
              *stories, ""]
    before = previous_columns(league, week)
    if before:
        L += ["ALREADY SAID IN EARLIER PLAYOFF COLUMNS. Build on these, don't repeat them:",
              *(f"  {b}" for b in before), ""]
    return "\n".join(L) + narratives._previous_themes_block(league, week)


# --- writing ------------------------------------------------------------------------

TOOL = {
    "name": "record_playoff_column",
    "description": "Record the playoff column: a headline and its storylines.",
    "input_schema": {
        "type": "object",
        "properties": {
            "headline": {"type": "string", "description": "Short headline for the week. No week number."},
            "storylines": {
                "type": "array",
                "description": "The week's stories, biggest first.",
                "items": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string", "description": "A few words."},
                        "teams": {"type": "array", "items": {"type": "string"},
                                  "description": "Teams this story is about, names exactly as given."},
                        "text": {"type": "string", "description": "The story. Two or three sentences is normal. Hard ceiling 60 words."},
                    },
                    "required": ["title", "teams", "text"],
                },
            },
            "awards": {
                "type": "array",
                "description": "Season awards. Empty unless this is the championship week.",
                "items": {
                    "type": "object",
                    "properties": {"title": {"type": "string"}, "team": {"type": "string"},
                                   "reason": {"type": "string", "description": "One sentence, fact-based."}},
                    "required": ["title", "team", "reason"],
                },
            },
        },
        "required": ["headline", "storylines", "awards"],
    },
}

SYSTEM = f"""
You write a fantasy football league's playoff column for its group chat. The regular season is
over, so this is NOT a power ranking: no ranks, no tiers, no entry for every team. It is a
handful of storylines about the bracket, told by the funniest, meanest friend in the league.

WHAT MAKES A STORYLINE:
- Something at stake or something ridiculous: a favorite going home, an underdog still alive, a
  lineup decision that ended a season, a rematch with history, a grudge the bracket just set up.
- One idea each. If two games share a theme, that can be one story. If a game has nothing
  interesting in it, it gets a sentence inside another story or nothing.
- Bracket teams are the column. A consolation team earns a story only when what happened to it is
  genuinely funny; otherwise sweep the consolation games into one short item or skip them.
- Four to six stories in most weeks, fewer if the material is thin. The championship week is the
  season finale: lead with the champion, give the runner-up their due, then close the book on the
  season, and it may run longer.
- Keep them short. Two or three sentences is the normal size, and one good one can stand alone.
  Go longer only when the story needs it. None passes 60 words.

- The reader sees only the title and the text, so every story names the team it is about, early.

THE RESULTS ARE ALREADY PRINTED above your column: every score, who advanced, who got the byes,
and next week's games. Don't report them. Say what they mean and why it's funny.

STAKES YOU MUST GET RIGHT:
- A team listed as ELIMINATED is done. Never write as if it still has games that matter.
- A bye is a reward for a great season. The team was resting, not hiding, slumping or losing.
- Consolation wins do not advance anyone.
- Talk about next week as a preview. Never predict a result as if it were known.

VOICE: confident, rude, casual. Contractions, fragments, direct address. Talk TO managers.
Refer to the league, never to the act of writing the column.
{prompts.CORE_PRINCIPLE}
{prompts.COMPARISON_RULES}
NUMBERS: use one only when it is the joke. At most two in a story, whole numbers unless the
decimal is the point. Never mention a power score or strength of schedule.

FACTS:
- Use only what you were given. Never invent a stat, player, injury, trade, lineup move, quote or
  piece of history. Exaggerate the interpretation, never the fact.
- No season high, low, streak or "first time" claim unless the data states it.
- Sweeping words are facts too: only, every, always, never, all season, the one time. Use one
  only when the data covers the whole span and bears it out.
- Never guess why a player scored nothing.

Avoid hollow filler such as:
{prompts._BANNED_PHRASES_BLOCK}
"""

CHECK = """
Below is a draft of this column. Check it, fix it, and return the whole column.

1. ACCURACY FIRST. Take every claim in every story and find the line in the data that supports it:
   scores, margins, who beat whom, who is eliminated, who had a bye, head-to-head history, seeds,
   player points. Anything you can't point to gets corrected or cut.
   Then hunt for sweeping words (only, every, always, never, all season, the one week). Look for a
   counterexample in the results and running storylines; if there is one, or you can't rule it
   out, cut the claim.
2. Is anyone eliminated described as alive, or a bye team described as having played or lost?
3. Does a story just report a result that is already printed above the column? Rebuild it around
   what it says about the manager, or cut it.
4. Is it funny, and does it sound like a friend rather than a columnist performing? Make it
   plainer and meaner, not fancier.
5. Do two stories share a joke, a comparison or a sentence shape? Change one. If most of them lean
   on a "like a ..." comparison, keep the best and make the others plain.
6. Is any story longer than it needs to be? Cut it.
"""


def unsupported_numbers(column: dict, facts: str) -> list[str]:
    """Numbers in the prose that appear nowhere in the facts, even rounded.

    Differences the writer worked out itself also land here; the check pass is
    asked to confirm each one rather than having them deleted blindly."""
    known = set()
    for n in re.findall(r"\d+(?:\.\d+)?", facts.replace(",", "")):
        v = float(n)
        known |= {f"{v:g}", f"{int(v)}", f"{int(v + 0.5)}"}
    texts = [column.get("headline", "")]
    texts += [f"{s['title']} {s['text']}" for s in column.get("storylines", [])]
    texts += [f"{a['title']} {a['reason']}" for a in column.get("awards", [])]
    out = []
    for t in texts:
        for n in re.findall(r"\d+(?:\.\d+)?", t.replace(",", "")):
            if f"{float(n):g}" not in known and n not in out:
                out.append(n)
    return out


def unnamed_teams(column: dict) -> list[str]:
    """Stories about a team they never name. Talking to "you" reads fine to the
    writer, but the reader only sees the title and the text."""
    def words(s):
        plain = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
        return set(re.findall(r"[a-z0-9]{3,}", plain)) - {"the", "team", "and", "you"}
    out = []
    for s in column.get("storylines", []):
        said = words(f"{s['title']} {s['text']}")
        for t in s["teams"]:
            want = words(t)
            if want and not any(w in x or x in w for w in want for x in said if len(x) > 3 or x == w):
                out.append(f"\"{s['title']}\" never names {t}")
    return out


def _request(facts: str, feedback: str) -> str:
    note = f"\n\nTHE COMMISSIONER WANTS THIS CHANGED FROM THE LAST VERSION:\n{feedback}" if feedback else ""
    return f"{facts}{note}\n\nWrite this week's playoff column."


def write_column(league: dict, week: int, rankings: list[dict], context_text: str = "",
                 feedback: str = "") -> dict:
    """Two model calls: write, then fact-check and sharpen. Returns the stored shape."""
    facts = build_facts(league, week, rankings, context_text)
    info = memory.get_week(league, week)["playoffs"]
    draft = narratives._call_forced_tool(SYSTEM, _request(facts, feedback), TOOL)
    odd = unsupported_numbers(draft, facts)
    flag = (f"\n7. These numbers are not in the data. Verify the arithmetic or remove them: {', '.join(odd)}\n"
            if odd else "")
    lost = unnamed_teams(draft)
    if lost:
        flag += f"8. The reader can't tell who these are about. Name the team: {'; '.join(lost)}\n"
    final = narratives._call_forced_tool(
        SYSTEM, f"{_request(facts, feedback)}\n{CHECK}{flag}\nDRAFT:\n"
                f"{json.dumps(draft, indent=2, ensure_ascii=False)}", TOOL)

    names = {r["name"] for r in rankings}
    done = week == info["final_week"]
    return {
        "format": FORMAT,
        "week_theme": final["headline"],
        "storylines": [{"title": s["title"], "text": s["text"],
                        "teams": [t for t in s["teams"] if t in names]} for s in final["storylines"]],
        "awards": [a for a in final["awards"] if a["team"] in names] if done else [],
        "recap": results_line(info), "tiers": [], "team_writeups": [],
        "check_numbers": unsupported_numbers(final, facts),
    }


# --- group chat text ------------------------------------------------------------------

def is_playoff_column(week_data: dict) -> bool:
    return ((week_data or {}).get("writeups") or {}).get("format") == FORMAT


def result_lines(info: dict) -> list[str]:
    lines = []
    for g in info["games"]:
        if g["type"] == BRACKET and g["b"]:
            loser, sw, sl = (g["b"], g["sa"], g["sb"]) if g["winner"] == g["a"] else (g["a"], g["sb"], g["sa"])
            lines.append(f"✅ {_seeded(info, g['winner'])} {sw:.2f}")
            lines.append(f"❌ {_seeded(info, loser)} {sl:.2f}")
            lines.append("")
    byes = status(info)["byes"]
    if byes:
        lines += [f"🛋️ Bye: {', '.join(_seeded(info, n) for n in byes)}", ""]
    return lines


def format_text(league_name: str, week: int, week_data: dict, divider: str) -> str:
    """Plain text for the group chat, like the weekly export."""
    wr, info = week_data["writeups"], week_data["playoffs"]
    champion = status(info)["champion"]
    out = [f"🏆 WEEK {week} PLAYOFFS — {league_name}", f'"{wr["week_theme"]}"', "", divider, ""]
    if champion:
        out += [f"👑 YOUR CHAMPION: {champion}", ""]
    out += [info["round"].upper(), "", *result_lines(info), divider, ""]
    for s in wr["storylines"]:
        out += [s["title"].upper(), s["text"], ""]
    out += [divider, ""]
    if wr.get("awards"):
        out += ["🔥 SEASON AWARDS", ""]
        for a in wr["awards"]:
            out += [f"🏅 {a['title']} — {a['team']}", a["reason"], ""]
        out += [divider, ""]
    if info["next"]:
        out += [f"NEXT WEEK: {round_name(week + 1, info['final_week']).upper()}", ""]
        out += [f"⚔️ {_seeded(info, g['a'])} vs {_seeded(info, g['b'])}" for g in info["next"] if g["b"]]
    return "\n".join(out).rstrip() + "\n"
