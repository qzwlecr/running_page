"""Remove cached activities absent from a complete, unfiltered Garmin history."""

import asyncio
import datetime as dt
import json
import os
from pathlib import Path
import shutil
import sqlite3

from config import FOLDER_DICT, JSON_FILE, SQL_FILE, SYNCED_FILE
from garmin_sync import Garmin


async def history(client):
    activities = []
    seen = set()
    while True:
        page = await client.get_activities(len(activities), 100)
        if not isinstance(page, list):
            raise ValueError("Garmin history request failed; nothing will be deleted")
        if not page:
            break
        for activity in page:
            activity_id = str(activity["activityId"])
            if not activity_id.isdigit() or activity_id in seen:
                raise ValueError("Invalid or repeated history page; aborting")
            seen.add(activity_id)
            activities.append(activity)
    if not activities:
        raise ValueError("Empty Garmin history; refusing to prune")
    return activities


def prune(activities, backup):
    ids = {str(a["activityId"]) for a in activities}
    run_ids = set()
    for activity in activities:
        start = dt.datetime.fromisoformat(
            activity["startTimeGMT"].replace("Z", "+00:00")
        )
        if start.tzinfo is None:
            start = start.replace(tzinfo=dt.timezone.utc)
        run_ids.add(int(start.timestamp() * 1000))
    removed_files = [
        p
        for folder in FOLDER_DICT.values()
        for p in Path(folder).iterdir()
        if p.is_file()
        and p.suffix.lower() in {".fit", ".gpx", ".tcx", ".zip"}
        and p.stem.isdigit()
        and p.stem not in ids
    ]
    with sqlite3.connect(SQL_FILE) as db:
        rows = db.execute("SELECT run_id, name FROM activities").fetchall()
    removed_rows = [(rid, name) for rid, name in rows if rid not in run_ids]
    report = {
        "history_count": len(ids),
        "removed_files": [str(p) for p in removed_files],
        "removed_rows": removed_rows,
        "retained_rows": len(rows) - len(removed_rows),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    backup.mkdir(parents=True, exist_ok=False)
    # Preserve affected data before any mutation, including all derived records.
    for p in [Path(SQL_FILE), Path(JSON_FILE), Path(SYNCED_FILE), *removed_files]:
        if p.exists():
            dest = backup / p.parent.name / p.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dest)
    (backup / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2)
    )
    with sqlite3.connect(SQL_FILE) as db:
        db.executemany(
            "DELETE FROM activities WHERE run_id = ?", [(r[0],) for r in removed_rows]
        )
    for p in removed_files:
        p.unlink()
    synced = Path(SYNCED_FILE)
    if synced.exists():
        entries = json.loads(synced.read_text())
        synced.write_text(
            json.dumps([entry for entry in entries if Path(entry).stem in ids])
        )
    target = Path(JSON_FILE)
    if target.exists():
        entries = json.loads(target.read_text())
        target.write_text(
            json.dumps([a for a in entries if int(a["run_id"]) in run_ids])
        )
    return report


async def main():
    client = Garmin(os.environ["GARMIN_SECRET_STRING"], "COM", False)
    try:
        activities = await history(client)
    finally:
        await client.req.aclose()
    prune(activities, Path(os.environ["RUNNER_TEMP"]) / "garmin-prune-backup")


if __name__ == "__main__":
    asyncio.run(main())
