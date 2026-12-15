import pytest

from skillswap import create_app
from skillswap.config import Config, TestConfig
from skillswap.models import ExchangeRequest, Skill, Student, db
from skillswap import utils


@pytest.fixture
def app():
    app = create_app(TestConfig)
    yield app


@pytest.fixture
def client(app):
    return app.test_client()


def sid(app, name):
    with app.app_context():
        return Student.query.filter_by(name=name).one().id


def skill_id(app, name):
    with app.app_context():
        return Skill.query.filter_by(name=name).one().id


def hdr(student_id):
    return {"X-Student-Id": str(student_id)}


# ---------------------------------------------------------------- matching
def test_seed_and_mutual_match(app, client):
    ayesha, bilal = sid(app, "Ayesha Khan"), sid(app, "Bilal Ahmed")
    data = client.get("/api/matches", headers=hdr(ayesha)).get_json()
    mutual = {m["student"]["name"]: m for m in data["mutual"]}
    assert "Bilal Ahmed" in mutual
    m = mutual["Bilal Ahmed"]["match"]
    assert m["type"] == "mutual" and m["fit"] == 50 + 25  # 1/2 of my wants, 1/1 of theirs
    assert m["you_teach"][0]["name"] == "Graphic Designing"
    # Hamza only wants Graphic Designing (one-way: he wants my skill, I want his)
    assert any(c["student"]["name"] == "Hamza Raza" for c in data["mutual"])
    assert all(c["match"]["type"] != "none" for c in data["one_way"])


def test_browse_filters_and_sorts(app, client):
    ayesha = hdr(sid(app, "Ayesha Khan"))
    r = client.get("/api/students?q=python", headers=ayesha).get_json()
    assert {s["student"]["name"] for s in r["students"]} == {"Bilal Ahmed", "Daniyal Sheikh"}
    r = client.get("/api/students?q=python&side=wants", headers=ayesha).get_json()
    assert {s["student"]["name"] for s in r["students"]} == {"Sana Malik"}
    r = client.get("/api/students?category=Marketing", headers=ayesha).get_json()
    assert {s["student"]["name"] for s in r["students"]} == {"Usman Tariq", "Zara Noman"}
    r = client.get("/api/students?mutual=1", headers=ayesha).get_json()
    assert all(s["match"]["type"] == "mutual" for s in r["students"])
    r = client.get("/api/students?sort=name", headers=ayesha).get_json()
    names = [s["student"]["name"] for s in r["students"]]
    assert names == sorted(names) and "Ayesha Khan" not in names
    # LIKE wildcards are escaped, not interpreted
    assert client.get("/api/students?q=%25", headers=ayesha).get_json()["count"] == 0


