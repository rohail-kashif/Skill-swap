"""HTTP routes: server-rendered pages (`web`) and a JSON API (`api`).

Both layers call the same functions in utils.py, so rules are enforced once.
There is no real login in this prototype: web pages act as the student chosen
in the "Viewing as" switcher (stored in the session); the JSON API acts as the
student named in the `X-Student-Id` header (or `?as=` query parameter).
"""
from urllib.parse import urlparse

from flask import (Blueprint, abort, current_app, flash, jsonify, redirect, render_template,
                   request, session, url_for)

from . import utils
from .models import CATEGORIES, STATUSES, ExchangeRequest, Skill, Student, db
from .utils import ServiceError

web = Blueprint("web", __name__)
api = Blueprint("api", __name__, url_prefix="/api")

TABS = ("market", "matches", "dashboard", "profile")


# ==========================================================================
# web helpers
# ==========================================================================
def _back(default_endpoint="web.market", **values):
    """Redirect to the referring page when it is on this site, else to a default."""
    ref = request.referrer
    if ref and urlparse(ref).netloc == request.host:
        return redirect(ref)
    return redirect(url_for(default_endpoint, **values))


def _me() -> Student:
    me = utils.current_student()
    if me is None:
        abort(404)
    return me


@web.errorhandler(ServiceError)
def _web_service_error(err):
    flash(err.message, "error")
    return _back()


# ==========================================================================
# marketplace
# ==========================================================================
@web.get("/")
def market():
    me = _me()
    f = {
        "q": request.args.get("q", ""),
        "side": "wants" if request.args.get("side") == "wants" else "offers",
        "sort": request.args.get("sort") if request.args.get("sort") in ("match", "rating", "name") else "match",
        "cat": request.args.get("cat") if request.args.get("cat") in CATEGORIES else "All",
        "mutual": request.args.get("mutual") == "1",
    }
    cards = utils.browse(me, f["q"], f["side"], f["cat"], f["sort"], f["mutual"])
    return render_template("market.html", me=me, cards=cards, f=f, categories=list(CATEGORIES),
                           stats=utils.market_stats(), demand=utils.in_demand(), page="market")


@web.get("/students/<int:student_id>")
def student_profile(student_id):
    me, other = _me(), db.get_or_404(Student, student_id)
    info = None if other.id == me.id else utils.match_info(me, other)
    return render_template(
        "student.html", me=me, s=other, info=info, page="market",
        rating=utils.ratings_map().get(other.id, utils.NO_RATING),
        done=utils.completed_count(other.id),
        active=None if other.id == me.id else utils.active_request_between(me.id, other.id))


# ==========================================================================
# matches
# ==========================================================================
@web.get("/matches")
def matches():
    me = _me()
    return render_template("matches.html", me=me, m=utils.find_matches(me), page="matches")


# ==========================================================================
# exchange requests
# ==========================================================================
@web.route("/students/<int:student_id>/request", methods=["GET", "POST"])
def request_exchange(student_id):
    me, other = _me(), db.get_or_404(Student, student_id)
    if other.id == me.id:
        raise ServiceError("You cannot swap with yourself.")
    if request.method == "POST":
        try:
            utils.create_request(me, other.id, request.form.get("offered_skill_id"),
                                 request.form.get("desired_skill_id"), request.form.get("message", ""))
        except ServiceError as err:
            flash(err.message, "error")
            return redirect(url_for("web.request_exchange", student_id=other.id))
        flash(f"Request sent to {other.name}.", "ok")
        return redirect(url_for("web.dashboard", tab="pending"))
    info = utils.match_info(me, other)
    give = info.i_teach + [s for s in me.offers if s not in info.i_teach]
    get = info.i_learn + [s for s in other.offers if s not in info.i_learn]
    return render_template("request_form.html", me=me, s=other, info=info, give=give, get=get, page="market")


@web.post("/requests/<int:request_id>/<action>")
def request_action(request_id, action):
    me = _me()
    req = utils.get_request(request_id, me)
    partner = req.partner_of(me.id)
    result = utils.apply_action(req, me, action)
    flash({"accept": f"Accepted. You can now contact {partner.name}.",
           "reject": "Request declined.",
           "withdraw": "Request withdrawn.",
           "complete": "Marked as completed. Nice swap!"}[action], "ok")
    tab = {"accept": "accepted", "complete": "completed"}.get(action, request.form.get("tab", "pending"))
    return redirect(url_for("web.dashboard", tab=tab if result or action != "withdraw" else "pending"))


@web.post("/requests/<int:request_id>/rate")
def request_rate(request_id):
    me = _me()
    utils.rate_request(utils.get_request(request_id, me), me, request.form.get("stars"))
    flash("Thanks for rating.", "ok")
    return redirect(url_for("web.dashboard", tab="completed"))


@web.get("/dashboard")
def dashboard():
    me = _me()
    return render_template("dashboard.html", me=me, d=utils.dashboard(me, request.args.get("tab", "pending")),
                           page="dashboard")


# ==========================================================================
# profile and skills
# ==========================================================================
@web.route("/profile", methods=["GET", "POST"])
def profile():
    me = _me()
    if request.method == "POST":
        utils.apply_profile(me, request.form)
        db.session.commit()
        flash("Profile saved.", "ok")
        return redirect(url_for("web.profile"))
    return render_template("profile.html", me=me, catalog=Skill.query.order_by(Skill.name).all(),
                           rating=utils.ratings_map().get(me.id, utils.NO_RATING), page="profile",
                           limits=utils.LIMITS, max_skills=utils.MAX_SKILLS_PER_LIST)


@web.post("/profile/skills/<kind>")
def profile_add_skill(kind):
    utils.add_skill(_me(), kind, request.form.get("skill", ""))
    return redirect(url_for("web.profile"))


