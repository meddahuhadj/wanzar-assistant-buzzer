from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from typing import Optional, List, Dict, Any
import asyncio
import json
import os
import uuid
import time
import hmac
import re
from datetime import datetime

from sqlalchemy import (
    create_engine, Column, Integer, String, Boolean,
    DateTime, JSON, Text
)
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker, Session

# ============================================================
# Database Setup (SQLAlchemy)
# ============================================================

SQLALCHEMY_DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./wanzar.db")
if SQLALCHEMY_DATABASE_URL.startswith("postgres://"):
    SQLALCHEMY_DATABASE_URL = SQLALCHEMY_DATABASE_URL.replace("postgres://", "postgresql://", 1)

engine_kwargs = {}
if SQLALCHEMY_DATABASE_URL.startswith("sqlite"):
    engine_kwargs["connect_args"] = {"check_same_thread": False}
engine = create_engine(SQLALCHEMY_DATABASE_URL, **engine_kwargs)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


class Team(Base):
    __tablename__ = "teams"
    id = Column(String, primary_key=True, index=True)
    name = Column(String, index=True, nullable=False)
    points = Column(Integer, default=0)
    token = Column(String, unique=True, index=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class Competition(Base):
    __tablename__ = "competitions"
    id = Column(String, primary_key=True, index=True, default=lambda: str(uuid.uuid4()))
    name = Column(String, nullable=False)
    status = Column(String, default="waiting")  # waiting, active, paused, finished
    round_index = Column(Integer, default=0)
    round_title = Column(String, default="Warm-up")
    created_at = Column(DateTime, default=datetime.utcnow)
    finished_at = Column(DateTime, nullable=True)


class Question(Base):
    __tablename__ = "questions"
    id = Column(String, primary_key=True, index=True, default=lambda: str(uuid.uuid4()))
    round = Column(String, default="warmup", index=True)
    category = Column(String, default="general")
    question = Column(Text, nullable=False)
    answer = Column(Text, nullable=False)
    clues = Column(JSON, default=[])
    points = Column(Integer, default=0)
    note = Column(String, default="")
    image = Column(String, nullable=True)
    group = Column(String, nullable=True)
    used = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class LogEntry(Base):
    __tablename__ = "log_entries"
    id = Column(String, primary_key=True, index=True, default=lambda: str(uuid.uuid4()))
    competition_id = Column(String, index=True)
    team_id = Column(String, index=True)
    action = Column(String, nullable=False)
    details = Column(JSON, default={})
    points = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.utcnow)


class Setting(Base):
    __tablename__ = "settings"
    key = Column(String, primary_key=True, index=True)
    value = Column(Text, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


Base.metadata.create_all(bind=engine)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# ============================================================
# Schemas
# ============================================================

class TeamCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    points: int = Field(0, ge=0)


class TeamUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    points: Optional[int] = Field(None, ge=0)


class CompetitionCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)


class QuestionCreate(BaseModel):
    round: str = Field("warmup", max_length=50)
    category: str = Field("general", max_length=100)
    question: str = Field(..., min_length=1)
    answer: str = Field(..., min_length=1)
    clues: List[str] = Field(default_factory=list)
    points: int = Field(0, ge=0)
    image: Optional[str] = Field(None, max_length=500)
    group: Optional[str] = Field(None, max_length=100)


class QuestionUpdate(BaseModel):
    question: Optional[str] = Field(None, min_length=1)
    answer: Optional[str] = Field(None, min_length=1)
    clues: Optional[List[str]] = None
    points: Optional[int] = Field(None, ge=0)
    image: Optional[str] = Field(None, max_length=500)
    group: Optional[str] = Field(None, max_length=100)
    used: Optional[bool] = None


class LogEntryCreate(BaseModel):
    competition_id: Optional[str] = ""
    team_id: Optional[str] = ""
    action: str = Field(..., max_length=100)
    details: Optional[Dict[str, Any]] = Field(default_factory=dict)
    points: int = 0


class SettingsUpdate(BaseModel):
    domain: Optional[str] = None
    room: Optional[str] = None
    jitsiEmbed: Optional[bool] = None
    model: Optional[str] = None
    penalty: Optional[int] = Field(None, ge=0)
    buzzWindow: Optional[int] = Field(None, ge=0)
    answerSec: Optional[int] = Field(None, ge=0)


