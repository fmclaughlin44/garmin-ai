"""
Daily sync via the OFFICIAL Garmin Connect Personal API. Replaces sync_garmin.py
(the unofficial `garminconnect` path broken by Garmin's Cloudflare layer).

Populates garmin/store/ (per-day wellness + activities) in the exact shape
signals.py already reads -- so nothing downstream changes. Incremental: skips
days already stored except the last few (Garmin keeps revising recent sleep).

Run in the 3.12 env that has the client:
    conda activate garmin312
    python sync_personal.py --days 7

Reads GARMIN_PERSONAL_API_KEY from .env. Read-only against Garmin.
"""
import argparse
import os
import sys
import time
import traceback
from datetime import date, timedelta
from pathlib import Path

import store
import garmin_personal as gp

BASE = Path(__file__).resolve().parent
CALL_SPACING = 0.3   # pace calls; the client also paces internally


def load_env_and_cache():
    f = BASE / ".env"
    if f.exists():
        for line in f.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())
    # token cache -> a dir we own (~/.config/garmin isn't writable here)
    cache = BASE / ".apicache"
    (cache / ".config").mkdir(parents=True, exist_ok=True)
    os.environ["XDG_CONFIG_HOME"] = str(cache / ".config")
    os.environ["HOME"] = str(cache)


def has_real_data(day_data):
    """True if the fetch returned something worth storing (don't clobber a good
    cached day with an all-empty pull from a dropped request)."""
    s = day_data.get("stats") or {}
    return any(s.get(k) is not None for k in
               ("restingHeartRate", "bmrKilocalories", "totalSteps")) \
        or bool((day_data.get("sleep") or {}).get("dailySleepDTO"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7, help="How many days back to pull")
    ap.add_argument("--activities", type=int, default=20, help="Recent activities to check")
    ap.add_argument("--refresh", type=int, default=3,
                    help="Always re-pull this many newest days even if cached")
    ap.add_argument("--force", action="store_true", help="Re-pull every day in the window")
    args = ap.parse_args()

    load_env_and_cache()
    key = os.environ.get("GARMIN_PERSONAL_API_KEY")
    if not key:
        print("! GARMIN_PERSONAL_API_KEY not found in .env", file=sys.stderr); sys.exit(1)

    store.ensure_dirs()
    print("Authenticating with the Personal API...")
    try:
        client = gp.get_client(key)
    except ImportError:
        print("! Client not installed. In the 3.12 env:\n"
              "    python -m pip install garmin-connect-personal-api-python", file=sys.stderr)
        sys.exit(1)
    print("Authenticated.")

    today = date.today()
    day_list = [(today - timedelta(days=i)).isoformat() for i in range(args.days)]
    refresh_window = set(day_list[: max(args.refresh, 0)])

    pulled = skipped = failed = 0
    with client:
        for day_str in day_list:
            if not args.force and day_str not in refresh_window and store.has_day(day_str):
                skipped += 1
                continue
            time.sleep(CALL_SPACING)
            try:
                data = gp.fetch_day(client, day_str)
            except Exception as e:
                print(f"  {day_str}: fetch failed ({type(e).__name__}: {e})")
                failed += 1
                # Stop on an auth/rate problem rather than hammering.
                if "429" in str(e) or "401" in str(e) or "403" in str(e):
                    print("  Stopping (auth/rate limit). Data pulled so far is saved.")
                    break
                continue
            if not has_real_data(data):
                print(f"  {day_str}: no data returned (left any cached day untouched)")
                failed += 1
                continue
            store.put_day(day_str, data)
            pulled += 1
            print(f"  {day_str}: ok")

        print("Pulling recent activities...")
        try:
            activities = client.search_activities(start=0, limit=args.activities) or []
        except Exception as e:
            print(f"  activities failed: {type(e).__name__}: {e}")
            activities = []

        # VO2 max snapshots (Personal API exposes maxmet; race predictions it does not)
        try:
            vo2 = gp.fetch_vo2(client, (today - timedelta(days=90)).isoformat(),
                               today.isoformat())
            n = 0
            for entry in vo2 or []:
                cd = ((entry or {}).get("generic") or {}).get("calendarDate")
                if cd:
                    store.put_snapshot("max_metrics", cd, entry); n += 1
            print(f"  VO2 snapshots stored: {n}")
        except Exception as e:
            print(f"  VO2 fetch skipped: {type(e).__name__}: {e}")

    cutoff = day_list[-1] if day_list else today.isoformat()
    kept = 0
    for a in activities:
        start = (a.get("startTimeLocal") or "")
        a_day = start.split(" ")[0] if start else ""
        if a_day and a_day < cutoff:
            continue
        store.put_activity(a)
        kept += 1

    cov = store.coverage()
    print(f"\nDone. Pulled {pulled} day(s), skipped {skipped} cached, "
          f"{failed} empty/failed, {kept} activities.")
    print(f"Store now covers {cov['first_day']} -> {cov['last_day']} "
          f"({cov['day_count']} days, {cov['activity_count']} activities).")
    print("Rebuild the dashboard with your base env:  python3 run_daily.py --skip-sync")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        sys.exit(1)
