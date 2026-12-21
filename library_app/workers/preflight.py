"""Run deployment checks without changing application state."""

import argparse
import json

from ..app import app
from ..services.preflight import run_preflight


def main():
    parser = argparse.ArgumentParser(description="Validate production configuration and database readiness.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Print machine-readable JSON.")
    args = parser.parse_args()
    result = run_preflight(app.config)
    if args.as_json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(f"Preflight: {result['status']} ({result['environment']})")
        for item in result["checks"]:
            print(f"{'PASS' if item['ok'] else 'FAIL'} {item['name']}: {item['message']}")
    return 0 if result["status"] == "ready" else 1


if __name__ == "__main__":
    raise SystemExit(main())
