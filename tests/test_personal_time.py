from datetime import datetime,timezone
import pytest
from app.personal.time_rules import resolve,next_repeat,quiet,clock

UTC=timezone.utc
def test_relative_user_timezone_not_server_timezone():
    now=datetime(2026,12,26,21,tzinfo=UTC)
    assert resolve("tomorrow at 7 PM","Asia/Kolkata",now)==datetime(2026,12,28,13,30,tzinfo=UTC)
    assert resolve("in 10 minutes","Asia/Kolkata",now).minute==10
@pytest.mark.parametrize("value",["2027-03-14T02:30","2027-11-07T01:30","sometime tomorrow","yesterday","2026-01-01"])
def test_ambiguous_and_missing_inputs_rejected(value):
    with pytest.raises(ValueError):resolve(value,"America/New_York",datetime(2026,12,26,tzinfo=UTC))
def test_catchup_keeps_wall_time_across_dst():
    first=datetime(2027,3,7,14,tzinfo=UTC)
    nxt,skipped=next_repeat(first,"America/New_York","weekly",datetime(2027,3,21,15,tzinfo=UTC))
    assert nxt==datetime(2027,3,28,13,tzinfo=UTC) and skipped==2
def test_wraparound_quiet_hours():
    assert quiet(clock("00:30"),"22:00","07:00")
    assert not quiet(clock("07:00"),"22:00","07:00")
