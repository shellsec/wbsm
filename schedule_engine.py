"""Local wall-clock schedules. Preview and dispatcher share exact slot arithmetic."""
from calendar import monthrange
from datetime import datetime, date, timedelta, time
from functools import lru_cache
import re
import json

UNITS = dict(seconds=1, minutes=60, hours=3600, days=86400, weeks=604800, months=None)
TYPES = ("interval", "cron", "daily", "weekly", "monthly", "once", "hourly",
         "weekday", "weekend", "quarterly", "yearly", "halfyearly", "minutely", "every_hours")
SECOND = timedelta(seconds=1)


def enhanced(item):
    return item.get("schedule_type") in ("interval", "cron") or bool(item.get("schedule_options"))


def number(n, low, high, field):
    if isinstance(n, bool) or not str(n).isascii() or not str(n).isdigit() or not low <= int(n) <= high:
        raise ValueError(f"{field} ({low}–{high})")
    return int(n)


@lru_cache(maxsize=128)
def cron(expr):
    if not isinstance(expr, str):
        raise ValueError("Cron must be text")
    parts = expr.split()
    if len(parts) != 5 or len(expr) > 256:
        raise ValueError("Cron 需要五项 / Expected 5 fields: 0 9 * * 1-5")
    sets = []
    for token, (lo, hi) in zip(parts, [(0, 59), (0, 23), (1, 31), (1, 12), (0, 7)]):
        values = set()
        for entry in token.split(","):
            base, sep, step = entry.partition("/")
            stride = number(step, 1, hi+1, "Cron step") if sep else 1
            if base == "*":
                a, b = lo, hi
            else:
                start, dash, end = base.partition("-")
                a = number(start, lo, hi, "Cron")
                b = number(end, a, hi, "Cron") if dash else (hi if sep else a)
            values.update(range(a, b+1, stride))
        sets.append(sorted(values))
    minutes, hours, days, months, weekdays = sets
    either = not (parts[2].startswith("*") or parts[4].startswith("*"))
    return ([time(h, m) for h in hours for m in minutes], days, months,
            {x % 7 for x in weekdays}, either)


def local_datetime(s):
    if not isinstance(s, str) or not re.fullmatch(r"\d{4}-\d\d-\d\d[ T]\d\d:\d\d(:\d\d)?", s):
        raise ValueError("首次执行 / Anchor YYYY-MM-DD HH:MM:SS")
    return datetime.fromisoformat(s)


