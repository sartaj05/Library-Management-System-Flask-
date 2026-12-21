"""Scheduled privacy retention worker."""

import argparse
import os

from ..services.privacy import anonymize_inactive_members


def main():
    parser = argparse.ArgumentParser(description="Apply member privacy retention rules.")
    parser.add_argument("--retention-days", type=int, default=int(os.environ.get("LIBRARY_MEMBER_RETENTION_DAYS", "1095")))
    args = parser.parse_args()
    count = anonymize_inactive_members(retention_days=args.retention_days)
    print(f"Anonymized {count} member record(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

