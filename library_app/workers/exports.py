"""Process queued report export jobs outside the web request."""

import argparse
import json
import os
import re
from contextlib import closing
from datetime import datetime
from pathlib import Path

from ..database import connect_db
from ..routes.reports import report_bytes, report_query


def run_export_jobs(path=None, directory=None, limit=20):
    """Claim and complete up to ``limit`` queued exports."""
    output_dir = Path(directory or os.environ.get("LIBRARY_EXPORT_DIRECTORY", "exports"))
    output_dir.mkdir(parents=True, exist_ok=True)
    generated = []
    with closing(connect_db(path)) as conn:
        for _ in range(limit):
            with conn:
                job = conn.execute(
                    "SELECT * FROM export_jobs WHERE status = 'queued' ORDER BY job_id LIMIT 1"
                ).fetchone()
                if not job:
                    break
                claimed = conn.execute(
                    "UPDATE export_jobs SET status = 'running', started_at = CURRENT_TIMESTAMP "
                    "WHERE job_id = ? AND status = 'queued'",
                    (job["job_id"],),
                )
            if not claimed.rowcount:
                continue
            try:
                filters = json.loads(job["filters"])
                sql, params, columns = report_query(
                    job["kind"], filters.get("start"), filters.get("end"),
                    filters.get("class_name", ""), filters.get("department", ""),
                    filters.get("branch_id"),
                )
                data, _ = report_bytes(job["format"], job["kind"], columns, conn.execute(sql, params))
                timestamp = datetime.utcnow().strftime("%Y%m%d-%H%M%S")
                name = re.sub(r"[^A-Za-z0-9_.-]+", "-", job["kind"]).strip("-.") or "report"
                destination = output_dir / f"{name}-{job['job_id']}-{timestamp}.{job['format']}"
                destination.write_bytes(data)
                with conn:
                    conn.execute(
                        "UPDATE export_jobs SET status = 'completed', file_path = ?, "
                        "completed_at = CURRENT_TIMESTAMP WHERE job_id = ?",
                        (str(destination.resolve()), job["job_id"]),
                    )
                generated.append(destination)
            except Exception as exc:
                with conn:
                    conn.execute(
                        "UPDATE export_jobs SET status = 'failed', error = ?, "
                        "completed_at = CURRENT_TIMESTAMP WHERE job_id = ?",
                        (str(exc)[:1000], job["job_id"]),
                    )
    return generated


def main():
    parser = argparse.ArgumentParser(description="Process queued library report exports.")
    parser.add_argument("--directory", default=os.environ.get("LIBRARY_EXPORT_DIRECTORY", "exports"))
    parser.add_argument("--limit", type=int, default=20)
    args = parser.parse_args()
    files = run_export_jobs(directory=args.directory, limit=args.limit)
    print(f"Completed {len(files)} export job(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
