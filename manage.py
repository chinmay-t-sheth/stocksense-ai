"""Explicit administrative maintenance commands."""

import argparse
import getpass

from auth import hash_password
from database import SessionLocal, User, database_available


def create_or_update_admin(db, username: str, password: str) -> User:
    username = username.strip().casefold()
    if len(username) < 3:
        raise ValueError("username must contain at least 3 characters")
    if len(password) < 12:
        raise ValueError("admin password must contain at least 12 characters")
    user = db.query(User).filter(User.username == username).first()
    if user is None:
        user = User(username=username, password_hash=hash_password(password))
        db.add(user)
    else:
        user.password_hash = hash_password(password)
    user.is_active = True
    user.is_admin = True
    db.commit()
    db.refresh(user)
    return user


def main() -> int:
    parser = argparse.ArgumentParser(description="StockSense administration")
    subparsers = parser.add_subparsers(dest="command", required=True)
    create_admin = subparsers.add_parser("create-admin")
    create_admin.add_argument("username")
    args = parser.parse_args()

    if not database_available(max_age_seconds=0):
        parser.error("database is unavailable")
    password = getpass.getpass("Admin password: ")
    confirmation = getpass.getpass("Confirm password: ")
    if password != confirmation:
        parser.error("passwords do not match")
    with SessionLocal() as db:
        user = create_or_update_admin(db, args.username, password)
    print(f"Administrator ready: {user.username}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
