from datetime import date, timedelta

ONE_DAY = timedelta(days=1)

# Федеральный производственный календарь для пятидневной рабочей недели.
# https://www.cbr.ru/other/holidays/
# https://mintrans.gov.ru/press-center/branch-news/9491
HOLIDAYS = {(1, day) for day in range(1, 9)} | {
    (2, 23), (3, 8), (5, 1), (5, 9), (6, 12), (11, 4),
}
EXTRA_DAYS_OFF = {
    2024: {(4, 29), (4, 30), (5, 10), (12, 30), (12, 31)},
    2025: {(5, 2), (5, 8), (6, 13), (11, 3), (12, 31)},
    2026: {(1, 9), (3, 9), (5, 11), (12, 31)},
    2027: {(2, 22), (5, 3), (5, 10), (6, 14), (11, 5), (12, 31)},
}
WORKING_WEEKENDS = {
    2024: {(4, 27), (11, 2), (12, 28)},
    2025: {(11, 1)},
    2027: {(2, 20)},
}


def is_workday(day):
    month_day = (day.month, day.day)
    if month_day in WORKING_WEEKENDS.get(day.year, ()):
        return True
    return (
        day.weekday() < 5
        and month_day not in HOLIDAYS
        and month_day not in EXTRA_DAYS_OFF.get(day.year, ())
    )


def _nearest_workday(day, step, boundary):
    verified = day.year in EXTRA_DAYS_OFF
    while not is_workday(day):
        if day == boundary:
            return day, False
        day += step
        verified = verified and day.year in EXTRA_DAYS_OFF
    return day, verified


def previous_workday(day):
    return _nearest_workday(day, -ONE_DAY, date.min)


def next_workday(day):
    return _nearest_workday(day, ONE_DAY, date.max)