# ---------------------------------------------------------------- lifecycle
def test_full_exchange_lifecycle_and_ratings(app, client):
    ayesha, bilal = sid(app, "Ayesha Khan"), sid(app, "Bilal Ahmed")
    gd, py = skill_id(app, "Graphic Designing"), skill_id(app, "Python Programming")

    r = client.post("/api/requests", headers=hdr(ayesha), json={
        "recipient_id": bilal, "offered_skill_id": gd, "desired_skill_id": py, "message": "hi"})
    assert r.status_code == 201
    rid = r.get_json()["id"]

    # duplicate open request is refused
    assert client.post("/api/requests", headers=hdr(ayesha), json={
        "recipient_id": bilal, "offered_skill_id": gd, "desired_skill_id": py}).status_code == 409
    # sender cannot accept their own request; stranger cannot see it
    assert client.post(f"/api/requests/{rid}/accept", headers=hdr(ayesha)).status_code == 403
    assert client.post(f"/api/requests/{rid}/accept", headers=hdr(sid(app, "Sana Malik"))).status_code == 404
    # cannot complete before acceptance
    assert client.post(f"/api/requests/{rid}/complete", headers=hdr(bilal)).status_code == 409

    d = client.get("/api/dashboard", headers=hdr(bilal)).get_json()
    assert d["awaiting_your_answer"] == 1 and d["requests"][0]["direction"] == "received"
    assert "contact" not in d["requests"][0]["partner"]  # hidden until accepted

    assert client.post(f"/api/requests/{rid}/accept", headers=hdr(bilal)).get_json()["status"] == "accepted"
    assert client.post(f"/api/requests/{rid}/accept", headers=hdr(bilal)).status_code == 409
    d = client.get("/api/dashboard?tab=accepted", headers=hdr(ayesha)).get_json()
    assert d["requests"][0]["partner"]["contact"] == "bilal.ahmed@campus.example"

    assert client.post(f"/api/requests/{rid}/rate", headers=hdr(ayesha), json={"stars": 5}).status_code == 409
    assert client.post(f"/api/requests/{rid}/complete", headers=hdr(ayesha)).get_json()["status"] == "completed"

    assert client.post(f"/api/requests/{rid}/rate", headers=hdr(ayesha), json={"stars": 6}).status_code == 400
    assert client.post(f"/api/requests/{rid}/rate", headers=hdr(ayesha), json={"stars": 5}).status_code == 200
    assert client.post(f"/api/requests/{rid}/rate", headers=hdr(ayesha), json={"stars": 1}).status_code == 409
    assert client.post(f"/api/requests/{rid}/rate", headers=hdr(bilal), json={"stars": 3}).status_code == 200

    b = client.get(f"/api/students/{bilal}", headers=hdr(ayesha)).get_json()
    assert b["rating"] == {"average": 5.0, "count": 1}
    a = client.get(f"/api/students/{ayesha}", headers=hdr(bilal)).get_json()
    # Ayesha had 4 from Zara in the seed data, plus 3 from Bilal
    assert a["rating"] == {"average": 3.5, "count": 2}


def test_reject_and_withdraw(app, client):
    ayesha, bilal, hamza = (sid(app, n) for n in ("Ayesha Khan", "Bilal Ahmed", "Hamza Raza"))
    gd, py = skill_id(app, "Graphic Designing"), skill_id(app, "Python Programming")
    rid = client.post("/api/requests", headers=hdr(ayesha), json={
        "recipient_id": bilal, "offered_skill_id": gd, "desired_skill_id": py}).get_json()["id"]
    assert client.post(f"/api/requests/{rid}/withdraw", headers=hdr(bilal)).status_code == 403
    assert client.post(f"/api/requests/{rid}/withdraw", headers=hdr(ayesha)).status_code == 204
    with app.app_context():
        assert db.session.get(ExchangeRequest, rid) is None
    rid = client.post("/api/requests", headers=hdr(ayesha), json={
        "recipient_id": bilal, "offered_skill_id": gd, "desired_skill_id": py}).get_json()["id"]
    assert client.post(f"/api/requests/{rid}/reject", headers=hdr(bilal)).get_json()["status"] == "rejected"
    # a declined request does not block a new one
    assert client.post("/api/requests", headers=hdr(ayesha), json={
        "recipient_id": bilal, "offered_skill_id": gd, "desired_skill_id": py}).status_code == 201


def test_request_validation(app, client):
    ayesha, bilal = sid(app, "Ayesha Khan"), sid(app, "Bilal Ahmed")
    gd, py, vid = skill_id(app, "Graphic Designing"), skill_id(app, "Python Programming"), skill_id(app, "Video Editing")
    post = lambda **kw: client.post("/api/requests", headers=hdr(ayesha), json=kw).status_code
    assert post(recipient_id=ayesha, offered_skill_id=gd, desired_skill_id=py) == 400   # self
    assert post(recipient_id=999, offered_skill_id=gd, desired_skill_id=py) == 404
    assert post(recipient_id=bilal, offered_skill_id=vid, desired_skill_id=py) == 400   # I don't offer it
    assert post(recipient_id=bilal, offered_skill_id=gd, desired_skill_id=vid) == 400   # they don't offer it
    assert client.post("/api/requests", json={}).status_code == 401                      # no identity


