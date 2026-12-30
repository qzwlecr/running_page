"""Build the chart database from a Pi export, without any Garmin credentials."""

import json
import re
from datetime import timedelta
from pathlib import Path

from generator.db import ACTIVITY_KEYS, Activity, init_db


def duration(value):
    match = re.fullmatch(r"(?:(\d+) days?, )?(\d+):(\d+):(\d+(?:\.\d+)?)", value)
    if not match:
        raise ValueError("Invalid duration")
    days, hours, minutes, seconds = match.groups()
    return timedelta(
        days=int(days or 0),
        hours=int(hours),
        minutes=int(minutes),
        seconds=float(seconds),
    )


def restore():
    path = Path("src/static/activities.json")
    rows = json.loads(path.read_bytes())
    if not rows or len({r["run_id"] for r in rows}) != len(rows):
        raise ValueError("Incomplete or duplicate activities")
    db = Path("run_page/data.db")
    temp = db.with_name("snapshot.tmp")
    temp.unlink(missing_ok=True)
    with init_db(str(temp)) as session:
        for row in rows:
            if set(row) != {*ACTIVITY_KEYS, "streak"}:
                raise ValueError("Unexpected site data fields")
            fields = {key: row[key] for key in ACTIVITY_KEYS}
            fields["moving_time"] = duration(fields["moving_time"])
            # The SVG renderer needs a duration to derive a local end time.
            fields["elapsed_time"] = fields["moving_time"]
            session.add(Activity(**fields))
        session.commit()
    temp.replace(db)
    print(f"Prepared {len(rows)} activities for charts")


if __name__ == "__main__":
    restore()
