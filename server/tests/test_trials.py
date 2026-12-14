import sqlite3
from fastapi.testclient import TestClient
from app.spaces import create_app
from test_spaces import headers


def test_trials(tmp_path,monkeypatch):
    admin="fixture-"+"a"*40
    issue={"X-Trial-Request":"create"}
    monkeypatch.setenv("AGENTGUARD_TRIAL_LIMIT","0")
    with TestClient(create_app(tmp_path,admin)) as c:
        assert c.get("/",follow_redirects=False).headers["location"]=="/ui/#/home"
        for file in ("", "blue.css", "story.js", "experience.js", "tour.html", "collaboration.js"):
            assert c.get("/ui/"+file).is_success
        assert c.post("/trial",headers=issue).status_code==403
        monkeypatch.setenv("AGENTGUARD_TRIAL_LIMIT","50")
        assert c.get("/trial").json()["remaining"]==20
        assert c.post("/trial").status_code==403
        trial=c.post("/trial",headers=issue).json()
        assert c.post("/trial",headers=issue).status_code==429
        web,agent=[headers(trial["tokens"][k]) for k in ("web","exec")]
        with sqlite3.connect(tmp_path/"registry.sqlite") as db:
            def expiry():
                return db.execute("SELECT expires FROM trials").fetchone()[0]
            assert expiry() is None
            assert c.get("/space",headers=web).is_success
            first=expiry()
            assert first and c.get("/space",headers=agent).is_success and expiry()==first
            db.execute("UPDATE trials SET expires=1")
            db.commit()
            assert c.get("/space",headers=web).status_code==401
            assert c.get("/space",headers=agent).status_code==401
            db.execute("UPDATE trials SET expires=?",(first,))
            db.commit()
        assert c.get("/trial/list",headers=web).status_code==403
        listing=c.get("/trial/list",headers=headers(admin)).json()
        assert listing[0]["id"]==trial["id"] and "tokens" not in listing[0]
        revoke={"X-Trial-Space":trial["id"]}
        assert c.post("/trial/revoke",headers={**web,**revoke}).status_code==403
        assert c.post("/trial/revoke",headers={**headers(admin),**revoke}).is_success
        assert c.get("/space",headers=web).status_code==401
        assert c.get("/space",headers=agent).status_code==401
        assert c.get("/ui/mark.svg").is_success
