from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base, User
from manage import create_or_update_admin


def test_admin_bootstrap_is_explicit_and_idempotent():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    with Session() as db:
        create_or_update_admin(db, "Admin", "strong-password")
        create_or_update_admin(db, "admin", "new-strong-password")
        users = db.query(User).all()
        assert len(users) == 1
        assert users[0].username == "admin"
        assert users[0].is_admin is True
