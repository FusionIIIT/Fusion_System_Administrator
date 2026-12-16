"""Shared synthetic log data for the logs dashboard tests."""
import json
from pathlib import Path

from django.conf import settings

FIXTURES = Path(__file__).parent / "fixtures" / "logs"


def journal(name):
    return [json.loads(line) for line in (FIXTURES / name).read_text().splitlines() if line.strip()]


def nginx_lines():
    return [line for line in (FIXTURES / "nginx.jsonl").read_text().splitlines() if line.strip()]


def unit_apps():
    return dict(settings.LOGS_JOURNAL_UNITS)


def json_entry(cursor, ts_us, unit="fusion-client-backend.service", **fields):
    """A journal entry whose MESSAGE is one of our JSON log lines."""
    line = {"ts": "2026-12-16T05:00:00.000Z", "level": "error", "logger": "django.request",
            "message": "boom", "app": "fusion"}
    line.update(fields)
    return {"__CURSOR": cursor, "__REALTIME_TIMESTAMP": str(ts_us), "_SYSTEMD_UNIT": unit,
            "PRIORITY": "6", "MESSAGE": json.dumps(line)}


def traceback_text(func="submit_grades", lineno=812, exc="KeyError: 'NS1001'",
                   path="/home/fusion/Fusion-client-backend/Fusion/FusionIIIT/applications/examination/api/views.py"):
    return ("Traceback (most recent call last):\n"
            '  File "/srv/venv/lib/python3.8/site-packages/django/core/handlers/exception.py", line 55, in inner\n'
            "    response = get_response(request)\n"
            f'  File "{path}", line {lineno}, in {func}\n'
            "    row = grades[key]\n"
            f"{exc}\n")
