import os
from sqlalchemy import create_engine, Column, Integer, String, Float, Text, DateTime, JSON, Boolean
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker
from sqlalchemy.sql import func
from dotenv import load_dotenv

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://stocksense:stocksense@localhost:5432/stocksense")
Base = declarative_base()

class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(50), unique=True, index=True)
    password_hash = Column(String(256))
    is_active = Column(Boolean, default=True)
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

# Try to connect — graceful degradation if no DB available
try:
    engine = create_engine(DATABASE_URL, pool_size=10, max_overflow=20)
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

def get_db():
    if not DB_AVAILABLE or SessionLocal is None:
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