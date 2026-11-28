"""Write the API's OpenAPI schema to backend/openapi.json (or the path given).

    python3 scripts/export_openapi.py            # from backend/
    python3 scripts/export_openapi.py --check    # exit 1 if openapi.json is out of date

Importing the app opens no database connection, so no services need to be running.
"""

import argparse
import json
import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
DEFAULT_OUT = BACKEND / "openapi.json"


def render() -> str:
    sys.path.insert(0, str(BACKEND))
    os.environ.setdefault("PIVAULT_JWT_SECRET", "x" * 32)  # never used: no app startup here
    from app.main import app

    return json.dumps(app.openapi(), indent=2, ensure_ascii=False) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out", nargs="?", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--check", action="store_true", help="compare instead of writing")
    args = parser.parse_args()
    schema = render()
    if args.check:
        current = args.out.read_text(encoding="utf-8") if args.out.exists() else ""
        if current != schema:
            print(f"{args.out} is out of date: run scripts/export_openapi.py", file=sys.stderr)
            return 1
        print(f"{args.out} is up to date")
        return 0
    args.out.write_text(schema, encoding="utf-8")
    print(f"wrote {args.out} ({len(schema)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
