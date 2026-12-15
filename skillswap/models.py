"""SQLAlchemy ORM models for SkillSwap.

Student ─┬─< OfferedSkill >─┐
         ├─< DesiredSkill >─┴─ Skill
         └─< ExchangeRequest (requester / recipient, plus the two skills swapped)
"""
from datetime import datetime, timezone

from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import CheckConstraint, UniqueConstraint
from sqlalchemy.orm import declared_attr

db = SQLAlchemy()

# Category name -> hue (0-360) used to colour skill chips in the UI.
CATEGORIES = {
    "Programming": 215,
    "Design": 330,
    "Video & Media": 25,
    "Marketing": 150,
    "Communication": 270,
    "Data & Academics": 185,
}
OTHER_CATEGORY = "Other"

PENDING, ACCEPTED, COMPLETED, REJECTED = "pending", "accepted", "completed", "rejected"
STATUSES = (PENDING, ACCEPTED, COMPLETED, REJECTED)
ACTIVE_STATUSES = (PENDING, ACCEPTED)


def utcnow() -> datetime:
    """Naive UTC timestamp (portable across SQLite and PostgreSQL)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Skill(db.Model):
    """A skill in the shared catalogue. Students link to it as offered/desired."""

    __tablename__ = "skills"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(60), nullable=False, unique=True)
    category = db.Column(db.String(40), nullable=False, default=OTHER_CATEGORY, index=True)

    @property
    def hue(self) -> int:
        return CATEGORIES.get(self.category, 0)

    def __repr__(self):
        return f"<Skill {self.name!r}>"


class Student(db.Model):
    __tablename__ = "students"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    dept = db.Column(db.String(120), nullable=False, default="")
    sem = db.Column(db.String(40), nullable=False, default="")
    contact = db.Column(db.String(120), nullable=False, default="")
    bio = db.Column(db.Text, nullable=False, default="")
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    offered_links = db.relationship(
        "OfferedSkill", back_populates="student", cascade="all, delete-orphan",
        order_by="OfferedSkill.id", lazy="selectin",
    )
    desired_links = db.relationship(
        "DesiredSkill", back_populates="student", cascade="all, delete-orphan",
        order_by="DesiredSkill.id", lazy="selectin",
    )
    sent_requests = db.relationship(
        "ExchangeRequest", foreign_keys="ExchangeRequest.requester_id",
        back_populates="requester", cascade="all, delete-orphan",
    )
    received_requests = db.relationship(
        "ExchangeRequest", foreign_keys="ExchangeRequest.recipient_id",
        back_populates="recipient", cascade="all, delete-orphan",
    )

    @property
    def offers(self):
        """Skills this student can teach."""
        return [link.skill for link in self.offered_links]

    @property
    def wants(self):
        """Skills this student wants to learn."""
        return [link.skill for link in self.desired_links]

    @property
    def initials(self) -> str:
        return "".join(w[0] for w in self.name.split()[:2]).upper() or "?"

    @property
    def hue(self) -> int:
        return ((self.id or 0) * 47 + ord((self.name or "?")[0]) * 13) % 360

    def __repr__(self):
        return f"<Student {self.id} {self.name!r}>"


class _StudentSkill:
    """Shared columns for the two student<->skill association tables."""

    id = db.Column(db.Integer, primary_key=True)

    @declared_attr
    def student_id(cls):
        return db.Column(db.Integer, db.ForeignKey("students.id", ondelete="CASCADE"),
                         nullable=False, index=True)

    @declared_attr
    def skill_id(cls):
        return db.Column(db.Integer, db.ForeignKey("skills.id"), nullable=False, index=True)


class OfferedSkill(_StudentSkill, db.Model):
    """A skill a student offers to teach."""

    __tablename__ = "offered_skills"
    __table_args__ = (UniqueConstraint("student_id", "skill_id", name="uq_offered_student_skill"),)

    student = db.relationship("Student", back_populates="offered_links")
    skill = db.relationship("Skill", lazy="joined")


class DesiredSkill(_StudentSkill, db.Model):
    """A skill a student wants to learn."""

    __tablename__ = "desired_skills"
    __table_args__ = (UniqueConstraint("student_id", "skill_id", name="uq_desired_student_skill"),)

    student = db.relationship("Student", back_populates="desired_links")
    skill = db.relationship("Skill", lazy="joined")


class ExchangeRequest(db.Model):
    """A one-for-one swap proposal.

    The requester teaches `offered_skill` and learns `desired_skill` (which the
    recipient teaches). Lifecycle: pending -> accepted -> completed, or
    pending -> rejected. A requester may withdraw (delete) a pending request.
    After completion each side rates the other once, 1-5.
    """

    __tablename__ = "exchange_requests"
    __table_args__ = (
        CheckConstraint("requester_id <> recipient_id", name="ck_request_not_self"),
        CheckConstraint("status IN ('pending','accepted','completed','rejected')", name="ck_request_status"),
        CheckConstraint("requester_rating IS NULL OR requester_rating BETWEEN 1 AND 5", name="ck_requester_rating"),
        CheckConstraint("recipient_rating IS NULL OR recipient_rating BETWEEN 1 AND 5", name="ck_recipient_rating"),
    )

    id = db.Column(db.Integer, primary_key=True)
    requester_id = db.Column(db.Integer, db.ForeignKey("students.id", ondelete="CASCADE"), nullable=False, index=True)
    recipient_id = db.Column(db.Integer, db.ForeignKey("students.id", ondelete="CASCADE"), nullable=False, index=True)
    offered_skill_id = db.Column(db.Integer, db.ForeignKey("skills.id"), nullable=False)
    desired_skill_id = db.Column(db.Integer, db.ForeignKey("skills.id"), nullable=False)
    message = db.Column(db.Text, nullable=False, default="")
    status = db.Column(db.String(12), nullable=False, default=PENDING, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)
    # Rating GIVEN BY the requester to the recipient, and vice versa.
    requester_rating = db.Column(db.SmallInteger)
    recipient_rating = db.Column(db.SmallInteger)

    requester = db.relationship("Student", foreign_keys=[requester_id], back_populates="sent_requests")
    recipient = db.relationship("Student", foreign_keys=[recipient_id], back_populates="received_requests")
    offered_skill = db.relationship("Skill", foreign_keys=[offered_skill_id], lazy="joined")
    desired_skill = db.relationship("Skill", foreign_keys=[desired_skill_id], lazy="joined")

    # --- perspective helpers: everything is phrased relative to one student ---
    def involves(self, student_id: int) -> bool:
        return student_id in (self.requester_id, self.recipient_id)

    def partner_of(self, student_id: int) -> "Student":
        return self.recipient if student_id == self.requester_id else self.requester

    def skill_taught_by(self, student_id: int) -> Skill:
        return self.offered_skill if student_id == self.requester_id else self.desired_skill

    def skill_learned_by(self, student_id: int) -> Skill:
        return self.desired_skill if student_id == self.requester_id else self.offered_skill

    def rating_given_by(self, student_id: int):
        return self.requester_rating if student_id == self.requester_id else self.recipient_rating

    def __repr__(self):
        return f"<ExchangeRequest {self.id} {self.requester_id}->{self.recipient_id} {self.status}>"
