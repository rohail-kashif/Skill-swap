"""Business logic, helpers and demo seed data.

Routes stay thin: every rule (matching, validation, state transitions,
ratings) lives here so the HTML views and the JSON API behave identically.
"""
import hmac
import secrets
from collections import namedtuple
from dataclasses import dataclass, field
from datetime import timedelta

from flask import session
from sqlalchemy import and_, exists, func, or_
from sqlalchemy.exc import IntegrityError

from .models import (
    ACCEPTED, ACTIVE_STATUSES, CATEGORIES, COMPLETED, OTHER_CATEGORY, PENDING, REJECTED, STATUSES,
    DesiredSkill, ExchangeRequest as ER, OfferedSkill, Skill, Student, db, utcnow,
)

MAX_SKILLS_PER_LIST = 8
LIMITS = {"name": 120, "dept": 120, "sem": 40, "contact": 120, "bio": 500, "message": 500, "skill": 60}
KINDS = {"offers": OfferedSkill, "wants": DesiredSkill}


class ServiceError(Exception):
    """A user-facing failure (validation, permission, bad state)."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message, self.status = message, status


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------
def clean_text(value, limit: int, multiline: bool = False) -> str:
    value = "" if value is None else str(value)
    value = value.strip() if multiline else " ".join(value.split())
    if len(value) > limit:
        raise ServiceError(f"Text is too long (max {limit} characters).")
    return value


def csrf_token() -> str:
    token = session.get("_csrf")
    if not token:
        token = session["_csrf"] = secrets.token_urlsafe(32)
    return token


def csrf_is_valid(sent) -> bool:
    token = session.get("_csrf")
    return bool(token and sent and hmac.compare_digest(token, str(sent)))


def time_ago(then) -> str:
    minutes = round((utcnow() - then).total_seconds() / 60)
    if minutes < 1:
        return "Just now"
    if minutes < 60:
        return f"{minutes} min ago"
    hours = round(minutes / 60)
    if hours < 24:
        return f"{hours} hour{'s' if hours != 1 else ''} ago"
    days = round(hours / 24)
    return f"{days} day{'s' if days != 1 else ''} ago"


def stars(value) -> str:
    filled = int(round(value or 0))
    return "★" * filled + "☆" * (5 - filled)


def current_student():
    """The student the session is 'viewing as' (prototype has no real login)."""
    sid = session.get("student_id")
    student = db.session.get(Student, sid) if sid else None
    if student is None:
        student = Student.query.order_by(Student.id).first()
        if student:
            session["student_id"] = student.id
    return student


# --------------------------------------------------------------------------
# students and skills
# --------------------------------------------------------------------------
def create_student(data: dict) -> Student:
    name = clean_text(data.get("name"), LIMITS["name"])
    if not name:
        raise ServiceError("Please enter a name.")
    student = Student(name=name)
    apply_profile(student, data, require_name=False)
    db.session.add(student)
    db.session.flush()
    for kind in KINDS:
        for skill_name in data.get(kind) or []:
            add_skill(student, kind, skill_name)
    db.session.commit()
    return student


def apply_profile(student: Student, data: dict, require_name: bool = True) -> None:
    if "name" in data:
        name = clean_text(data["name"], LIMITS["name"])
        if not name and require_name:
            raise ServiceError("Please enter your name.")
        if name:
            student.name = name
    for field_name in ("dept", "sem", "contact"):
        if field_name in data:
            setattr(student, field_name, clean_text(data[field_name], LIMITS[field_name]))
    if "bio" in data:
        student.bio = clean_text(data["bio"], LIMITS["bio"], multiline=True)


def get_or_create_skill(raw_name) -> Skill:
    name = clean_text(raw_name, LIMITS["skill"])
    if not name:
        raise ServiceError("Enter a skill name.")
    skill = Skill.query.filter(func.lower(Skill.name) == name.lower()).first()
    if skill:
        return skill
    skill = Skill(name=name, category=OTHER_CATEGORY)
    try:
        with db.session.begin_nested():
            db.session.add(skill)
    except IntegrityError:  # created concurrently by someone else
        skill = Skill.query.filter(func.lower(Skill.name) == name.lower()).one()
    return skill


def add_skill(student: Student, kind: str, raw_name) -> Skill:
    if kind not in KINDS:
        raise ServiceError("Unknown skill list.", 404)
    links = student.offered_links if kind == "offers" else student.desired_links
    skill = get_or_create_skill(raw_name)
    if any(link.skill_id == skill.id for link in links):
        raise ServiceError("Already on your list.", 409)
    if len(links) >= MAX_SKILLS_PER_LIST:
        raise ServiceError(f"You can list up to {MAX_SKILLS_PER_LIST} skills.")
    links.append(KINDS[kind](skill=skill))
    db.session.commit()
    return skill


def remove_skill(student: Student, kind: str, skill_id: int) -> None:
    if kind not in KINDS:
        raise ServiceError("Unknown skill list.", 404)
    links = student.offered_links if kind == "offers" else student.desired_links
    link = next((l for l in links if l.skill_id == skill_id), None)
    if link is None:
        raise ServiceError("That skill is not on your list.", 404)
    links.remove(link)  # delete-orphan removes the row
    db.session.commit()


# --------------------------------------------------------------------------
# ratings
# --------------------------------------------------------------------------
Rating = namedtuple("Rating", "avg n")
NO_RATING = Rating(0.0, 0)


def ratings_map() -> dict:
    """{student_id: Rating} from completed swaps, using two grouped queries."""
    totals = {}
    for owner_col, given_col in ((ER.requester_id, ER.recipient_rating),
                                 (ER.recipient_id, ER.requester_rating)):
        rows = (db.session.query(owner_col, func.sum(given_col), func.count(given_col))
                .filter(ER.status == COMPLETED, given_col.isnot(None))
                .group_by(owner_col).all())
        for sid, total, count in rows:
            t = totals.setdefault(sid, [0, 0])
            t[0] += total
            t[1] += count
    return {sid: Rating(t[0] / t[1], t[1]) for sid, t in totals.items() if t[1]}


def completed_count(student_id: int) -> int:
    return ER.query.filter(ER.status == COMPLETED,
                           or_(ER.requester_id == student_id, ER.recipient_id == student_id)).count()


# --------------------------------------------------------------------------
# matching
# --------------------------------------------------------------------------
@dataclass
class MatchInfo:
    i_teach: list = field(default_factory=list)   # skills I offer that they want
    i_learn: list = field(default_factory=list)   # skills they offer that I want
    fit: int = 0

    @property
    def type(self) -> str:
        if self.i_teach and self.i_learn:
            return "mutual"
        if self.i_learn:
            return "learn"
        if self.i_teach:
            return "teach"
        return "none"

    @property
    def combinations(self) -> int:
        return len(self.i_teach) * len(self.i_learn)

    @property
    def score(self) -> int:
        n = len(self.i_teach) + len(self.i_learn)
        return {"mutual": 100 + n * 5, "none": 0}.get(self.type, 50 + n * 5)


def match_info(me: Student, other: Student) -> MatchInfo:
    my_wants = {s.id for s in me.wants}
    their_wants = {s.id for s in other.wants}
    i_teach = [s for s in me.offers if s.id in their_wants]
    i_learn = [s for s in other.offers if s.id in my_wants]
    fit = 50 * len(i_learn) / max(1, len(my_wants)) + 50 * len(i_teach) / max(1, len(their_wants))
    return MatchInfo(i_teach, i_learn, int(fit + 0.5))


@dataclass
class Card:
    student: Student
    info: MatchInfo
    rating: Rating
    active: "ER | None"


def active_request_map(student_id: int) -> dict:
    """{other_student_id: open (pending/accepted) request} for one student."""
    rows = ER.query.filter(ER.status.in_(ACTIVE_STATUSES),
                           or_(ER.requester_id == student_id, ER.recipient_id == student_id)).all()
    return {r.partner_of(student_id).id: r for r in rows}


def active_request_between(a_id: int, b_id: int):
    return ER.query.filter(
        ER.status.in_(ACTIVE_STATUSES),
        or_(and_(ER.requester_id == a_id, ER.recipient_id == b_id),
            and_(ER.requester_id == b_id, ER.recipient_id == a_id)),
    ).first()


def _like(text: str) -> str:
    escaped = text.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def browse(me: Student, q: str = "", side: str = "offers", category: str = "All",
           sort: str = "match", mutual_only: bool = False) -> list:
    """Marketplace search. Text/category filters run in SQL; match logic in Python."""
    link = DesiredSkill if side == "wants" else OfferedSkill
    query = Student.query.filter(Student.id != me.id)

    if category and category != "All":
        query = query.filter(exists().where(and_(
            link.student_id == Student.id, link.skill_id == Skill.id, Skill.category == category)))
    q = (q or "").strip()
    if q:
        pattern = _like(q)
        query = query.filter(or_(
            func.lower(Student.name).like(pattern, escape="\\"),
            func.lower(Student.dept).like(pattern, escape="\\"),
            exists().where(and_(link.student_id == Student.id, link.skill_id == Skill.id,
                                func.lower(Skill.name).like(pattern, escape="\\"))),
        ))

    ratings, active = ratings_map(), active_request_map(me.id)
    cards = [Card(s, match_info(me, s), ratings.get(s.id, NO_RATING), active.get(s.id))
             for s in query.all()]
    if mutual_only:
        cards = [c for c in cards if c.info.type == "mutual"]

    if sort == "name":
        cards.sort(key=lambda c: c.student.name.lower())
    elif sort == "rating":
        cards.sort(key=lambda c: (-c.rating.avg, -c.info.score, c.student.name.lower()))
    else:
        cards.sort(key=lambda c: (-c.info.score, c.student.name.lower()))
    return cards


def find_matches(me: Student) -> dict:
    """Students who fit me, split into mutual and one-way matches."""
    ratings, active = ratings_map(), active_request_map(me.id)
    cards = [Card(s, match_info(me, s), ratings.get(s.id, NO_RATING), active.get(s.id))
             for s in Student.query.filter(Student.id != me.id).all()]
    cards = sorted((c for c in cards if c.info.score > 0),
                   key=lambda c: (-c.info.score, c.student.name.lower()))
    return {"mutual": [c for c in cards if c.info.type == "mutual"],
            "one_way": [c for c in cards if c.info.type != "mutual"]}


def market_stats() -> dict:
    return {
        "students": Student.query.count(),
        "skills_on_offer": db.session.query(func.count(func.distinct(OfferedSkill.skill_id))).scalar() or 0,
        "open_swaps": ER.query.filter(ER.status.in_(ACTIVE_STATUSES)).count(),
        "completed_swaps": ER.query.filter(ER.status == COMPLETED).count(),
    }


def in_demand(limit: int = 5) -> list:
    """Most-wanted skills as [(Skill, count)]."""
    n = func.count(DesiredSkill.id)
    return (db.session.query(Skill, n).join(DesiredSkill, DesiredSkill.skill_id == Skill.id)
            .group_by(Skill.id).order_by(n.desc(), Skill.name).limit(limit).all())


# --------------------------------------------------------------------------
# exchange requests
# --------------------------------------------------------------------------
def create_request(me: Student, recipient_id, offered_skill_id, desired_skill_id, message="") -> ER:
    other = db.session.get(Student, recipient_id) if recipient_id else None
    if other is None:
        raise ServiceError("That student does not exist.", 404)
    if other.id == me.id:
        raise ServiceError("You cannot swap with yourself.")
    if active_request_between(me.id, other.id):
        raise ServiceError("You already have an open exchange with this student.", 409)
    teach = next((s for s in me.offers if s.id == _as_int(offered_skill_id)), None)
    learn = next((s for s in other.offers if s.id == _as_int(desired_skill_id)), None)
    if teach is None:
        raise ServiceError("Pick one of the skills you offer.")
    if learn is None:
        raise ServiceError(f"Pick one of the skills {other.name} offers.")
    req = ER(requester=me, recipient=other, offered_skill=teach, desired_skill=learn,
             message=clean_text(message, LIMITS["message"], multiline=True), status=PENDING)
    db.session.add(req)
    db.session.commit()
    return req


def _as_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def get_request(request_id: int, actor: Student) -> ER:
    req = db.session.get(ER, request_id)
    if req is None or not req.involves(actor.id):
        raise ServiceError("Exchange not found.", 404)  # same answer for "not yours"
    return req


def apply_action(req: ER, actor: Student, action: str) -> "ER | None":
    """accept / reject / withdraw / complete. Returns None when withdrawn (row deleted)."""
    is_requester = req.requester_id == actor.id
    if action in ("accept", "reject"):
        if is_requester:
            raise ServiceError("Only the student who received the request can answer it.", 403)
        if req.status != PENDING:
            raise ServiceError("This request has already been answered.", 409)
        req.status = ACCEPTED if action == "accept" else REJECTED
    elif action == "withdraw":
        if not is_requester:
            raise ServiceError("Only the sender can withdraw a request.", 403)
        if req.status != PENDING:
            raise ServiceError("Only pending requests can be withdrawn.", 409)
        db.session.delete(req)
        db.session.commit()
        return None
    elif action == "complete":
        if req.status != ACCEPTED:
            raise ServiceError("Only accepted exchanges can be completed.", 409)
        req.status = COMPLETED
    else:
        raise ServiceError("Unknown action.", 404)
    req.updated_at = utcnow()
    db.session.commit()
    return req


def rate_request(req: ER, actor: Student, value) -> ER:
    stars_given = _as_int(value)
    if stars_given is None or not 1 <= stars_given <= 5:
        raise ServiceError("Rating must be between 1 and 5.")
    if req.status != COMPLETED:
        raise ServiceError("You can rate once the exchange is completed.", 409)
    if req.rating_given_by(actor.id) is not None:
        raise ServiceError("You already rated this exchange.", 409)
    if actor.id == req.requester_id:
        req.requester_rating = stars_given
    else:
        req.recipient_rating = stars_given
    db.session.commit()
    return req


def contact_visible(viewer_id, student_id) -> bool:
    """Contact details are shared only between partners of an accepted/completed swap."""
    if viewer_id == student_id:
        return True
    return db.session.query(exists().where(and_(
        ER.status.in_((ACCEPTED, COMPLETED)),
        or_(and_(ER.requester_id == viewer_id, ER.recipient_id == student_id),
            and_(ER.requester_id == student_id, ER.recipient_id == viewer_id))))).scalar()


def dashboard(student: Student, tab: str = PENDING) -> dict:
    tab = tab if tab in STATUSES else PENDING
    mine = ER.query.filter(or_(ER.requester_id == student.id, ER.recipient_id == student.id))
    counts = dict(mine.with_entities(ER.status, func.count(ER.id)).group_by(ER.status).all())
    items = mine.filter(ER.status == tab).order_by(ER.updated_at.desc(), ER.id.desc()).all()
    return {"tab": tab, "counts": {s: counts.get(s, 0) for s in STATUSES}, "items": items}


def incoming_pending_count(student_id: int) -> int:
    return ER.query.filter_by(recipient_id=student_id, status=PENDING).count()


# --------------------------------------------------------------------------
# JSON serialisers
# --------------------------------------------------------------------------
def skill_dict(s: Skill) -> dict:
    return {"id": s.id, "name": s.name, "category": s.category}


def student_dict(s: Student, viewer: "Student | None" = None, ratings=None, include_contact=False) -> dict:
    rating = (ratings if ratings is not None else ratings_map()).get(s.id, NO_RATING)
    data = {
        "id": s.id, "name": s.name, "dept": s.dept, "sem": s.sem, "bio": s.bio,
        "offers": [skill_dict(k) for k in s.offers], "wants": [skill_dict(k) for k in s.wants],
        "rating": {"average": round(rating.avg, 2), "count": rating.n},
        "completed_swaps": completed_count(s.id),
    }
    if include_contact or (viewer and contact_visible(viewer.id, s.id)):
        data["contact"] = s.contact
    return data


def card_dict(c: Card) -> dict:
    return {
        "student": student_dict(c.student, ratings={c.student.id: c.rating}),
        "match": {"type": c.info.type, "fit": c.info.fit, "score": c.info.score,
                  "you_teach": [skill_dict(k) for k in c.info.i_teach],
                  "you_learn": [skill_dict(k) for k in c.info.i_learn]},
        "open_request_id": c.active.id if c.active else None,
    }


def request_dict(r: ER, viewer: Student) -> dict:
    partner = r.partner_of(viewer.id)
    data = {
        "id": r.id, "status": r.status, "direction": "sent" if r.requester_id == viewer.id else "received",
        "partner": {"id": partner.id, "name": partner.name},
        "you_teach": skill_dict(r.skill_taught_by(viewer.id)),
        "you_learn": skill_dict(r.skill_learned_by(viewer.id)),
        "message": r.message, "created_at": r.created_at.isoformat() + "Z",
        "updated_at": r.updated_at.isoformat() + "Z",
        "your_rating": r.rating_given_by(viewer.id),
    }
    if r.status in (ACCEPTED, COMPLETED):
        data["partner"]["contact"] = partner.contact
    return data


# --------------------------------------------------------------------------
# catalogue + demo data
# --------------------------------------------------------------------------
CATALOG = [
    ("Python Programming", "Programming"), ("Web Development", "Programming"),
    ("C++ Programming", "Programming"), ("Java Programming", "Programming"),
    ("Graphic Designing", "Design"), ("UI/UX Design", "Design"),
    ("Video Editing", "Video & Media"), ("Photography", "Video & Media"),
    ("Digital Marketing", "Marketing"), ("Content Writing", "Marketing"), ("SEO", "Marketing"),
    ("Public Speaking", "Communication"), ("English Speaking", "Communication"),
    ("Excel & Data Analysis", "Data & Academics"), ("Research Writing", "Data & Academics"),
]
assert {c for _, c in CATALOG} <= set(CATEGORIES)


def ensure_catalog() -> None:
    have = {n.lower() for (n,) in db.session.query(Skill.name)}
    for name, category in CATALOG:
        if name.lower() not in have:
            db.session.add(Skill(name=name, category=category))
    db.session.commit()


_DEMO_STUDENTS = [
    ("Ayesha Khan", "Media Design", "Semester 4", "Designs posters for campus societies. Wants to automate boring tasks with code.", ["Graphic Designing"], ["Python Programming", "Web Development"]),
    ("Bilal Ahmed", "Computer Science", "Semester 3", "Solves problems in Python for fun. My slides always look rough.", ["Python Programming", "C++ Programming"], ["Graphic Designing"]),
    ("Hira Siddiqui", "Media Studies", "Semester 5", "Edits short films and event highlights.", ["Video Editing", "Photography"], ["Digital Marketing"]),
    ("Usman Tariq", "Business Administration", "Semester 6", "Runs social media for a student startup.", ["Digital Marketing", "SEO"], ["Video Editing", "Web Development"]),
    ("Sana Malik", "Software Engineering", "Semester 2", "Likes clean app screens and good photos.", ["UI/UX Design", "Photography"], ["Python Programming", "Video Editing"]),
    ("Hamza Raza", "Computer Science", "Semester 5", "Builds websites for small shops.", ["Web Development", "Java Programming"], ["UI/UX Design", "Graphic Designing"]),
    ("Zara Noman", "Mass Communication", "Semester 4", "Debater and blogger.", ["Public Speaking", "Content Writing"], ["Graphic Designing", "Web Development"]),
    ("Daniyal Sheikh", "Data Science", "Semester 7", "Spreadsheets and dashboards are my thing.", ["Excel & Data Analysis", "Python Programming"], ["Photography", "Public Speaking"]),
]
# (requester#, recipient#, teaches, learns, status, hours_ago_created, hours_ago_updated, ratings(by requester, by recipient))
_DEMO_REQUESTS = [
    (6, 1, "Web Development", "Graphic Designing", PENDING, 2, None, (None, None),
     "Hi Ayesha! I can walk you through HTML and CSS basics if you help me with Graphic Designing."),
    (1, 7, "Graphic Designing", "Content Writing", COMPLETED, 12 * 24, 9 * 24, (5, 4), ""),
    (3, 4, "Video Editing", "Digital Marketing", ACCEPTED, 3 * 24, 2 * 24, (None, None), ""),
    (1, 8, "Graphic Designing", "Python Programming", REJECTED, 5 * 24, 4 * 24, (None, None), ""),
    (8, 5, "Python Programming", "Photography", COMPLETED, 20 * 24, 14 * 24, (5, 5), ""),
]


def seed_demo_data() -> None:
    """Load the sample campus from the prototype. Assumes empty tables."""
    ensure_catalog()
    students = []
    for name, dept, sem, bio, offers, wants in _DEMO_STUDENTS:
        slug = name.lower().replace(" ", ".")
        s = Student(name=name, dept=dept, sem=sem, bio=bio, contact=f"{slug}@campus.example")
        db.session.add(s)
        students.append(s)
    db.session.flush()
    for s, row in zip(students, _DEMO_STUDENTS):
        for kind, names in (("offers", row[4]), ("wants", row[5])):
            for n in names:
                (s.offered_links if kind == "offers" else s.desired_links).append(
                    KINDS[kind](skill=get_or_create_skill(n)))
    now = utcnow()
    for a, b, teach, learn, status, created, updated, (ra, rb), msg in _DEMO_REQUESTS:
        db.session.add(ER(
            requester=students[a - 1], recipient=students[b - 1],
            offered_skill=get_or_create_skill(teach), desired_skill=get_or_create_skill(learn),
            status=status, message=msg, requester_rating=ra, recipient_rating=rb,
            created_at=now - timedelta(hours=created),
            updated_at=now - timedelta(hours=updated if updated is not None else created),
        ))
    db.session.commit()


def reset_demo_data() -> None:
    db.drop_all()
    db.create_all()
    seed_demo_data()
