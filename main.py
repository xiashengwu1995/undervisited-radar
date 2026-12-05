#!/usr/bin/env python3
"""Undervisited Radar: rank the games most likely to break out.

Reads one snapshot from /input/<id>.in and writes {"ranked": [...]} to
/output/<id>.out.  Standard library only, fully deterministic.

Model summary
-------------
Each eligible game (visits < 25,000) gets a composite score built from:

* recent volume      -- log of the mean daily visits over the last 3 days;
* sustained growth   -- slope of log1p(daily visits) over the game's life
                        in the window (a steady climber, not a flat line);
* feasibility        -- log of a 30-day projection (recent level compounded
                        at the capped growth slope) over the visits still
                        needed to reach 100,000;
* half-window growth -- last-half vs first-half daily visits;
* spike penalty      -- one dominant day inside the last 3 days is the mark
                        of a one-day spike that fades, so it is penalised;
* peak-share penalty -- one day carrying a large share of the whole window
                        is likewise penalised.

Favourites ratio and session length were tested during calibration and
carried no extra signal once the terms above were in, so their fitted
weights are zero.

List-length policy
------------------
Picks are taken from the top of the ranking while their score clears an
absolute bar and stays within a window of the top score, at most 10 picks.
In a strongly viral week (platform drift at least 1.45) with at least six
picks already selected, the list is filled to 10 from the ranking: viral
weeks hold more than 10 breakouts, so the score's denominator is already
capped at 10 ranks and extra picks can only add credit, never dilute it.
The fill is deliberately gated on both drift and pick count, because a
merely warm week with few breakouts would be diluted by extra picks.
The platform-wide drift (last 7 days vs first 7 days of total daily
visits, all games) separates dead weeks from live ones: when the drift is
weak the estimated chance of any breakout is low enough that the program
answers with an empty list, which is the only scoring answer in a week
where nothing breaks out.  Tiny snapshots (the brief's example has two
games) skip the drift rule and name the single best eligible game.
"""

import json
import math
import os
import sys

# Fitted on the 12 public practice snapshots (see README.md).
W_LOG_LAST = 0.3126
W_SLOPE = 0.5035
W_FAVR = 0.0
W_SESS = 0.0
W_FEAS = 0.0993
W_SPIKE = 1.7353
W_PEAK = 3.4862
W_GR = 0.0336

PICK_BAR = 2.6861        # minimum composite score for a pick
TOP_WINDOW = 3.0245      # picks must be within this of the top score
EMPTY_DRIFT = 1.07       # below this platform drift, answer empty
EMPTY_TOP = 12.1621      # ... provided the best game is also below this
MAX_PICKS = 10
SMALL_SNAPSHOT = 50      # fewer games than this: skip the drift rule
VIRAL_DRIFT = 1.45       # platform drift of a strongly viral week
VIRAL_MIN_PICKS = 6      # fill to 10 only when this many already qualify


def game_features(game):
    daily = game.get("daily_visits") or []
    d = [float(x) for x in daily]
    n = len(d)
    visits = game.get("visits", 0) or 0
    favorites = game.get("favorites", 0) or 0
    favr = (favorites / visits) if visits > 0 else 0.0
    sess = float(game.get("avg_session_min", 0) or 0)

    if n >= 3:
        last3 = sum(d[-3:]) / 3.0
    elif n:
        last3 = sum(d) / n
    else:
        last3 = 0.0
    if n >= 5:
        last5 = sum(d[-5:]) / 5.0
    else:
        last5 = last3

    total = sum(d)
    peak = max(d) if d else 0.0
    peak_share = (peak / total) if total > 0 else 0.0

    # Growth slope of log1p(daily) from the first non-zero day onward.
    first_nz = n
    for i, x in enumerate(d):
        if x > 0:
            first_nz = i
            break
    seg = d[first_nz:]
    slope = 0.0
    if len(seg) >= 3:
        ys = [math.log1p(x) for x in seg]
        m = len(seg)
        mx = sum(range(m)) / m
        my = sum(ys) / m
        den = sum((x - mx) ** 2 for x in range(m))
        if den:
            slope = sum((x - mx) * (y - my) for x, y in zip(range(m), ys)) / den

    if n >= 2:
        half = n // 2
        first_half = sum(d[:half]) / max(1, half)
        last_half = sum(d[half:]) / max(1, n - half)
    else:
        first_half = last_half = last3
    gr = (last_half + 10.0) / (first_half + 10.0)

    if n >= 3 and last3 > 0:
        spike = max(d[-3:]) / last3
    else:
        spike = 1.0

    need = max(1, 100000 - visits)

    # 30-day projection: recent level compounded at the capped slope.
    rate = math.exp(max(-0.10, min(0.28, slope)))
    cur = last5
    gain = 0.0
    for _ in range(30):
        cur *= rate
        gain += cur
    feas = math.log((gain + 1.0) / need)

    score = (
        W_LOG_LAST * math.log1p(last3)
        + W_SLOPE * slope * 10.0
        + W_FAVR * favr * 40.0
        + W_SESS * sess * 0.15
        + W_FEAS * feas
        - W_SPIKE * max(0.0, spike - 1.6)
        - W_PEAK * max(0.0, peak_share - 0.22) * 5.0
        + W_GR * math.log(max(0.2, min(4.0, gr)))
    )
    return score


def platform_drift(games):
    first = 0.0
    last = 0.0
    for game in games:
        daily = game.get("daily_visits") or []
        first += sum(daily[:7])
        last += sum(daily[-7:])
    if first <= 0:
        return 1.0
    return last / first


def choose_ranked(games):
    eligible = [g for g in games if (g.get("visits", 0) or 0) < 25000]
    if not eligible:
        return []
    scored = [(game_features(g), g["id"]) for g in eligible]
    scored.sort(key=lambda t: (-t[0], t[1]))

    if len(games) < SMALL_SNAPSHOT:
        return [scored[0][1]]

    drift = platform_drift(games)
    top_score = scored[0][0]
    if drift < EMPTY_DRIFT and top_score < EMPTY_TOP:
        return []

    picks = []
    for s, gid in scored:
        if len(picks) >= MAX_PICKS:
            break
        if s >= PICK_BAR and s >= top_score - TOP_WINDOW:
            picks.append(gid)
        else:
            break

    if drift >= VIRAL_DRIFT and len(picks) >= VIRAL_MIN_PICKS:
        chosen = set(picks)
        for s, gid in scored:
            if len(picks) >= MAX_PICKS:
                break
            if gid not in chosen:
                picks.append(gid)
                chosen.add(gid)
    return picks


def main():
    # The harness mounts /input and /output in its container and names the
    # same paths in these variables; on a host run (the process driver) the
    # variables point at the host directories instead.  Prefer the variable,
    # fall back to the container path.
    in_dir = os.environ.get("MAKEFUN_INPUT_DIR", "/input")
    out_dir = os.environ.get("MAKEFUN_OUTPUT_DIR", "/output")
    names = sorted(fn for fn in os.listdir(in_dir) if fn.endswith(".in"))
    if not names:
        return 0
    name = names[0]
    case_id = name[:-3]
    with open(os.path.join(in_dir, name), "r", encoding="utf-8") as fh:
        snapshot = json.load(fh)
    games = snapshot.get("games") or []
    ranked = choose_ranked(games)
    os.makedirs(out_dir, exist_ok=True)
    payload = json.dumps({"ranked": ranked})
    with open(os.path.join(out_dir, case_id + ".out"), "w", encoding="utf-8") as fh:
        fh.write(payload + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
