"""
Fetch layer for the official Garmin Connect Personal API.

Replaces the unofficial `garminconnect` library (broken by Garmin's Cloudflare
layer in 2026). Maps Personal API payloads into the EXACT per-day store shape
that signals.extract_day_metrics already expects, so signals.py / adapt.py /
coach.py / the dashboard are all untouched. The store is the contract.

The official client needs Python 3.12+, so it is imported lazily inside the
online functions -- the pure mapping functions below import and run under any
Python (including the base 3.10 env), which is what lets them be unit-tested
offline against saved sample payloads.

Usage:
  python  garmin_personal.py --test          # offline: map saved samples, no network
  python  garmin_personal.py --probe-day DATE # online (3.12 env): fetch+map one day, print
"""
import json
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent
SAMPLES = BASE / "garmin" / "personal_api_samples"


# ----------------------------------------------------------------------------
# pure mapping  (no network, no 3.12 dependency)
# ----------------------------------------------------------------------------

def _summary_for(day, daily_summaries):
    """Pull the one calendar day out of the get_daily_summaries range response."""
    for e in (daily_summaries or {}).get("data") or []:
        if e.get("calendarDate") == day:
            return e
    data = (daily_summaries or {}).get("data") or []
    return data[0] if len(data) == 1 else {}


def _row_for(day, rows):
    """A list-of-days response (steps, stress) -> the entry for `day`."""
    for e in rows or []:
        if isinstance(e, dict) and e.get("calendarDate") == day:
            return e
    return {}


def reconstruct_sleep_hr(heart_rate, sleep):
    """Rebuild sleep.sleepHeartRate ([{value}]) from the day HR series.

    The Personal API sleep payload drops the overnight HR series that
    overnight_hr()/nocturnal_drop depends on, so we rebuild it from the full-day
    heart-rate series (get_daily_heart_rate -> heartRateValues [[ts_ms, hr]])
    filtered to the sleep window. Same shape overnight_hr() reads.
    """
    hv = (heart_rate or {}).get("heartRateValues") or []
    start = (sleep or {}).get("sleepStartTimestampGMT")
    end = (sleep or {}).get("sleepEndTimestampGMT")
    if not (hv and start and end):
        return []
    out = []
    for row in hv:
        if isinstance(row, (list, tuple)) and len(row) >= 2 and row[1] is not None:
            ts = row[0]
            if start <= ts <= end:
                out.append({"value": row[1], "startGMT": ts})
    out.sort(key=lambda p: p["startGMT"])
    return out


def _bb_at_wake(body_battery, sleep):
    """Body-battery value nearest sleep-end, from the BB time series.

    The Personal API gives no 'at wake' field (the old stats.bodyBatteryAtWakeTime),
    so read it off the series at the wake timestamp. Falls back to None, and the
    caller then uses the day's max (battery peaks at wake after overnight charge).
    """
    end = (sleep or {}).get("sleepEndTimestampGMT")
    if not end or not body_battery:
        return None
    entry = body_battery[0] if isinstance(body_battery, list) and body_battery else {}
    descs = entry.get("bodyBatteryValueDescriptorDTOList") or []
    val_idx = 1
    for d in descs:
        if d.get("bodyBatteryValueDescriptorKey") not in (None, "timestamp"):
            val_idx = d.get("bodyBatteryValueDescriptorIndex", 1)
            break
    best, best_gap = None, None
    for row in entry.get("bodyBatteryValuesArray") or []:
        if not (isinstance(row, (list, tuple)) and len(row) > val_idx):
            continue
        ts, val = row[0], row[val_idx]
        if val is None:
            continue
        gap = abs(ts - end)
        if best_gap is None or gap < best_gap:
            best, best_gap = val, gap
    return best


def _map_hrv(hrv):
    """Normalize the HRV response into {hrvSummary:{lastNightAvg,status,weeklyAvg}}.

    HRV is null on nights the watch wasn't worn (handled). The populated shape
    hasn't been seen yet, so this reads lastNightAvg/status from either the top
    level or a nested hrvSummary -- verify against a worn-watch night.
    """
    if not isinstance(hrv, dict):
        return {}
    summ = hrv.get("hrvSummary") if isinstance(hrv.get("hrvSummary"), dict) else hrv
    out = {}
    for k in ("lastNightAvg", "status", "weeklyAvg"):
        if summ.get(k) is not None:
            out[k] = summ.get(k)
    return {"hrvSummary": out} if out else {}


