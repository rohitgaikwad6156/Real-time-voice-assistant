"""Conservative, deterministic scheduling. Reject ambiguous wall clocks instead of guessing."""
from datetime import date, datetime, time, timedelta, timezone
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

UTC = timezone.utc
WEEKDAYS = ("monday","tuesday","wednesday","thursday","friday","saturday","sunday")

def zone(name):
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        raise ValueError("Use an IANA timezone, e.g. Asia/Kolkata.") from None

def utc(stamp):
    return stamp.replace(tzinfo=UTC) if stamp.tzinfo is None else stamp.astimezone(UTC)

def wall(day, clock, tz, *, reject_ambiguous=True):
    naive = datetime.combine(day, clock.replace(tzinfo=None))
    candidates = set()
    for fold in (0,1):
        attached = naive.replace(tzinfo=tz, fold=fold)
        candidate = attached.astimezone(UTC)
        if candidate.astimezone(tz).replace(tzinfo=None) == naive:
            candidates.add(candidate)
    if not candidates or (reject_ambiguous and len(candidates)>1):
        raise ValueError("This local time is missing or ambiguous at a clock change. Use ISO date/time with an offset.")
    return min(candidates)

def clock(text):
    m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", text.strip().lower())
    if not m:
        raise ValueError("Use HH:MM (24 hour), or e.g. 7:30 PM.")
    h, minute, meridiem = int(m[1]), int(m[2] or 0), m[3]
    if meridiem:
        if not 1<=h<=12: raise ValueError("Use an hour from 1 to 12 with AM/PM.")
        h = h % 12 + (12 if meridiem=="pm" else 0)
    return time(h,minute)

def resolve(raw, tzname, now):
    tz = zone(tzname)
    now = utc(now)
    local = now.astimezone(tz)
    txt = raw.strip().lower()
    m = re.fullmatch(r"in\s+(\d{1,5})\s+(minute|hour|day)s?",txt)
    if m:
        result = now + timedelta(**{m[2]+"s":int(m[1])})
    else:
        m = re.fullmatch(r"(today|tomorrow|"+"|".join(WEEKDAYS)+r")\s+(?:at\s+)?(.+)",txt)
        if m:
            d = 0 if m[1]=="today" else 1 if m[1]=="tomorrow" else (WEEKDAYS.index(m[1])-local.weekday())%7
            result = wall(local.date()+timedelta(days=d),clock(m[2]),tz)
            if m[1] in WEEKDAYS and result<=now: result=wall(local.date()+timedelta(days=d+7),clock(m[2]),tz)
        else:
            if not re.search(r"\d[Tt ]\d",raw):
                raise ValueError("Specify a concrete date and time or e.g. tomorrow at 7 PM.")
            try: dt=datetime.fromisoformat(raw.strip().replace("Z","+00:00"))
            except ValueError: raise ValueError("Use an ISO date/time or e.g. tomorrow at 7 PM.") from None
            result=utc(dt) if dt.tzinfo else wall(dt.date(),dt.time(),tz)
    if not now<result<=now+timedelta(days=3653):
        raise ValueError("Choose a future time within ten years.")
    return result

def next_repeat(anchor, tzname, recurrence, after):
    """Advance local wall time, never drift by a DST offset; skip nonexistent times."""
    if recurrence=="none": return None,0
    if recurrence not in ("daily","weekly"): raise ValueError("Choose none, daily or weekly.")
    tz=zone(tzname); base=utc(anchor).astimezone(tz); end=utc(after)
    step=1 if recurrence=="daily" else 7
    n=max(1, (end.astimezone(tz).date()-base.date()).days//step)
    for _ in range(5):
        try: cand=wall(base.date()+timedelta(days=n*step),base.time(),tz,reject_ambiguous=False)
        except ValueError: cand=None
        if cand and cand>end: return cand,n-1
        n+=1
    raise ValueError("Could not resolve next local occurrence.")

def quiet(local_clock,start,end):
    a,b=clock(start),clock(end); value=local_clock.replace(tzinfo=None)
    return (a<=value<b if a<=b else value>=a or value<b)
