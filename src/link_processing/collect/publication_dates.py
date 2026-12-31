"""Validate observed publication dates without inventing precision or timezones."""
from __future__ import annotations

from datetime import date, datetime, timezone
import re


def normalize_publication_date(value: object, language: str = "") -> str | None:
    if not isinstance(value, str) or len(value) > 256:
        return None
    value = re.sub(r'\s+', ' ', value.strip())
    value = re.sub(r'^(?:Originally published|First published|Date published|Publication date|Published|Posted)(?::| on)?\s+', '', value, flags=re.I)
    weekday = re.match(r'^(Sunday|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday),? ', value)
    if weekday:
        value = value[weekday.end():]
    clock = re.search(r' ([0-9]{1,2}):([0-9]{2})(?::([0-9]{2}))? (?:UTC|GMT)$', value)
    if clock:
        if int(clock[1]) > 23 or int(clock[2]) > 59 or int(clock[3] or 0) > 59:
            return None
        value = value[:clock.start()]
    # Explicit publication fields sometimes display a calendar date in words.
    # Parse a fixed English grammar without locale/dateutil guessing.
    months={name:index for index,names in enumerate([
        ('January','Jan'),('February','Feb'),('March','Mar'),('April','Apr'),('May',),('June','Jun'),
        ('July','Jul'),('August','Aug'),('September','Sep','Sept'),('October','Oct'),('November','Nov'),('December','Dec')],1) for name in names}
    month_first=re.fullmatch(r'([A-Za-z]+) ([0-9]{1,2}),? ([0-9]{4})',value)
    day_first=re.fullmatch(r'([0-9]{1,2}) ([A-Za-z]+) ([0-9]{4})',value)
    textual=month_first or day_first
    if textual:
        month_name=textual[1] if month_first else textual[2]
        day=textual[2] if month_first else textual[1]
        if month_name in months:
            try:value = date(int(textual[3]),months[month_name],int(day)).isoformat()
            except ValueError:return None
        else:return None
    numeric = re.fullmatch(r'([0-9]{1,2})([.\/-])([0-9]{1,2})\2([0-9]{4})', value)
    if numeric:
        parts = language.lower().split('-')
        order = ('mdy' if set(parts) & {'us','ph'} else 'dmy'
                 if set(parts) & {'gb','au','nz','ie','in','za'} or parts[0] in
                 {'da','de','fr','es','it','pt','nl','fi','no','nb','nn','pl','cs','sk','el','ro'} else
                 'dmy' if int(numeric[1]) > 12 else 'mdy' if int(numeric[3]) > 12 else None)
        if not order:
            return None
        day, month = (numeric[1], numeric[3]) if order == 'dmy' else (numeric[3], numeric[1])
        try:value = date(int(numeric[4]), int(month), int(day)).isoformat()
        except ValueError:return None
    if clock:
        value += f'T{int(clock[1]):02}:{clock[2]}:{clock[3] or "00"}Z'
    try:
        calendar = date.fromisoformat(value[:10])
        if weekday and ('Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday')[calendar.weekday()] != weekday[1]:
            return None
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            return date.fromisoformat(value).isoformat()
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?(?:Z|[+-][0-9]{2}:[0-9]{2})", value):
            return None
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    except ValueError:
        return None
