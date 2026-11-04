import os
from sqlalchemy import (create_engine, Column, Integer, String, Float, Text,
                        DateTime, JSON, Boolean, Date, ForeignKey,
                        UniqueConstraint, text)
from sqlalchemy.orm import sessionmaker, declarative_base, relationship
from sqlalchemy.sql import func
from dotenv import load_dotenv
from datetime import datetime, timedelta

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://stocksense:stocksense@localhost:5432/stocksense")
Base = declarative_base()

class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(50), unique=True, index=True, nullable=False)
    password_hash = Column(String(256), nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    is_admin = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, server_default=func.now())

class QueryLog(Base):
    __tablename__ = "query_log"
    id = Column(Integer, primary_key=True, index=True)
    session_id = Column(String(64), index=True)
    username = Column(String(50), nullable=True, index=True)
    query = Column(Text, nullable=False)
    query_type = Column(String(20))
    answer = Column(Text)
    confidence_score = Column(Float)
    confidence_label = Column(String(10))
    latency_ms = Column(Integer)
    created_at = Column(DateTime, server_default=func.now())

class StockCache(Base):
    __tablename__ = "stock_cache"
    symbol = Column(String(20), primary_key=True)
    data = Column(JSON)
    fetched_at = Column(DateTime, server_default=func.now())
    expires_at = Column(DateTime)

class StockRanking(Base):
    __tablename__ = "stock_rankings"
    id = Column(Integer, primary_key=True, index=True)
    run_id = Column(String(36), ForeignKey("ranking_runs.run_id"), nullable=False, index=True)
    symbol = Column(String(20), index=True)
    rank = Column(Integer)
    combined_score = Column(Float)
    mag_norm = Column(Float)
    trend_norm = Column(Float)
    mag_score = Column(Float)
    mag_bias = Column(String(20))
    mag_p_abs2 = Column(Float)
    mag_p_abs3 = Column(Float)
    mag_mean_abs = Column(Float)
    trend_score = Column(Float)
    trend_direction = Column(String(10))
    avg_r2 = Column(Float)
    avg_ha_score = Column(Float)
    total_days = Column(Integer)
    up_days = Column(Integer)
    down_days = Column(Integer)
    ranked_at = Column(DateTime, server_default=func.now())
    run_date = Column(Date, index=True, nullable=False)
    run = relationship("RankingRun", back_populates="rankings")
    __table_args__ = (UniqueConstraint("run_id", "symbol", name="uq_ranking_run_symbol"),)


class RankingRun(Base):
    __tablename__ = "ranking_runs"
    run_id = Column(String(36), primary_key=True)
    run_date = Column(Date, nullable=False, index=True)
    as_of_date = Column(Date, nullable=True)
    status = Column(String(20), nullable=False, default="running", index=True)
    algorithm_version = Column(String(20), nullable=False)
    universe_size = Column(Integer, default=0)
    result_count = Column(Integer, default=0)
    failure_count = Column(Integer, default=0)
    started_at = Column(DateTime, server_default=func.now(), nullable=False)
    completed_at = Column(DateTime, nullable=True)
    rankings = relationship("StockRanking", back_populates="run", cascade="all, delete-orphan")

# Try to connect — graceful degradation if no DB available
try:
    engine = create_engine(DATABASE_URL, pool_size=10, max_overflow=20, pool_pre_ping=True)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    DB_AVAILABLE = True
except Exception as e:
    print(f"[db] Database unavailable: {e}")
    engine = None
    SessionLocal = None
    DB_AVAILABLE = False

def create_tables():
    if not DB_AVAILABLE:
        return
    Base.metadata.create_all(bind=engine)


_health = {"checked_at": None, "available": False}


def database_available(max_age_seconds: int = 5) -> bool:
    if not DB_AVAILABLE or engine is None:
        return False
    now = datetime.utcnow()
    checked = _health["checked_at"]
    if checked and now - checked < timedelta(seconds=max_age_seconds):
        return bool(_health["available"])
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        available = True
    except Exception:
        available = False
    _health.update(checked_at=now, available=available)
    return available

def get_db():
    if SessionLocal is None or not database_available():
        yield None
        return
    db = SessionLocal()
    try:
        yield db
    finally:
        try:
            db.close()
        except:
            pass