@web.post("/profile/skills/<kind>/<int:skill_id>/remove")
def profile_remove_skill(kind, skill_id):
    utils.remove_skill(_me(), kind, skill_id)
    return redirect(url_for("web.profile"))


@web.post("/students")
def create_student():
    student = utils.create_student({"name": request.form.get("name", "")})
    session["student_id"] = student.id
    flash("Profile created. Add the skills you offer and want.", "ok")
    return redirect(url_for("web.profile"))


@web.post("/switch")
def switch_student():
    student = db.session.get(Student, request.form.get("student_id", type=int) or 0)
    if student is None:
        raise ServiceError("That student does not exist.", 404)
    session["student_id"] = student.id
    flash(f"Now viewing as {student.name}.", "ok")
    return _back()


# ==========================================================================
# demo helpers
# ==========================================================================
@web.post("/guide/<state>")
def guide(state):
    session["guide_hidden"] = state == "hide"
    return _back()


@web.post("/demo/reset")
def demo_reset():
    if not current_app.config["DEMO_MODE"]:
        abort(404)
    utils.reset_demo_data()
    session.pop("student_id", None)
    session.pop("guide_hidden", None)
    flash("Demo data restored.", "ok")
    return redirect(url_for("web.market"))


# ==========================================================================
# JSON API
# ==========================================================================
def _json_body() -> dict:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ServiceError("Send a JSON object.")
    return data


def _actor() -> Student:
    raw = request.headers.get("X-Student-Id") or request.args.get("as")
    student = db.session.get(Student, int(raw)) if raw and raw.isdigit() else None
    if student is None:
        raise ServiceError("Identify yourself with an X-Student-Id header.", 401)
    return student


@api.errorhandler(ServiceError)
def _api_service_error(err):
    return jsonify(error=err.message), err.status


@api.errorhandler(404)
def _api_404(_):
    return jsonify(error="Not found."), 404


@api.get("/skills")
def api_skills():
    skills = Skill.query.order_by(Skill.category, Skill.name).all()
    return jsonify(skills=[utils.skill_dict(s) for s in skills], categories=list(CATEGORIES))


@api.get("/students")
def api_students():
    me = _actor()
    a = request.args
    cards = utils.browse(
        me, a.get("q", ""), "wants" if a.get("side") == "wants" else "offers",
        a.get("category", "All"), a.get("sort", "match"), a.get("mutual") in ("1", "true"))
    return jsonify(count=len(cards), students=[utils.card_dict(c) for c in cards])


@api.post("/students")
def api_create_student():
    student = utils.create_student(_json_body())
    return jsonify(utils.student_dict(student, include_contact=True)), 201


@api.get("/students/<int:student_id>")
def api_student(student_id):
    me = _actor()
    return jsonify(utils.student_dict(db.get_or_404(Student, student_id), viewer=me))


@api.patch("/students/<int:student_id>")
def api_update_student(student_id):
    me = _actor()
    if me.id != student_id:
        raise ServiceError("You can only edit your own profile.", 403)
    utils.apply_profile(me, _json_body())
    db.session.commit()
    return jsonify(utils.student_dict(me, include_contact=True))


@api.post("/students/<int:student_id>/skills/<kind>")
def api_add_skill(student_id, kind):
    me = _actor()
    if me.id != student_id:
        raise ServiceError("You can only edit your own skills.", 403)
    skill = utils.add_skill(me, kind, _json_body().get("name", ""))
    return jsonify(utils.skill_dict(skill)), 201


@api.delete("/students/<int:student_id>/skills/<kind>/<int:skill_id>")
def api_remove_skill(student_id, kind, skill_id):
    me = _actor()
    if me.id != student_id:
        raise ServiceError("You can only edit your own skills.", 403)
    utils.remove_skill(me, kind, skill_id)
    return "", 204


@api.get("/matches")
def api_matches():
    m = utils.find_matches(_actor())
    return jsonify(mutual=[utils.card_dict(c) for c in m["mutual"]],
                   one_way=[utils.card_dict(c) for c in m["one_way"]])


@api.post("/requests")
def api_create_request():
    me = _actor()
    data = _json_body()
    req = utils.create_request(me, data.get("recipient_id"), data.get("offered_skill_id"),
                               data.get("desired_skill_id"), data.get("message", ""))
    return jsonify(utils.request_dict(req, me)), 201


@api.get("/requests")
def api_requests():
    me = _actor()
    status = request.args.get("status")
    if status and status not in STATUSES:
        raise ServiceError("Unknown status.")
    query = ExchangeRequest.query.filter(
        (ExchangeRequest.requester_id == me.id) | (ExchangeRequest.recipient_id == me.id))
    if status:
        query = query.filter(ExchangeRequest.status == status)
    rows = query.order_by(ExchangeRequest.updated_at.desc(), ExchangeRequest.id.desc()).all()
    return jsonify(requests=[utils.request_dict(r, me) for r in rows])


@api.post("/requests/<int:request_id>/<action>")
def api_request_action(request_id, action):
    me = _actor()
    req = utils.get_request(request_id, me)
    if action == "rate":
        req = utils.rate_request(req, me, _json_body().get("stars"))
    else:
        req = utils.apply_action(req, me, action)
        if req is None:  # withdrawn
            return "", 204
    return jsonify(utils.request_dict(req, me))


@api.get("/dashboard")
def api_dashboard():
    me = _actor()
    d = utils.dashboard(me, request.args.get("tab", "pending"))
    return jsonify(tab=d["tab"], counts=d["counts"],
                   awaiting_your_answer=utils.incoming_pending_count(me.id),
                   requests=[utils.request_dict(r, me) for r in d["items"]])
