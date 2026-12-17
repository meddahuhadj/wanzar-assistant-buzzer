"""Tests du serveur WANZAR v4.1 — lancer :  cd backend && ADMIN_KEY=secret pytest ../tests -q"""
import os, sys, json, time, pytest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
os.environ.setdefault("ADMIN_KEY", "secret")
os.environ.setdefault("DATABASE_URL", "sqlite:///./test_wanzar.db")
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
import main

c = TestClient(main.app)
HK = "h" * 32
ROOM = "wanzar-test-room"
TEAMS = [{"id": "t1", "token": "tok1"}, {"id": "t2", "token": "tok2"}]


def host(room=ROOM, hk=HK):
    return c.websocket_connect(f"/ws/{room}/host?hk={hk}")


def state(ws, open_=False, oid=1):
    ws.send_text(json.dumps({"type": "state", "reg": TEAMS, "ps": {"teams": [], "buzz": {"open": open_, "openId": oid}}}))


def recv_until(ws, typ, n=10):
    for _ in range(n):
        m = ws.receive_json()
        if m.get("type") == typ:
            return m
    raise AssertionError("message %s absent" % typ)


def test_health_and_admin_guard():
    assert c.get("/health").status_code == 200
    assert c.get("/api/teams/").status_code == 401
    assert c.get("/api/teams/", headers={"X-Admin-Key": "bad"}).status_code == 401
    assert c.get("/api/teams/", headers={"X-Admin-Key": "secret"}).status_code == 200


def test_host_needs_key_and_room_is_reserved():
    with pytest.raises(WebSocketDisconnect):
        with c.websocket_connect(f"/ws/r-nokey/host") as ws:
            assert ws.receive_json()["type"] == "denied"
            ws.receive_json()
    with host("r-claim") as h1:
        recv_until(h1, "presence")
        with pytest.raises(WebSocketDisconnect):  # un intrus avec une autre clé est refusé
            with host("r-claim", "x" * 32) as h2:
                assert h2.receive_json()["type"] == "denied"
                h2.receive_json()


def test_team_token_checked_and_never_leaked():
    with host() as h:
        recv_until(h, "presence")
        with c.websocket_connect(f"/ws/{ROOM}/display") as d:
            state(h)
            m = recv_until(d, "state")
            assert "reg" not in m and "tok1" not in json.dumps(m)
        with c.websocket_connect(f"/ws/{ROOM}/team?team_id=t1&token=tok1") as t:
            t.send_text(json.dumps({"type": "hello"}))
            assert recv_until(t, "hello_ack")["team_id"] == "t1"
        with pytest.raises(WebSocketDisconnect):
            with c.websocket_connect(f"/ws/{ROOM}/team?team_id=t1&token=WRONG") as t:
                assert t.receive_json()["type"] == "denied"
                t.receive_json()


def test_team_refused_when_host_absent_without_denied():
    with pytest.raises(WebSocketDisconnect):
        with c.websocket_connect("/ws/r-empty/team?team_id=t1&token=tok1") as t:
            t.receive_json()


def test_buzz_clamped_identity_and_duplicates():
    with host() as h:
        recv_until(h, "presence")
        state(h, open_=True, oid=7)
        time.sleep(0.4)
        with c.websocket_connect(f"/ws/{ROOM}/team?team_id=t1&token=tok1") as t1, \
             c.websocket_connect(f"/ws/{ROOM}/team?team_id=t2&token=tok2") as t2:
            # t1 triche : rt=0 et se fait passer pour t2
            t1.send_text(json.dumps({"type": "buzz", "rt": 0, "open_id": 7, "team_id": "t2"}))
            b = recv_until(h, "buzz")
            assert b["team_id"] == "t1" and b["rt"] == main.MIN_RT_MS and b["suspect"] is True
            # doublon ignoré
            t1.send_text(json.dumps({"type": "buzz", "rt": 200, "open_id": 7}))
            # t2 honnête
            t2.send_text(json.dumps({"type": "buzz", "rt": 250, "open_id": 7}))
            b2 = recv_until(h, "buzz")
            assert b2["team_id"] == "t2" and b2["rt"] == 250 and b2["suspect"] is False
            # ancienne ouverture ignorée ; nouvelle ouverture acceptée
            state(h, open_=False, oid=7); state(h, open_=True, oid=8)
            t1.send_text(json.dumps({"type": "buzz", "rt": 300, "open_id": 7}))
            t1.send_text(json.dumps({"type": "buzz", "rt": 300, "open_id": 8}))
            b3 = recv_until(h, "buzz")
            assert b3["open_id"] == 8


def test_rt_longer_than_server_elapsed_is_clamped():
    with host("r-clamp") as h:
        recv_until(h, "presence")
        state(h, open_=True, oid=1)
        time.sleep(0.3)
        with c.websocket_connect("/ws/r-clamp/team?team_id=t1&token=tok1") as t:
            t.send_text(json.dumps({"type": "buzz", "rt": 50000, "open_id": 1}))
            b = recv_until(h, "buzz")
            assert b["rt"] <= b["server_elapsed_ms"] + 5 and b["suspect"] is True