# ============================================================
# Sécurité / configuration (v4.1)
# ============================================================

ADMIN_KEY = os.getenv("ADMIN_KEY", "")
ALLOWED_ORIGINS = [o.strip() for o in os.getenv("ALLOWED_ORIGINS", "").split(",") if o.strip()] or [
    "https://wanzar-assistant-v41.vercel.app",
    "http://localhost:8000",
    "http://127.0.0.1:8000",
]
MIN_RT_MS = int(os.getenv("MIN_RT_MS", "100"))            # temps de réaction minimal plausible
RT_SLACK_MS = int(os.getenv("RT_SLACK_MS", "300"))        # tolérance entre mesure tablette et mesure serveur
MAX_ROOM_CLIENTS = int(os.getenv("MAX_ROOM_CLIENTS", "40"))
MAX_TEAM_MSG = 2048
MAX_HOST_MSG = 4_000_000
ROOM_TTL_SEC = 12 * 3600
ROOM_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,80}$")


def _eq(a: str, b: str) -> bool:
    return hmac.compare_digest((a or "").encode(), (b or "").encode())


class RoomMeta:
    """État de sécurité d'une salle : clé animateur, jetons d'équipes, ouverture du buzzer."""

    def __init__(self):
        self.hk = ""
        self.tokens: Dict[str, str] = {}
        self.open_id = None
        self.open_ts = 0.0
        self.was_open = False
        self.buzzed = set()
        self.rtts: Dict[str, int] = {}
        self.last = time.monotonic()


# ============================================================
# WebSocket Room Manager (matches WANZAR frontend protocol)
# ============================================================

class RoomClient:
    def __init__(self, ws: WebSocket, role: str, team_id: str = "", token: str = ""):
        self.ws = ws
        self.role = role
        self.team_id = team_id
        self.token = token


class WSManager:
    def __init__(self):
        self.rooms: Dict[str, List[RoomClient]] = {}
        self.meta: Dict[str, RoomMeta] = {}
        self.lock = asyncio.Lock()

    def get_meta(self, room: str) -> RoomMeta:
        m = self.meta.get(room)
        if m is None:
            m = self.meta[room] = RoomMeta()
        m.last = time.monotonic()
        return m

    def purge(self) -> None:
        now = time.monotonic()
        for r in [r for r, m in self.meta.items() if r not in self.rooms and now - m.last > ROOM_TTL_SEC]:
            self.meta.pop(r, None)

    async def connect(self, room: str, role: str, ws: WebSocket, team_id: str = "", token: str = "") -> RoomClient:
        client = RoomClient(ws, role, team_id, token)
        async with self.lock:
            self.rooms.setdefault(room, []).append(client)
        return client

    def disconnect(self, room: str, ws: WebSocket) -> None:
        clients = self.rooms.get(room, [])
        self.rooms[room] = [c for c in clients if c.ws != ws]
        if not self.rooms[room]:
            self.rooms.pop(room, None)

    async def _safe_send(self, ws: WebSocket, message: dict) -> bool:
        try:
            await ws.send_json(message)
            return True
        except Exception:
            return False

    async def broadcast_to_room(self, room: str, message: dict, exclude_role: Optional[str] = None, exclude_ws: Optional[WebSocket] = None):
        async with self.lock:
            targets = list(self.rooms.get(room, []))
        stale = []
        for c in targets:
            if exclude_role and c.role == exclude_role:
                continue
            if exclude_ws is not None and c.ws == exclude_ws:
                continue
            ok = await self._safe_send(c.ws, message)
            if not ok:
                stale.append(c.ws)
        for ws in stale:
            self.disconnect(room, ws)

    async def send_to_role(self, room: str, role: str, message: dict):
        async with self.lock:
            targets = [c for c in self.rooms.get(room, []) if c.role == role]
        stale = []
        for c in targets:
            ok = await self._safe_send(c.ws, message)
            if not ok:
                stale.append(c.ws)
        for ws in stale:
            self.disconnect(room, ws)

    def presence(self, room: str) -> dict:
        clients = self.rooms.get(room, [])
        meta = self.meta.get(room)
        teams = []
        seen = set()
        for c in clients:
            if c.role == "team" and c.team_id and c.team_id not in seen:
                seen.add(c.team_id)
                teams.append({"team_id": c.team_id, "rtt": meta.rtts.get(c.team_id) if meta else None})
        return {
            "type": "presence",
            "room": room,
            "teams": teams,
            "counts": {
                "host": sum(1 for c in clients if c.role == "host"),
                "display": sum(1 for c in clients if c.role == "display"),
                "team": sum(1 for c in clients if c.role == "team"),
            },
        }

    async def notify_presence(self, room: str):
        await self.send_to_role(room, "host", self.presence(room))


