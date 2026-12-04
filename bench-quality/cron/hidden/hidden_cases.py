from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from cronlib import next_run
NY, UTC = ZoneInfo("America/New_York"), ZoneInfo("UTC")
def at(text, tz=UTC, fold=0): return datetime.fromisoformat(text).replace(tzinfo=tz, fold=fold)
def same(expr, after, want):
    got = next_run(expr, after)
    if want is None:
        assert got is None, got
        return
    assert got is not None, "None"
    assert got.astimezone(timezone.utc) == want.astimezone(timezone.utc), (expr, str(got), str(want))
    assert got.tzinfo is after.tzinfo and got.second == 0 and got.microsecond == 0
def bad(*exprs):
    for e in exprs:
        try: next_run(e, at("2026-01-01"))
        except ValueError: continue
        raise AssertionError(f"accepted {e!r}")
def case_simple(): same("*/15 * * * *", at("2026-01-01 10:07:30"), at("2026-01-01 10:15"))
def case_strictly_after(): same("0 10 * * *", at("2026-01-01 10:00"), at("2026-01-02 10:00"))
def case_seconds_after_match(): same("0 10 * * *", at("2026-01-01 10:00:00.000001"), at("2026-01-02 10:00"))
def case_year_wrap(): same("0 0 1 jan *", at("2026-01-01 00:00"), at("2027-01-01"))
def case_start_step(): same("50/5 * * * *", at("2026-01-01 10:55"), at("2026-01-01 11:50"))
def case_names_range(): same("0 9 * * MON-fri", at("2026-01-02 10:00"), at("2026-01-05 09:00"))
def case_dow_seven(): same("0 0 * * 7", at("2026-01-01"), at("2026-01-04"))
def case_dow_range_to_seven(): same("0 0 * * 5-7", at("2026-01-03 01:00"), at("2026-01-04"))
def case_dow_start_step():
    same("0 0 * * 1/3", at("2026-01-01 01:00"), at("2026-01-05"))
def case_dom_or_dow(): same("0 0 13 * fri", at("2026-01-03"), at("2026-01-09"))
def case_star_step_is_and(): same("0 0 */10 * mon", at("2026-01-01"), at("2026-05-11"))
def case_last_day(): same("0 0 L 2 *", at("2028-01-01"), at("2028-02-29"))
def case_last_day_list(): same("0 0 15,L * *", at("2026-04-16"), at("2026-04-30"))
def case_leap_century(): same("0 0 29 2 *", at("2096-03-01"), at("2104-02-29"))
def case_leap_sunday(): same("0 0 29 2 */7", at("2033-01-01"), at("2060-02-29"))
def case_never(): same("0 0 30 2 *", at("2026-01-01"), None)
def case_gap_moves(): same("30 2 * * *", at("2026-03-08 01:00", NY), at("2026-03-08 03:00", NY))
def case_gap_once(): same("*/20 2 * * *", at("2026-03-08 03:00", NY), at("2026-03-09 02:00", NY))
def case_gap_does_not_skip_earlier(): same("30 1,2 * * *", at("2026-03-08 01:10", NY), at("2026-03-08 01:30", NY))
def case_gap_half_hour():
    lh = ZoneInfo("Australia/Lord_Howe"); same("15 2 * * *", at("2026-10-04 01:00", lh), at("2026-10-04 02:30", lh))
def case_gap_midnight():
    b = ZoneInfo("America/Havana"); same("30 0 * * *", at("2026-03-07 12:00", b), at("2026-03-08 01:00", b))
def case_gap_whole_day():
    a = ZoneInfo("Pacific/Apia"); same("0 12 30 12 *", at("2011-12-29 13:00", a), at("2011-12-31 00:00", a))
def case_fold_first_only(): same("30 1 * * *", at("2026-11-01 01:30", NY), at("2026-11-02 01:30", NY))
def case_fold_after_second(): same("45 1 * * *", at("2026-11-01 01:10", NY, 1), at("2026-11-02 01:45", NY))
def case_fold_then_next_hour(): same("0 * * * *", at("2026-11-01 01:00", NY), at("2026-11-01 02:00", NY))
def case_invalid_shape(): bad("", "* * * *", "* * * * * *", "a * * * *", "1,,2 * * * *", "1- * * * *", "*/ * * * *")
def case_invalid_range(): bad("60 * * * *", "* 24 * * *", "* * 0 * *", "* * 32 * *", "* * * 13 *", "* * * * 8", "5-1 * * * *")
def case_invalid_step(): bad("*/0 * * * *", "+5 * * * *", "-1 * * * *", "1/-2 * * * *")
def case_invalid_misplaced(): bad("jan * * * *", "* * * mon *", "L * * * *", "* * * * L")
def case_naive():
    try: next_run("* * * * *", datetime(2026, 1, 1))
    except ValueError: return
    raise AssertionError("naive accepted")
