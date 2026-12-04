# next_run(expr, after)

`after` is a timezone-aware datetime whose tzinfo is a `zoneinfo.ZoneInfo`. Return the first
run strictly later than `after` as an instant, in the same tzinfo, with zero seconds and
microseconds. Return None when there is no run in the next 40 years. Every call finishes within
2 seconds. A naive `after` raises ValueError.

## Fields
Five whitespace-separated fields: minute (0-59), hour (0-23), day of month (1-31), month (1-12),
day of week (0-7, where 0 and 7 are both Sunday).
- A field is a comma list of items: `*`, `a`, `a-b`, `*/n`, `a-b/n`, or `a/n` (from a to the field's
  maximum, every n). For day of week that maximum is 6.
- Months accept jan-dec and days of week accept sun-sat, in any case, anywhere a number is allowed.
- Day-of-week ranges may end in 7: `5-7` is Friday, Saturday, Sunday.
- Day of month also accepts the item `L`, the last day of the month.
- Anything else raises ValueError: wrong field count, out-of-range values, a reversed range, a zero
  step, empty items, signs or unknown names. Invalid input is always rejected, whatever `after` is.

## Days
If neither the day-of-month nor the day-of-week field starts with `*`, a day matches when either
field matches. Otherwise both must match.

## Daylight saving time
- A run whose local time is skipped by a clock change happens at the first instant after the gap.
  Several runs that land on the same instant are one run.
- A run whose local time happens twice runs only the first time.
