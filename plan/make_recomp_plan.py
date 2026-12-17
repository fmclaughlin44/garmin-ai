"""
Generates plan/plan.json for the Winter Recomp -> Nagano Marathon block.

Unlike the marathon block (prose titles parsed by import_plan.py), the recomp
block is a fixed weekly structure, so this writes plan.json directly in the same
schema the pipeline reads. Reuses the lifting templates, rules and base paces
from marathon_plan.json; refreshes the athlete reference.

Weekly structure (Frank, Dec 2026): 4 lifts (2 upper, 2 lower) + 2 easy runs +
2 swims + 2 rest. Lifting-focused recomp through winter, long run ramps into a
Nagano build in spring.

  Mon  Lower (strength) + easy run
  Tue  Upper (strength) + swim
  Wed  Rest (optional easy swim)
  Thu  Lower (strength)
  Fri  Upper (strength) + swim
  Sat  Long easy run
  Sun  Rest

Usage:  python3 plan/make_recomp_plan.py
"""
import json
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE / "marathon_plan.json"
OUT = HERE / "plan.json"

NAGANO = date(2027, 4, 18)      # Sunday
MARATHON_MILES = 26.2188
BUILD_WEEKS = 8                 # final weeks before Nagano = marathon build
# Saturday long run by weeks-to-race during the build (0 == race week)
LONGRUN = {7: 8, 6: 10, 5: 12, 4: 14, 3: 16, 2: 18, 1: 10}


def week_template(mon_mi, sat_mi):
    # (weekday 0=Mon): session, kind, miles, key, lift, discipline
    return [
        (f"Lower (strength) + easy run {mon_mi}mi", "easy", mon_mi, False, "lower_a", "run"),
        ("Upper (strength) + swim", "cross", 0.0, False, "upper_push", "swim"),
        ("Rest (optional easy swim)", "rest", 0.0, False, None, "swim"),
        ("Lower (strength)", "rest", 0.0, False, "lower_b", None),
        ("Upper (strength) + swim", "cross", 0.0, False, "upper_pull", "swim"),
        (f"Long easy run {sat_mi}mi", "long", float(sat_mi), True, None, "run"),
        ("Rest", "rest", 0.0, False, None, None),
    ]


def build():
    src = json.loads(SRC.read_text())
    meta = src["meta"]
    lifting = src["lifting"]
    base_paces = meta["paces"]

    today = date.today()
    first_mon = today - timedelta(days=today.weekday())   # Monday of current week
    weeks = []
    d = first_mon
    while d <= NAGANO:
        weeks.append(d)
        d += timedelta(days=7)
    total = len(weeks)
    build_start = max(0, total - BUILD_WEEKS)

    days, weeks_meta = {}, []
    for i, wk_mon in enumerate(weeks):
        weeks_to_race = total - 1 - i
        in_build = i >= build_start
        if not in_build:
            mon_mi, sat_mi, label, pkey = 3.0, 6.0, "Winter Recomp", "recomp"
        else:
            sat_mi = LONGRUN.get(weeks_to_race, 6)
            mon_mi = 4.0
            if weeks_to_race <= 1:
                label, pkey = "Taper / Race Week", "taper"
            else:
                label, pkey = "Nagano Build", "build"

        tmpl = week_template(mon_mi, sat_mi)
        week_miles = 0.0
        for off in range(7):
            iso = (wk_mon + timedelta(days=off)).isoformat()
            session, kind, miles, key, lift, disc = tmpl[off]
            if iso == NAGANO.isoformat():
                session, kind, miles, key, lift, disc = (
                    "Nagano Marathon — RACE DAY", "race", MARATHON_MILES, True, None, "run")
            week_miles += miles
            days[iso] = {
                "session": session, "target": "", "kind": kind, "miles": miles,
                "key": key, "lift": lift, "discipline": disc,
                "phase": f"{label} — Week {i + 1}", "week": i + 1,
            }
        week_miles = round(week_miles, 1)
        for off in range(7):
            iso = (wk_mon + timedelta(days=off)).isoformat()
            days[iso]["week_miles_target"] = week_miles

        long_desc = "Nagano Marathon" if weeks_to_race == 0 else f"{sat_mi}mi"
        weeks_meta.append({
            "week": i + 1,
            "phase": f"{label} — Week {i + 1}",
            "headline": (f"{label} · long run {long_desc}" if in_build
                         else f"{label} · 4 lifts + 2 runs + 2 swims"),
            "miles_target": week_miles,
            "start": wk_mon.isoformat(),
            "end": (wk_mon + timedelta(days=6)).isoformat(),
            "long_run": long_desc,
            "phase_key": pkey,
        })

    athlete = dict(meta["athleteContext"])
    athlete.update({
        "vo2max": 55, "restingHR": 46, "weight_lb": 187,
        "marathonPR": "3:50:00", "longestRunEver": "marathon (26.2mi)",
    })

    return {
        "race": {
            "name": "Nagano Marathon",
            "date": NAGANO.isoformat(),
            "distance": "Marathon (26.2mi)",
            "goal": "Sub-3:45 (8:34/mi)",
            "goal_seconds": 13500,
            "floor": "Sub-4:00 (9:09/mi)",
            "start_time": "Morning start",
            "location": "Nagano, Japan (study-abroad semester)",
        },
        "block": {
            "start": "2026-11-16",
            "end": NAGANO.isoformat(),
            "weeks": total,
            "structure": "4 lifts (2 upper, 2 lower) + 2 easy runs + 2 swims; recomp → Nagano build",
            "context": "Winter Recomp → Nagano Marathon build",
        },
        "paces": {
            "marathon": base_paces["marathonPace"],
            "easy": base_paces["easy"],
            "long": base_paces["easy"],
            "tempo": base_paces["tempo"],
            "threshold": base_paces["tempo"],
            "cruise": base_paces["cruise"],
            "sub_four": base_paces["subFourMP"],
        },
        "athlete": athlete,
        "rules": meta["rules"],
        "lifting": lifting,
        "weeks": weeks_meta,
        "key_session_keywords": ["long run", "race day"],
        "days": days,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "generated_by": "plan/make_recomp_plan.py (Winter Recomp → Nagano)",
    }


if __name__ == "__main__":
    plan = build()
    OUT.write_text(json.dumps(plan, indent=2))
    print(f"Wrote {OUT}: {len(plan['days'])} days, {plan['block']['weeks']} weeks")
    print(f"  race: {plan['race']['name']} {plan['race']['date']} ({plan['race']['goal']})")
    print(f"  block: {plan['block']['context']}")
    print("  first 3 weeks volume: " + ", ".join(
        f"W{w['week']} {w['miles_target']}mi [{w['phase_key']}]" for w in plan['weeks'][:3]))
    print("  last 3 weeks: " + ", ".join(
        f"W{w['week']} {w['miles_target']}mi [{w['phase_key']}]" for w in plan['weeks'][-3:]))