class Plan:
    def __init__(self, item, now):
        self.kind = k = item.get("schedule_type", "daily")
        opts = item.get("schedule_options", {})
        if k not in TYPES or not isinstance(opts, dict) or set(opts) - {
            "unit", "anchor", "cron", "catch_up", "skip_running", "retries", "retry_delay"
        }:
            raise ValueError("Invalid schedule type/options")
        if ("cron" in opts and k != "cron") or ("unit" in opts and k != "interval") or (
                "anchor" in opts and k not in ("interval", "every_hours")):
            raise ValueError("定时类型与参数不匹配 / Options do not match schedule type")
        self.catch = opts.get("catch_up", False)
        self.skip = opts.get("skip_running", True)
        if type(self.catch) != bool or type(self.skip) != bool:
            raise ValueError("catch_up / skip_running must be boolean")
        self.retries = number(opts.get("retries", 0), 0, 100, "retries")
        self.delay = number(opts.get("retry_delay", 60), 1, 86400, "retry_delay (s)")
        self.start = datetime.fromisoformat(item.get("schedule_valid_from") or "0001-01-01")
        self.end = datetime.combine(date.fromisoformat(item.get("schedule_valid_until") or "9999-12-31"), time.max)
        if self.start > self.end:
            raise ValueError("有效期顺序错误 / Invalid date range")
        self.limit = number(item.get("schedule_max_runs", 0), 0, 2147483647, "schedule_max_runs")
        self.once = None
        self.period = None
        if k in ("interval", "minutely", "every_hours"):
            n = number(item.get("schedule_interval", 5), 1, 99999999, "schedule_interval")
            if k != "minutely":
                unit = opts.get("unit", "days") if k == "interval" else "hours"
                if not isinstance(unit, str) or unit not in UNITS:
                    raise ValueError("Invalid interval unit")
                self.anchor = local_datetime(opts["anchor"]) if "anchor" in opts else None
                if self.anchor is None:
                    if k == "interval":
                        raise ValueError("首次执行 / Missing anchor")
                    self.anchor = now.replace(microsecond=0) + timedelta(hours=n)
                self.period = n * UNITS[unit] if UNITS[unit] else 0
                if not self.period and n > 119987 or self.period > 315537897599:
                    raise ValueError("Interval too large")
                self.months = n
                self.start = max(self.start, self.anchor)
                if item.get("script_type") in ("restart_wbsm", "disk_cleanup", "system_shutdown", "system_reboot") and 0 < self.period < 60:
                    raise ValueError("内置任务最短间隔 60 秒 / Minimum 60s for built-ins")
                return
        if k == "cron":
            self.times, self.days, self.months, self.weekdays, self.either = cron(opts.get("cron", ""))
            if not self.either and not any(monthrange(2000, m)[1] >= min(self.days) for m in self.months):
                raise ValueError("Cron 日期不存在 / Impossible date")
            return
        self.weekday = number(item.get("schedule_weekday", 0), 0, 6, "schedule_weekday")
        self.day = number(item.get("schedule_day", 1), 1, 31, "schedule_day")
        self.month = number(item.get("schedule_month", 1), 1, 12, "schedule_month")
        if k == "quarterly":
            self.month = {"q1":1, "q2":4, "q3":7, "q4":10}[item.get("schedule_quarter", "q1")]
        if k == "once":
            self.once = date.fromisoformat(item.get("schedule_once_date") or now.date().isoformat())
        if k in ("hourly", "minutely"):
            self.times = [time(i//60, i%60) for i in range(0, 1440, 60 if k == "hourly" else n)]
        else:
            self.times = sorted({datetime.strptime(t.strip(), "%H:%M").time()
                                 for t in item.get("schedule_time", "09:00").split(",") if t.strip()})
            if not self.times:
                raise ValueError("时间 / Time HH:MM")

    def matches(self, d):
        k = self.kind
        if k == "cron":
            wd, dom = (d.weekday()+1)%7 in self.weekdays, d.day in self.days
            return d.month in self.months and ((wd or dom) if self.either else (wd and dom))
        if k in ("monthly", "quarterly", "yearly", "halfyearly"):
            if k != "monthly" and d.month != self.month and not (k == "halfyearly" and abs(d.month-self.month) == 6):
                return False
            return d.day == (monthrange(d.year, d.month)[1] if self.day == 31 else self.day)
        if k == "weekly":
            return d.weekday() == self.weekday
        if k == "weekend":
            return d.weekday() >= 5
        if k == "weekday":
            return d.weekday() < 5
        return True

    def month_slot(self, i):
        a = self.anchor
        y, m = divmod(a.year*12+a.month-1+i*self.months, 12)
        return a.replace(year=y, month=m+1, day=min(a.day, monthrange(y, m+1)[1]))

    def slot(self, at, direction=1):
        """Nearest occurrence at or beyond at in the given direction (inclusive)."""
        t = max(at, self.start) if direction == 1 else min(at, self.end)
        if not self.start <= t <= self.end:
            return None
        try:
            if self.period is not None:
                a = self.anchor
                if self.period:
                    slot = a + ((t-a)//timedelta(seconds=self.period))*timedelta(seconds=self.period)
                    if slot < t and direction == 1:
                        slot += timedelta(seconds=self.period)
                else:
                    i = ((t.year-a.year)*12+t.month-a.month)//self.months
                    slot = self.month_slot(i)
                    if (direction == 1 and slot < t) or (direction == -1 and slot > t):
                        slot = self.month_slot(i+direction)
                return slot if self.start <= slot <= self.end else None
            d = self.once or t.date()
            for _ in range(366*9):  # covers the gap around a non-leap century
                if self.matches(d):
                    for clock in self.times if direction == 1 else reversed(self.times):
                        slot = datetime.combine(d, clock)
                        if (slot >= t if direction == 1 else slot <= t):
                            return slot if self.start <= slot <= self.end else None
                if self.once:
                    break
                d += timedelta(days=direction)
        except (OverflowError, ValueError):
            return None

    def preview(self, now):
        times = []
        for _ in range(min(5, self.limit or 5)):
            nxt = self.slot(now.replace(microsecond=0)+SECOND)
            if not nxt:
                break
            times.append(nxt.isoformat(" "))
            if self.once:
                break
            now = nxt
        return times


def update_options(item, args, previous):
    try:
        if args.schedule_options is not None:
            options = json.loads(args.schedule_options)
            if not isinstance(options, dict):
                raise ValueError("schedule_options must be a JSON object")
            if options:
                item["schedule_options"] = options
            else:
                item.pop("schedule_options", None)
        elif args.schedule_type and previous.get("schedule_type") != args.schedule_type:
            item.pop("schedule_options", None)
        if item.get("script_type") in ("disk_cleanup", "restart_wbsm") and item.get("schedule_action", "start") not in ("start", "启动"):
            raise ValueError("Built-in schedules require start")
        if enhanced(item) and item.get("schedule_type") == "once" and not item.get("schedule_once_date"):
            item["schedule_once_date"] = date.today().isoformat()
        if enhanced(item) or args.reschedule_approved:
            Plan(item, datetime.now())
    except (AttributeError, KeyError, TypeError, OverflowError) as exc:
        raise ValueError("Invalid schedule options") from exc
