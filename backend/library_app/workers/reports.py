"""Render due custom report schedules to files."""

import argparse
import json
import os
import re
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from ..database import connect_db
from ..routes.reports import report_bytes, report_query


def run_due_schedules(path=None, directory=None):
    output_dir = Path(directory or os.environ.get("LIBRARY_REPORT_DIRECTORY", "reports"))
    output_dir.mkdir(parents=True, exist_ok=True)
    generated = []
    with closing(connect_db(path)) as conn, conn:
        rows = conn.execute("SELECT * FROM report_schedules WHERE active = 1 ORDER BY schedule_id").fetchall()
        now = datetime.utcnow()
        for schedule in rows:
            try:
                due_at = datetime.strptime(schedule["next_run_at"], "%Y-%m-%d %H:%M:%S")
            except (TypeError, ValueError):
                continue
            if due_at > now:
                continue
            filters = json.loads(schedule["filters"])
            sql, params, columns = report_query(
                schedule["kind"], filters.get("start"), filters.get("end"),
                filters.get("class_name", ""), filters.get("department", ""), filters.get("branch_id"),
            )
            data, _ = report_bytes(schedule["format"], schedule["kind"], columns, conn.execute(sql, params))
            safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "-", schedule["name"]).strip("-.") or "report"
            timestamp = datetime.utcnow().strftime("%Y%m%d-%H%M%S")
            destination = output_dir / f"{safe_name}-{schedule['schedule_id']}-{timestamp}.{schedule['format']}"
            destination.write_bytes(data)
            now = datetime.utcnow()
            next_run = now + {"daily": timedelta(days=1), "weekly": timedelta(days=7), "monthly": timedelta(days=30)}[schedule["frequency"]]
            conn.execute(
                "UPDATE report_schedules SET last_run_at = ?, next_run_at = ? WHERE schedule_id = ?",
                (now.strftime("%Y-%m-%d %H:%M:%S"), next_run.strftime("%Y-%m-%d %H:%M:%S"), schedule["schedule_id"]),
            )
            generated.append(destination)
    return generated


def main():
    parser = argparse.ArgumentParser(description="Render due custom report schedules.")
    parser.add_argument("--directory", default=os.environ.get("LIBRARY_REPORT_DIRECTORY", "reports"))
    args = parser.parse_args()
    files = run_due_schedules(directory=args.directory)
    print(f"Generated {len(files)} scheduled report(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