def map_day(day, *, summary, sleep, hrv, stress, body_battery, heart_rate, steps):
    """Personal API payloads -> the internal per-day store dict."""
    s = _summary_for(day, summary) if isinstance(summary, dict) and "data" in summary else (summary or {})
    cal = s.get("calories") or {}
    hr = s.get("heartRate") or {}
    st = s.get("stress") or {}
    bb = s.get("bodyBattery") or {}
    resp = s.get("respiration") or {}
    mov = (s.get("movement") or {}).get("steps") or {}
    hrd = heart_rate or {}

    bb_wake = _bb_at_wake(body_battery, sleep)
    if bb_wake is None:
        bb_wake = bb.get("maxValue")

    steps_total = mov.get("value")
    if steps_total is None:
        steps_total = _row_for(day, steps).get("totalSteps")

    stats = {
        "calendarDate": day,
        "source": (s.get("source") or "garmin").upper(),
        "restingHeartRate": hrd.get("restingHeartRate") or hr.get("restingValue"),
        "lastSevenDaysAvgRestingHeartRate": hrd.get("lastSevenDaysAvgRestingHeartRate"),
        "minHeartRate": hr.get("minValue") or hrd.get("minHeartRate"),
        "maxHeartRate": hr.get("maxValue") or hrd.get("maxHeartRate"),
        "totalKilocalories": cal.get("burnedTotal"),
        "activeKilocalories": cal.get("burnedActive"),
        "bmrKilocalories": cal.get("burnedResting"),
        "wellnessKilocalories": cal.get("burnedTotal"),
        "totalSteps": steps_total,
        "averageStressLevel": st.get("avgLevel"),
        "maxStressLevel": st.get("maxLevel"),
        "avgWakingRespirationValue": resp.get("avgValue"),
        "highestRespirationValue": resp.get("maxValue"),
        "lowestRespirationValue": resp.get("minValue"),
        "bodyBatteryChargedValue": bb.get("chargedValue"),
        "bodyBatteryDrainedValue": bb.get("drainedValue"),
        "bodyBatteryHighestValue": bb.get("maxValue"),
        "bodyBatteryLowestValue": bb.get("minValue"),
        "bodyBatteryMostRecentValue": bb.get("latestValue"),
        "bodyBatteryAtWakeTime": bb_wake,
    }

    sleep_block = {}
    if sleep:
        keep = ("sleepTimeSeconds", "deepSleepSeconds", "lightSleepSeconds",
                "remSleepSeconds", "awakeSleepSeconds", "calendarDate",
                "sleepStartTimestampGMT", "sleepEndTimestampGMT",
                "averageRespirationValue", "lowestRespirationValue",
                "highestRespirationValue")
        sleep_block = {
            "dailySleepDTO": {k: sleep.get(k) for k in keep},
            "sleepHeartRate": reconstruct_sleep_hr(heart_rate, sleep),
        }

    return {
        "stats": stats,
        "sleep": sleep_block,
        "hrv": _map_hrv(hrv),
        "stress": {"avgStressLevel": st.get("avgLevel"), "maxStressLevel": st.get("maxLevel")},
        "steps": _row_for(day, steps) or {},
        "training_readiness": [],   # Personal API has no readiness; computed locally
        "_source": "personal_api",
    }


# ----------------------------------------------------------------------------
# online fetch  (needs the garmin_personal_api client, Python 3.12+)
# ----------------------------------------------------------------------------

def get_client(api_key):
    from garmin_personal_api import GarminPersonalApiClient, PersonalApiAuthenticator
    with PersonalApiAuthenticator() as auth:
        token = auth.obtain_token(api_key)
    return GarminPersonalApiClient(token.access_token)


def fetch_day(client, day):
    """Fetch one calendar day's wellness and map it to the store shape."""
    def safe(fn, default=None):
        try:
            return fn()
        except Exception:
            return default
    summary = safe(lambda: client.get_daily_summaries(day, day))
    sleep = safe(lambda: client.get_daily_sleep(day))
    hrv = safe(lambda: client.get_daily_hrv(day))
    stress = safe(lambda: client.get_daily_stress(day, day))
    body_battery = safe(lambda: client.get_daily_body_battery(day, day))
    heart_rate = safe(lambda: client.get_daily_heart_rate(day))
    steps = safe(lambda: client.get_daily_steps(day, day))
    return map_day(day, summary=summary, sleep=sleep, hrv=hrv, stress=stress,
                   body_battery=body_battery, heart_rate=heart_rate, steps=steps)