ws_manager = WSManager()

# ============================================================
# App
# ============================================================

app = FastAPI(
    title="WANZAR API",
    description="Competition Inter-Libraries System - Saida",
    version="4.1.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def admin_guard(request, call_next):
    """Toutes les routes /api/* (hors /api/health et /api/public/*) exigent l'en-tête X-Admin-Key."""
    p = request.url.path
    if p.startswith("/api/") and p != "/api/health" and not p.startswith("/api/public/") and request.method != "OPTIONS":
        if not ADMIN_KEY:
            return JSONResponse({"detail": "Admin API disabled (ADMIN_KEY not set)"}, status_code=503)
        if not _eq(request.headers.get("x-admin-key", ""), ADMIN_KEY):
            return JSONResponse({"detail": "Unauthorized"}, status_code=401)
    return await call_next(request)


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC_FILES = {"index.html", "sw.js", "manifest.webmanifest", "icon.svg", "wanzar-speaking.jpg", "zellige-border.jpg"}


@app.get("/")
async def root():
    index = os.path.join(ROOT, "index.html")
    if os.path.isfile(index):
        return FileResponse(index)
    return {"message": "WANZAR ASSISTANT v4.1 Server running"}


@app.get("/health")
async def health():
    return {"status": "ok", "version": "4.1.0"}


@app.get("/api/health")
async def api_health():
    return {"status": "ok", "version": "4.1.0"}


# ============================================================
# Teams API
# ============================================================

@app.post("/api/teams/")
async def create_team(team: TeamCreate, db: Session = Depends(get_db)):
    team_id = f"t_{uuid.uuid4().hex[:10]}"
    token = uuid.uuid4().hex
    db_team = Team(id=team_id, name=team.name, points=team.points, token=token)
    db.add(db_team)
    db.commit()
    db.refresh(db_team)
    return {"id": db_team.id, "name": db_team.name, "points": db_team.points, "token": db_team.token}


@app.get("/api/teams/")
async def list_teams(db: Session = Depends(get_db)):
    teams = db.query(Team).order_by(Team.created_at.asc()).all()
    return [{"id": t.id, "name": t.name, "points": t.points, "token": t.token} for t in teams]


@app.put("/api/teams/{team_id}")
async def update_team(team_id: str, team: TeamUpdate, db: Session = Depends(get_db)):
    db_team = db.query(Team).filter(Team.id == team_id).first()
    if not db_team:
        raise HTTPException(status_code=404, detail="Team not found")
    if team.name is not None:
        db_team.name = team.name
    if team.points is not None:
        db_team.points = team.points
    db.commit()
    db.refresh(db_team)
    return {"id": db_team.id, "name": db_team.name, "points": db_team.points, "token": db_team.token}


# ============================================================
# Competitions API
# ============================================================

@app.post("/api/competitions/")
async def create_competition(payload: CompetitionCreate, db: Session = Depends(get_db)):
    comp = Competition(name=payload.name)
    db.add(comp)
    db.commit()
    db.refresh(comp)
    return {"id": comp.id, "name": comp.name, "status": comp.status, "round_index": comp.round_index, "round_title": comp.round_title}


@app.get("/api/competitions/")
async def list_competitions(db: Session = Depends(get_db)):
    comps = db.query(Competition).order_by(Competition.created_at.desc()).all()
    return [{"id": c.id, "name": c.name, "status": c.status, "round_index": c.round_index, "round_title": c.round_title} for c in comps]


@app.put("/api/competitions/{competition_id}")
async def update_competition(competition_id: str, payload: Dict[str, Any], db: Session = Depends(get_db)):
    comp = db.query(Competition).filter(Competition.id == competition_id).first()
    if not comp:
        raise HTTPException(status_code=404, detail="Competition not found")
    for field in ["name", "status", "round_index", "round_title"]:
        if field in payload and payload[field] is not None:
            setattr(comp, field, payload[field])
    if payload.get("status") == "finished":
        comp.finished_at = datetime.utcnow()
    db.commit()
    db.refresh(comp)
    return {"id": comp.id, "name": comp.name, "status": comp.status, "round_index": comp.round_index, "round_title": comp.round_title}


# ============================================================
# Questions API
# ============================================================

@app.post("/api/questions/")
async def create_question(payload: QuestionCreate, db: Session = Depends(get_db)):
    q = Question(
        round=payload.round, category=payload.category, question=payload.question, answer=payload.answer,
        clues=payload.clues, points=payload.points, image=payload.image, group=payload.group
    )
    db.add(q)
    db.commit()
    db.refresh(q)
    return {"id": q.id, "round": q.round, "category": q.category, "question": q.question, "answer": q.answer, "clues": q.clues, "points": q.points, "image": q.image, "group": q.group, "used": q.used}


@app.get("/api/questions/")
async def list_questions(db: Session = Depends(get_db)):
    qs = db.query(Question).order_by(Question.created_at.desc()).all()
    return [{"id": q.id, "round": q.round, "category": q.category, "question": q.question, "answer": q.answer, "clues": q.clues, "points": q.points, "image": q.image, "group": q.group, "used": q.used} for q in qs]


@app.put("/api/questions/{question_id}")
async def update_question(question_id: str, payload: QuestionUpdate, db: Session = Depends(get_db)):
    q = db.query(Question).filter(Question.id == question_id).first()
    if not q:
        raise HTTPException(status_code=404, detail="Question not found")
    for field, value in payload.dict(exclude_unset=True).items():
        setattr(q, field, value)
    db.commit()
    db.refresh(q)
    return {"id": q.id, "round": q.round, "category": q.category, "question": q.question, "answer": q.answer, "clues": q.clues, "points": q.points, "image": q.image, "group": q.group, "used": q.used}


# ============================================================
# Logs API
# ============================================================

@app.post("/api/log/")
async def create_log(payload: LogEntryCreate, db: Session = Depends(get_db)):
    entry = LogEntry(
        competition_id=payload.competition_id or "",
        team_id=payload.team_id or "",
        action=payload.action,
        details=payload.details or {},
        points=payload.points,
    )
    db.add(entry)
    db.commit()
    db.refresh(entry)
    return {"id": entry.id, "action": entry.action, "team_id": entry.team_id, "points": entry.points, "created_at": entry.created_at.isoformat()}


@app.get("/api/log/")
async def list_logs(db: Session = Depends(get_db)):
    logs = db.query(LogEntry).order_by(LogEntry.created_at.desc()).limit(500).all()
    return [{"id": l.id, "competition_id": l.competition_id, "team_id": l.team_id, "action": l.action, "details": l.details, "points": l.points, "created_at": l.created_at.isoformat()} for l in logs]


# ============================================================
# Settings API
# ============================================================

@app.get("/api/settings/")
async def get_settings(db: Session = Depends(get_db)):
    settings = db.query(Setting).all()
    return {s.key: s.value for s in settings}


@app.put("/api/settings/")
async def update_settings(payload: SettingsUpdate, db: Session = Depends(get_db)):
    for key, value in payload.dict(exclude_unset=True).items():
        str_value = str(value) if value is not None else ""
        row = db.query(Setting).filter(Setting.key == key).first()
        if row:
            row.value = str_value
            row.updated_at = datetime.utcnow()
        else:
            db.add(Setting(key=key, value=str_value))
    db.commit()
    return {"message": "Settings updated successfully"}


# ============================================================
# Public audience poll (vote du public) - éphémère, en mémoire
# ============================================================

public_polls: Dict[str, dict] = {}


class PollUpdate(BaseModel):
    room: str = Field(..., min_length=1, max_length=80)
    host_key: str = Field(..., min_length=16, max_length=200)
    teams: List[Dict[str, str]] = Field(default_factory=list)
    open: bool = True


class VoteIn(BaseModel):
    room: str = Field(..., min_length=1, max_length=80)
    team_id: str = Field(..., min_length=1, max_length=80)


def _poll_clean(room: str):
    p = public_polls.get(room)
    if p and time.time() - p["updated"] > ROOM_TTL_SEC:
        public_polls.pop(room, None)
        return None
    return p


def _poll_out(room: str, p: dict) -> dict:
    return {"room": room, "open": p["open"], "teams": p["teams"], "votes": p["votes"],
            "total": sum(p["votes"].values())}


@app.post("/api/public/poll")
async def public_poll_update(payload: PollUpdate):
    """Ouvre / ferme le vote du public. Réservé à l'animateur de la salle (clé de salle)."""
    meta = ws_manager.meta.get(payload.room)
    if not meta or not meta.hk or not _eq(payload.host_key, meta.hk):
        raise HTTPException(status_code=403, detail="Host not authorized")
    p = _poll_clean(payload.room) or {"votes": {}, "teams": [], "open": False, "updated": time.time()}
    p["teams"] = [{"id": str(t.get("id"))[:80], "name": str(t.get("name"))[:100]}
                  for t in payload.teams if isinstance(t, dict) and t.get("id")]
    p["open"] = bool(payload.open)
    p["updated"] = time.time()
    public_polls[payload.room] = p
    return _poll_out(payload.room, p)


@app.get("/api/public/poll/{room}")
async def public_poll_get(room: str):
    p = _poll_clean(room)
    if not p:
        return {"room": room, "open": False, "teams": [], "votes": {}, "total": 0}
    return _poll_out(room, p)


@app.post("/api/public/vote")
async def public_vote(v: VoteIn):
    p = _poll_clean(v.room)
    if not p or not p["open"]:
        raise HTTPException(status_code=409, detail="Poll closed")
    if v.team_id not in {t["id"] for t in p["teams"]}:
        raise HTTPException(status_code=404, detail="Unknown team")
    p["votes"][v.team_id] = p["votes"].get(v.team_id, 0) + 1
    p["updated"] = time.time()
    return {"ok": True, "votes": p["votes"]}


# ============================================================
# WebSocket Endpoint (room/role protocol used by frontend)
# ============================================================

@app.websocket("/ws/{room}/{role}")
async def websocket_room_role(websocket: WebSocket, room: str, role: str, team_id: str = "", token: str = "", hk: str = ""):
    role = (role or "").lower().strip()
    await websocket.accept()

    async def refuse(denied: bool):
        if denied:
            await ws_manager._safe_send(websocket, {"type": "denied"})
        try:
            await websocket.close(code=1008)
        except Exception:
            pass

    if role not in {"host", "display", "team"} or not ROOM_RE.match(room or ""):
        await refuse(False)
        return

    ws_manager.purge()
    meta = ws_manager.get_meta(room)

    if len(ws_manager.rooms.get(room, [])) >= MAX_ROOM_CLIENTS:
        await refuse(False)
        return

    if role == "host":
        # Le premier animateur qui se connecte « réserve » la salle avec sa clé ; les suivants doivent la présenter.
        if len(hk or "") < 16:
            await refuse(True)
            return
        if not meta.hk:
            meta.hk = hk
        elif not _eq(meta.hk, hk):
            await refuse(True)
            return
    elif role == "team":
        if not meta.tokens:
            await refuse(False)  # l'animateur n'est pas encore connecté : la tablette réessaiera
            return
        expected = meta.tokens.get(team_id)
        if not team_id or expected is None or not _eq(expected, token):
            await refuse(True)
            return

    client = await ws_manager.connect(room, role, websocket, team_id=team_id, token=token)
    await ws_manager.notify_presence(room)

    try:
        while True:
            raw = await websocket.receive_text()
            if len(raw) > (MAX_HOST_MSG if role == "host" else MAX_TEAM_MSG):
                continue
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            if not isinstance(msg, dict):
                continue

            mtype = msg.get("type")
            meta.last = time.monotonic()

            if mtype == "ping":
                await ws_manager._safe_send(websocket, {"type": "pong", "t": msg.get("t")})
                continue

            if role == "host":
                if mtype == "state":
                    reg = msg.pop("reg", None)  # jetons d'équipes : jamais rediffusés
                    if isinstance(reg, list):
                        meta.tokens = {
                            str(r.get("id")): str(r.get("token"))
                            for r in reg
                            if isinstance(r, dict) and r.get("id") and r.get("token")
                        }
                    buzz = (msg.get("ps") or {}).get("buzz") or {}
                    is_open = bool(buzz.get("open"))
                    oid = buzz.get("openId")
                    if is_open and (not meta.was_open or oid != meta.open_id):
                        meta.open_id = oid
                        meta.open_ts = time.monotonic()
                        meta.buzzed = set()
                    meta.was_open = is_open
                    await ws_manager.broadcast_to_room(room, msg, exclude_ws=websocket)
                elif mtype in ("buzz_open", "buzz_reset"):
                    meta.buzzed = set()
                    if mtype == "buzz_open":
                        meta.open_ts = time.monotonic()
                    await ws_manager.broadcast_to_room(room, msg, exclude_ws=websocket)
                # autres messages de l'animateur : ignorés

            elif role == "team":
                if mtype == "hello":
                    await ws_manager._safe_send(websocket, {"type": "hello_ack", "accepted": True, "team_id": team_id})
                elif mtype == "buzz":
                    oid = msg.get("open_id", msg.get("openId"))
                    if meta.open_id is not None and oid is not None and oid != meta.open_id:
                        continue  # appui d'une ouverture précédente
                    if team_id in meta.buzzed:
                        continue  # un seul appui par équipe et par ouverture
                    meta.buzzed.add(team_id)
                    try:
                        rt = int(float(msg.get("rt", 0)))
                    except Exception:
                        rt = 0
                    rt = max(0, min(rt, 60000))
                    try:
                        crtt = int(float(msg.get("rtt", -1)))
                    except Exception:
                        crtt = -1
                    crtt = crtt if 0 <= crtt <= 5000 else None
                    if crtt is not None:
                        prev = meta.rtts.get(team_id)
                        meta.rtts[team_id] = crtt if prev is None else int(prev * 0.6 + crtt * 0.4)
                    elapsed = int((time.monotonic() - meta.open_ts) * 1000) if meta.open_ts else None
                    suspect = False
                    if elapsed is not None and rt > elapsed + RT_SLACK_MS:
                        rt, suspect = elapsed, True   # impossible : plus long que le temps écoulé côté serveur
                    if rt < MIN_RT_MS:
                        rt, suspect = MIN_RT_MS, True  # impossible pour un humain
                    await ws_manager.send_to_role(room, "host", {
                        "type": "buzz",
                        "team_id": team_id,  # identité issue du jeton, jamais du message
                        "rt": rt,
                        "rtt": crtt,
                        "open_id": oid,
                        "server_elapsed_ms": elapsed,
                        "suspect": suspect,
                        "ts": datetime.utcnow().isoformat(),
                    })
                elif mtype == "latency":
                    try:
                        rtt = int(float(msg.get("rtt", -1)))
                    except Exception:
                        rtt = -1
                    if 0 <= rtt <= 5000:
                        prev = meta.rtts.get(team_id)
                        meta.rtts[team_id] = rtt if prev is None else int(prev * 0.6 + rtt * 0.4)
                        await ws_manager.send_to_role(room, "host", {"type": "latency", "team_id": team_id, "rtt": meta.rtts[team_id]})
                elif mtype == "pong":
                    pass
                elif mtype == "react":
                    em = str(msg.get("emoji") or "")[:8]
                    if em in ("👍", "😮", "😅", "🔥", "❤️", "😂"):
                        await ws_manager.send_to_role(room, "host", {"type": "react", "team_id": team_id, "emoji": em})

            # role == "display" : récepteur passif

    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        ws_manager.disconnect(room, websocket)
        await ws_manager.notify_presence(room)


# Backward-compat endpoint (older prototype)
@app.websocket("/ws/{team_id}")
async def websocket_legacy(websocket: WebSocket, team_id: str):
    await websocket.accept()
    try:
        await websocket.send_json({"type": "error", "message": "Use /ws/{room}/{role} endpoint"})
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    except Exception:
        try:
            await websocket.close()
        except Exception:
            pass


@app.get("/{name}")
async def static_file(name: str):
    if name not in STATIC_FILES:
        raise HTTPException(status_code=404, detail="Not found")
    path = os.path.join(ROOT, name)
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(path)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