# ---------------------------------------------------------------- profile + skills
def test_profile_and_skills_api(app, client):
    new = client.post("/api/students", json={"name": "  Noor   Ali ", "offers": ["python programming", "Chess"],
                                             "wants": ["SEO"], "contact": "noor@x.example"})
    assert new.status_code == 201
    s = new.get_json()
    assert s["name"] == "Noor Ali"
    assert [k["name"] for k in s["offers"]] == ["Python Programming", "Chess"]  # canonical + custom
    assert s["offers"][1]["category"] == "Other"
    h = hdr(s["id"])
    assert client.post(f"/api/students/{s['id']}/skills/offers", headers=h, json={"name": "chess"}).status_code == 409
    assert client.patch(f"/api/students/{s['id']}", headers=h, json={"bio": "hello"}).get_json()["bio"] == "hello"
    assert client.patch(f"/api/students/{s['id']}", headers=hdr(sid(app, "Ayesha Khan")), json={"bio": "x"}).status_code == 403
    assert client.delete(f"/api/students/{s['id']}/skills/offers/{s['offers'][1]['id']}", headers=h).status_code == 204
    for i in range(utils.MAX_SKILLS_PER_LIST):
        code = client.post(f"/api/students/{s['id']}/skills/wants", headers=h, json={"name": f"Skill {i}"}).status_code
    assert code == 400  # 1 + 8 > limit
    assert client.post("/api/students", json={"name": ""}).status_code == 400
    assert client.post("/api/students", json={"name": "x" * 500}).status_code == 400


# ---------------------------------------------------------------- web pages
def test_web_pages_render(app, client):
    for url in ("/", "/?q=python&sort=rating&cat=Programming&mutual=1&side=offers", "/matches", "/dashboard",
                "/dashboard?tab=completed", "/dashboard?tab=accepted", "/dashboard?tab=rejected", "/profile",
                "/students/2", f"/students/{sid(app, 'Ayesha Khan')}", "/students/2/request"):
        r = client.get(url)
        assert r.status_code == 200, url
    assert b"Mutual match" in client.get("/matches").data


def test_web_flow_and_escaping(app, client):
    bilal = sid(app, "Bilal Ahmed")
    gd, py = skill_id(app, "Graphic Designing"), skill_id(app, "Python Programming")
    r = client.post("/students", data={"name": "<script>alert(1)</script>"})
    assert r.status_code == 302
    assert b"<script>alert(1)</script>" not in client.get("/profile").data
    client.post("/switch", data={"student_id": sid(app, "Ayesha Khan")})
    r = client.post(f"/students/{bilal}/request", data={
        "offered_skill_id": gd, "desired_skill_id": py, "message": "<b>hi</b>"}, follow_redirects=True)
    assert b"Request sent to Bilal Ahmed" in r.data and b"&lt;b&gt;hi&lt;/b&gt;" in r.data
    client.post("/switch", data={"student_id": bilal})
    with app.app_context():
        rid = ExchangeRequest.query.filter_by(message="<b>hi</b>").one().id
    r = client.post(f"/requests/{rid}/accept", follow_redirects=True)
    assert b"Accepted. You can now contact" in r.data and b"Mark as completed" in r.data
    r = client.post(f"/requests/{rid}/complete", follow_redirects=True)
    assert b"How was your swap" in r.data
    r = client.post(f"/requests/{rid}/rate", data={"stars": 4}, follow_redirects=True)
    assert b"You rated" in r.data
    # server-side errors become flash messages, not 500s
    r = client.post(f"/requests/{rid}/rate", data={"stars": 4}, follow_redirects=True)
    assert b"already rated" in r.data


def test_csrf_enforced_when_enabled():
    class Strict(TestConfig):
        CSRF_ENABLED = True
    app = create_app(Strict)
    c = app.test_client()
    assert c.post("/switch", data={"student_id": 2}).status_code == 400
    page = c.get("/").data.decode()
    token = page.split('name="_csrf" value="')[1].split('"')[0]
    assert c.post("/switch", data={"student_id": 2, "_csrf": token}).status_code == 302


def test_demo_reset_and_config(app, client):
    client.post("/students", data={"name": "Temp"})
    assert client.post("/demo/reset").status_code == 302
    with app.app_context():
        assert Student.query.count() == 8
    assert Config.SQLALCHEMY_DATABASE_URI
