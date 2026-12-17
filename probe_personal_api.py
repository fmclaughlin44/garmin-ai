#!/usr/bin/env python3
"""
One-time probe for the migration. Pulls a few days of YOUR Garmin data through
the official Personal API and saves the RAW JSON responses to
garmin/personal_api_samples/ so the new fetch layer can be mapped against the
real payload shapes.

Run on your Mac (the Personal API host isn't reachable from the Cowork VM):

    python -m pip install garmin-connect-personal-api-python   # Python 3.12+
    python3 probe_personal_api.py

Reads GARMIN_PERSONAL_API_KEY from .env. Strictly read-only.
"""
import json, os, sys, traceback
from datetime import date, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent
OUT = BASE / "garmin" / "personal_api_samples"


def load_env():
    f = BASE / ".env"
    if f.exists():
        for line in f.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


def _default(o):
    for attr in ("model_dump", "dict", "_asdict"):
        fn = getattr(o, attr, None)
        if callable(fn):
            try:
                return fn()
            except TypeError:
                pass
    if hasattr(o, "__dict__"):
        return o.__dict__
    return str(o)


def main():
    if sys.version_info < (3, 12):
        print(f"! The official client needs Python 3.12+. You're on {sys.version.split()[0]}.")
        print("  Try:  conda create -n garmin312 python=3.12 -y && conda activate garmin312")
        print("        python -m pip install garmin-connect-personal-api-python")
        print("  Then re-run this script. (Continuing in case your env already qualifies.)\n")

    load_env()
    # The client caches its bearer token under ~/.config/garmin, which isn't
    # writable on this machine. Redirect it into a project-local dir we own.
    # Setting both XDG_CONFIG_HOME and HOME covers either path-resolution style.
    cache_home = BASE / ".apicache"
    (cache_home / ".config").mkdir(parents=True, exist_ok=True)
    os.environ["XDG_CONFIG_HOME"] = str(cache_home / ".config")
    os.environ["HOME"] = str(cache_home)
    key = os.environ.get("GARMIN_PERSONAL_API_KEY")
    if not key:
        print("! GARMIN_PERSONAL_API_KEY not found in .env"); sys.exit(1)

    try:
        from garmin_personal_api import GarminPersonalApiClient, PersonalApiAuthenticator
    except ImportError:
        print("! Package not installed. Run:")
        print("    python -m pip install garmin-connect-personal-api-python")
        sys.exit(1)

    OUT.mkdir(parents=True, exist_ok=True)
    d_from = (date.today() - timedelta(days=3)).isoformat()   # settled range start
    d_to = (date.today() - timedelta(days=1)).isoformat()     # yesterday
    day = d_from                                              # single-day endpoints

    print(f"Range {d_from} -> {d_to} (single-day calls use {day})")
    with PersonalApiAuthenticator() as auth:
        token = auth.obtain_token(key)
    print(f"Token OK (expires_at={getattr(token, 'expires_at', '?')})\n")

    with GarminPersonalApiClient(token.access_token) as client:
        calls = {
            "daily_summaries": lambda: client.get_daily_summaries(d_from, d_to),
            "daily_steps":     lambda: client.get_daily_steps(d_from, d_to),
            "sleep":           lambda: client.get_daily_sleep(day),
            "sleep_summaries": lambda: client.get_daily_sleep_summaries(d_from, d_to),
            "hrv":             lambda: client.get_daily_hrv(day),
            "stress":          lambda: client.get_daily_stress(d_from, d_to),
            "body_battery":    lambda: client.get_daily_body_battery(d_from, d_to),
            "heart_rate":      lambda: client.get_daily_heart_rate(day),
            "weight":          lambda: client.get_weight_measurements(d_from, d_to),
            "activities":      lambda: client.search_activities(start=0, limit=5),
        }
        for name, fn in calls.items():
            try:
                val = fn()
                (OUT / f"{name}.json").write_text(json.dumps(val, indent=2, default=_default))
                if isinstance(val, dict):
                    shape = "dict keys: " + ", ".join(list(val.keys())[:12])
                elif isinstance(val, list):
                    shape = f"list[{len(val)}]"
                else:
                    shape = type(val).__name__
                print(f"  [ok]  {name:16s} {shape}")
            except Exception as e:
                (OUT / f"{name}.ERROR.txt").write_text(f"{type(e).__name__}: {e}\n\n{traceback.format_exc()}")
                print(f"  [err] {name:16s} {type(e).__name__}: {e}")

    print(f"\nSaved to {OUT}")
    print("Tell Claude it's done — it'll read these shapes and write the real fetch layer.")


if __name__ == "__main__":
    main()