def _jsonable(o):
    if isinstance(o, dict):
        return {k: _jsonable(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_jsonable(x) for x in o]
    for attr in ("model_dump", "dict"):
        fn = getattr(o, attr, None)
        if callable(fn):
            try:
                return _jsonable(fn())
            except TypeError:
                pass
    return o


def fetch_vo2(client, start, end):
    """Daily VO2 max over a range. Same shape as the old get_max_metrics_range:
    a list of {generic:{calendarDate, vo2MaxPreciseValue, vo2MaxValue, sport}, cycling}."""
    path = f"/metrics-service/metrics/maxmet/daily/{start}/{end}"
    getter = getattr(client, "get", None) or getattr(client, "request", None)
    try:
        data = getter(path)
    except TypeError:
        data = getter("GET", path)
    return _jsonable(data) or []


# ----------------------------------------------------------------------------
# offline self-test  (maps saved samples; runs them through the real parser)
# ----------------------------------------------------------------------------

def _load(name):
    p = SAMPLES / f"{name}.json"
    return json.loads(p.read_text()) if p.exists() else None


def _test():
    import signals
    day = "2026-12-14"
    mapped = map_day(
        day,
        summary=_load("daily_summaries"), sleep=_load("sleep"), hrv=_load("hrv"),
        stress=_load("stress"), body_battery=_load("body_battery"),
        heart_rate=_load("heart_rate"), steps=_load("daily_steps"),
    )
    real = json.loads((BASE / "garmin" / "store" / "days" / f"{day}.json").read_text())

    m_new = signals.extract_day_metrics(day, mapped, {})
    m_old = signals.extract_day_metrics(day, real, {})

    fields = ["rhr", "rhr_7day_avg", "sleep_hours", "deep_seconds", "steps",
              "stress_avg", "bb_wake", "bb_high", "bb_low", "respiration_avg",
              "overnight_hr_min", "nocturnal_drop", "overnight_samples",
              "hrv_last_night"]
    print(f"{'field':20s} {'PERSONAL_API':>16s} {'OLD_LIBRARY':>16s}  match")
    ok = True
    for f in fields:
        a, b = m_new.get(f), m_old.get(f)
        same = (a == b) or (isinstance(a, float) and isinstance(b, float) and abs(a - b) < 0.1)
        ok = ok and same
        print(f"{f:20s} {str(a):>16s} {str(b):>16s}  {'OK' if same else 'DIFF'}")

    # nutrition inputs: the measured-TDEE calories the macro targets scale off
    print("\nmeasured-TDEE calories (nutrition):")
    print("  bmr+active  PERSONAL_API:", mapped['stats']['bmrKilocalories'], "+",
          mapped['stats']['activeKilocalories'],
          " | OLD:", real['stats']['bmrKilocalories'], "+", real['stats']['activeKilocalories'])
    print("\noverall:", "ALL KEY FIELDS MATCH" if ok else "differences above (review)")


def main():
    if "--test" in sys.argv:
        _test(); return
    if "--probe-day" in sys.argv:
        i = sys.argv.index("--probe-day"); day = sys.argv[i + 1]
        env = BASE / ".env"
        if env.exists():
            for line in env.read_text().splitlines():
                if line.strip() and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1); os.environ.setdefault(k.strip(), v.strip())
        cache = BASE / ".apicache"; (cache / ".config").mkdir(parents=True, exist_ok=True)
        os.environ["XDG_CONFIG_HOME"] = str(cache / ".config"); os.environ["HOME"] = str(cache)
        client = get_client(os.environ["GARMIN_PERSONAL_API_KEY"])
        with client:
            print(json.dumps(fetch_day(client, day), indent=2, default=str)[:3000])
        return
    if "--probe-vo2" in sys.argv:
        from datetime import date as _date, timedelta as _td
        env = BASE / ".env"
        if env.exists():
            for line in env.read_text().splitlines():
                if line.strip() and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1); os.environ.setdefault(k.strip(), v.strip())
        cache = BASE / ".apicache"; (cache / ".config").mkdir(parents=True, exist_ok=True)
        os.environ["XDG_CONFIG_HOME"] = str(cache / ".config"); os.environ["HOME"] = str(cache)
        end = _date.today().isoformat()
        start = (_date.today() - _td(days=90)).isoformat()
        client = get_client(os.environ["GARMIN_PERSONAL_API_KEY"])
        path = f"/metrics-service/metrics/maxmet/daily/{start}/{end}"
        out = SAMPLES / "vo2_maxmet.json"; SAMPLES.mkdir(parents=True, exist_ok=True)
        with client:
            getter = getattr(client, "get", None) or getattr(client, "request", None)
            try:
                data = getter(path)
            except TypeError:
                data = getter("GET", path)
        try:
            text = json.dumps(data, indent=2, default=lambda o: getattr(o, "model_dump", lambda: str(o))())
        except Exception:
            text = str(data)
        out.write_text(text)
        print("saved", out)
        print("first 800 chars:\n", text[:800])
        return

    print(__doc__)


if __name__ == "__main__":
    main()
