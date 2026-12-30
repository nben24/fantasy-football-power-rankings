"""Write one week's column, whichever kind that week calls for.

The app, its rewrite button and the Tuesday run all come through here, so a
playoff week can't be written as a ranking by one of them and not the others.
"""

from src import memory, narratives, playoffs, rankings


def write_week(league: dict, week: int, week_data: dict, feedback: str = "") -> dict:
    """Rank, write and save `week`. `week_data` must already hold its teams
    and matchups. Returns the writeups that were saved."""
    memory.save_week(league, week, week_data)
    ranked = rankings.compute_power_rankings(league, week)
    week_data["rankings"] = ranked
    memory.save_week(league, week, week_data)
    context = week_data.get("context", "")

    # Storyline updates append, so a week written a second time would log its
    # events twice. Done here so every path gets it, and only in memory: if a
    # model call fails, the saved file still has the old events.
    memory.remove_storyline_events_for_week(league, week)

    if week_data.get("playoffs"):
        final = playoffs.write_column(league, week, ranked, context, feedback)
        week_data.pop("angles", None)
    else:
        found = narratives.find_comedic_angles(league, week, ranked, context)
        narratives.apply_storyline_updates(league, week, found.get("storyline_updates", []))
        # Two real runs showed the model can't hold the fraud-framing cap by
        # itself, so it's enforced in code.
        capped = narratives.cap_fraud_lens_angles(found.get("team_angles", []), ranked)
        draft = narratives.generate_writeups(league, week, ranked, context, capped)
        final = narratives.critique_and_revise(league, week, ranked, context, draft)
        week_data["angles"] = capped  # kept for single-team regeneration

    week_data["writeups"] = final
    memory.save_week(league, week, week_data)
    return final
