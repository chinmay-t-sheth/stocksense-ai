"""Maintenance commands: migrate the database, or run a background job now."""

import argparse
import logging

from database import SessionLocal, run_migrations
from jobs import JOBS, run_job
from store import seed_from_snapshot


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="StockSense maintenance")
    parser.add_argument("command", choices=["migrate", *JOBS],
                        help="migrate: update the schema; refresh: fetch company data; "
                             "rank: publish the intraday ranking")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    run_migrations()
    with SessionLocal() as db:
        seed_from_snapshot(db)
    if args.command == "migrate":
        print("Database is up to date.")
        return 0
    outcome = run_job(args.command)
    print(f"{args.command}: {outcome}")
    return 0 if outcome == "success" else 1


if __name__ == "__main__":
    raise SystemExit(main())
