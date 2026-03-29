import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    Column,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
    Text,
    create_engine,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Session, relationship, sessionmaker

from backend.config import settings

engine = create_engine(
    settings.DATABASE_URL,
    connect_args={"check_same_thread": False},
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


class Base(DeclarativeBase):
    pass


def _uuid() -> str:
    return str(uuid.uuid4())


def normalize_run_status(status: str) -> str:
    aliases = {
        "checking": "compliance",
        "fixing": "compliance",
        "done": "completed",
    }
    return aliases.get(status, status)


def normalize_legacy_run_statuses() -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                UPDATE content_runs
                SET status = 'compliance'
                WHERE status IN ('checking', 'fixing')
                """
            )
        )
        conn.execute(
            text(
                """
                UPDATE content_runs
                SET status = 'completed'
                WHERE status = 'done'
                """
            )
        )


class ContentRun(Base):
    __tablename__ = "content_runs"

    id = Column(String, primary_key=True, default=_uuid)
    input_filename = Column(String, nullable=True)
    input_text = Column(Text, nullable=False)
    strategy_json = Column(JSON, nullable=True)
    status = Column(
        Enum("pending", "strategizing", "drafting", "compliance", "localizing", "publishing", "completed", "failed", name="run_status"),
        default="pending",
    )
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    completed_at = Column(DateTime, nullable=True)

    drafts = relationship("Draft", back_populates="run", cascade="all, delete-orphan")
    audit_logs = relationship("AuditLog", back_populates="run", cascade="all, delete-orphan")


class Draft(Base):
    __tablename__ = "drafts"

    id = Column(String, primary_key=True, default=_uuid)
    run_id = Column(String, ForeignKey("content_runs.id"), nullable=False)
    channel = Column(
        Enum("blog", "linkedin", "email", "twitter", name="channel_type"),
        nullable=False,
    )
    version = Column(Integer, default=1)
    content = Column(Text, nullable=False)
    status = Column(
        Enum("drafting", "compliance_review", "approved", "rejected", name="draft_status"),
        default="drafting",
    )
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    run = relationship("ContentRun", back_populates="drafts")
    compliance_results = relationship("ComplianceResultRow", back_populates="draft", cascade="all, delete-orphan")


class ComplianceResultRow(Base):
    __tablename__ = "compliance_results"

    id = Column(String, primary_key=True, default=_uuid)
    draft_id = Column(String, ForeignKey("drafts.id"), nullable=False)
    status = Column(Enum("pass", "fail", name="compliance_status"), nullable=False)
    violations = Column(JSON, default=list)
    checked_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    draft = relationship("Draft", back_populates="compliance_results")


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id = Column(String, primary_key=True, default=_uuid)
    run_id = Column(String, ForeignKey("content_runs.id"), nullable=False)
    agent_name = Column(String, nullable=False)
    action = Column(String, nullable=False)
    input_summary = Column(Text, nullable=True)
    output_summary = Column(Text, nullable=True)
    reasoning = Column(Text, nullable=True)
    timestamp = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    duration_ms = Column(Integer, nullable=True)

    run = relationship("ContentRun", back_populates="audit_logs")


def init_db() -> None:
    Base.metadata.create_all(bind=engine)
    normalize_legacy_run_statuses()


def get_db() -> Session:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
