import os
import json
import uuid
import hashlib
import secrets
from datetime import datetime, timezone
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, HTTPException, Header, Request, Query
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import (
    create_engine, Column, String, Float, Integer, Boolean, DateTime, Text
)
from sqlalchemy.orm import declarative_base, sessionmaker, Session


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./data/yantrakavach.db")
DEVICE_ID = os.getenv("DEVICE_ID", "YK-ESP32-001")
MACHINE_ID = os.getenv("MACHINE_ID", "01")
DEVICE_LABEL = os.getenv("DEVICE_LABEL", "Yantra Kavach ESP32 Sensor")

# Use the same value in the ESP32 firmware's DEVICE_KEY constant.
# Change this before using the system beyond local/demo testing.
DEVICE_API_KEY = os.getenv("DEVICE_API_KEY", "8264917352046819")

CORS_ORIGINS = os.getenv(
    "CORS_ORIGINS",
    "http://localhost:5173,http://127.0.0.1:5173"
).split(",")

os.makedirs("data", exist_ok=True)
engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {},
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
Base = declarative_base()


def now_utc():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def new_id():
    return str(uuid.uuid4())


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Database schema
# ---------------------------------------------------------------------------
class Machine(Base):
    __tablename__ = "machines"

    id = Column(String, primary_key=True)
    name = Column(String, nullable=False)
    type = Column(String, default="Industrial Machine")
    location = Column(String, default="Plant Floor")
    status = Column(String, default="healthy")
    health = Column(Float, default=100)
    temperature = Column(Float, default=0)
    vibration = Column(Float, default=0)
    current = Column(Float, default=0)
    voltage = Column(Float, default=0)
    sound = Column(Float, default=0)
    rpm = Column(Float, default=0)
    power = Column(Float, default=0)
    readings_json = Column(Text, default="{}")
    target_json = Column(Text, default="{}")
    updated_at = Column(DateTime, default=now_utc)


class Sensor(Base):
    __tablename__ = "sensors"

    id = Column(String, primary_key=True)
    machine_id = Column(String, index=True, nullable=False)
    name = Column(String)
    parameter = Column(String)
    unit = Column(String)
    state = Column(String, default="offline")
    value = Column(Float, default=0)


class Alert(Base):
    __tablename__ = "alerts"

    id = Column(String, primary_key=True)
    machine_id = Column(String, index=True)
    title = Column(String)
    message = Column(Text)
    severity = Column(String, default="warning")
    status = Column(String, default="open")
    assigned_to = Column(String, nullable=True)
    created_at = Column(DateTime, default=now_utc)
    acknowledged_at = Column(DateTime, nullable=True)


class Maintenance(Base):
    __tablename__ = "maintenance"

    id = Column(String, primary_key=True)
    machine_id = Column(String, index=True)
    title = Column(String)
    description = Column(Text, default="")
    priority = Column(String, default="medium")
    status = Column(String, default="scheduled")
    assigned_to = Column(String, default="")
    due_date = Column(String, default="")


class Threshold(Base):
    __tablename__ = "thresholds"

    parameter = Column(String, primary_key=True)
    warn = Column(Float)
    crit = Column(Float)
    unit = Column(String, default="")


class Device(Base):
    __tablename__ = "devices"

    id = Column(String, primary_key=True)
    device_id = Column(String, unique=True, index=True, nullable=False)
    machine_id = Column(String, index=True, nullable=False)
    label = Column(String, default="")
    key_hash = Column(String, nullable=False)
    last_seen = Column(DateTime, nullable=True)
    active = Column(Boolean, default=True)


class IngestLog(Base):
    __tablename__ = "ingest_logs"

    seq = Column(Integer, primary_key=True, autoincrement=True)
    received_at = Column(DateTime, default=now_utc)
    device_id = Column(String, default="")
    machine_id = Column(String, default="")
    ok = Column(Boolean, default=False)
    status = Column(Integer)
    message = Column(String)
    raw = Column(Text)


Base.metadata.create_all(bind=engine)


# ---------------------------------------------------------------------------
# Startup seed: create machine and ESP32 device automatically
# ---------------------------------------------------------------------------
def seed_database():
    db = SessionLocal()
    try:
        machine = db.get(Machine, MACHINE_ID)
        if machine is None:
            machine = Machine(
                id=MACHINE_ID,
                name=f"Yantra Kavach Machine {MACHINE_ID}",
                type="Motor",
                location="Production Floor",
                status="healthy",
                health=100,
                readings_json="{}",
                target_json="{}",
            )
            db.add(machine)
            db.flush()

        # Ensure a baseline sensor row exists for each dashboard parameter.
        sensor_units = {
            "temperature": "°C",
            "vibration": "mm/s (confirm/calibrate sensor unit)",
            "current": "A",
            "voltage": "V",
            "sound": "dB",
        }
        for parameter, unit in sensor_units.items():
            exists = db.query(Sensor).filter_by(
                machine_id=MACHINE_ID, parameter=parameter
            ).first()
            if not exists:
                db.add(Sensor(
                    id=new_id(),
                    machine_id=MACHINE_ID,
                    name=parameter.title(),
                    parameter=parameter,
                    unit=unit,
                    state="offline",
                    value=0,
                ))

        # Automatically register the ESP32. No manual /api/devices call needed.
        device = db.query(Device).filter_by(device_id=DEVICE_ID).first()
        if device is None:
            device = Device(
                id=new_id(),
                device_id=DEVICE_ID,
                machine_id=MACHINE_ID,
                label=DEVICE_LABEL,
                key_hash=hash_key(DEVICE_API_KEY),
                active=True,
            )
            db.add(device)
        else:
            # Keep the configured device linked to the configured machine/key.
            device.machine_id = MACHINE_ID
            device.label = DEVICE_LABEL
            device.key_hash = hash_key(DEVICE_API_KEY)
            device.active = True

        if not db.query(Threshold).first():
            defaults = [
                ("temperature", 70, 85, "°C"),
                ("vibration", 4.5, 7, "mm/s"),
                ("current", 12, 16, "A"),
                ("voltage", 10, 15, "% deviation"),
                ("sound", 85, 100, "dB"),
            ]
            for parameter, warn, crit, unit in defaults:
                db.add(Threshold(
                    parameter=parameter, warn=warn, crit=crit, unit=unit
                ))

        db.commit()
    finally:
        db.close()


def machine_dict(machine: Machine):
    result = {
        column.name: getattr(machine, column.name)
        for column in machine.__table__.columns
        if column.name not in ("readings_json", "target_json")
    }
    result["readings"] = json.loads(machine.readings_json or "{}")
    result["targets"] = json.loads(machine.target_json or "{}")
    return result


def get_device_session(db: Session, api_key: Optional[str]):
    digest = hash_key(api_key or "")
    device = db.query(Device).filter_by(
        key_hash=digest, active=True
    ).first()
    return device


# ---------------------------------------------------------------------------
# Application
# ---------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    seed_database()
    yield


app = FastAPI(
    title="Yantra Kavach API",
    description="JWT-free backend. ESP32 ingestion is protected by X-Device-Key.",
    version="2.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in CORS_ORIGINS if origin.strip()],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


def db_session():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Basic endpoints
# ---------------------------------------------------------------------------
@app.get("/")
def root():
    return {
        "service": "Yantra Kavach API",
        "status": "running",
        "authentication": "JWT login removed",
        "docs": "/docs",
    }


@app.get("/health")
def health():
    return {"status": "healthy"}


@app.get("/api/config")
def public_config():
    return {
        "deviceId": DEVICE_ID,
        "machineId": MACHINE_ID,
        "deviceRegisteredAutomatically": True,
        "jwtEnabled": False,
    }


# ---------------------------------------------------------------------------
# Machines and sensors
# ---------------------------------------------------------------------------
@app.get("/api/machines")
def list_machines(db: Session = __import__("fastapi").Depends(db_session)):
    return [machine_dict(machine) for machine in db.query(Machine).all()]


@app.get("/api/machines/{machine_id}")
def get_machine(machine_id: str, db: Session = __import__("fastapi").Depends(db_session)):
    machine = db.get(Machine, machine_id)
    if not machine:
        raise HTTPException(404, "Machine not found")
    return machine_dict(machine)


@app.get("/api/sensors")
def list_sensors(db: Session = __import__("fastapi").Depends(db_session)):
    return [
        {column.name: getattr(sensor, column.name) for column in sensor.__table__.columns}
        for sensor in db.query(Sensor).all()
    ]


# ---------------------------------------------------------------------------
# Alerts
# ---------------------------------------------------------------------------
@app.get("/api/alerts")
def list_alerts(db: Session = __import__("fastapi").Depends(db_session)):
    rows = db.query(Alert).order_by(Alert.created_at.desc()).all()
    return [
        {column.name: getattr(row, column.name) for column in row.__table__.columns}
        for row in rows
    ]


@app.post("/api/alerts/{alert_id}/acknowledge")
def acknowledge_alert(alert_id: str, db: Session = __import__("fastapi").Depends(db_session)):
    alert = db.get(Alert, alert_id)
    if not alert:
        raise HTTPException(404, "Alert not found")
    alert.status = "acknowledged"
    alert.acknowledged_at = now_utc()
    db.commit()
    return {"success": True}


@app.post("/api/alerts/{alert_id}/resolve")
def resolve_alert(alert_id: str, db: Session = __import__("fastapi").Depends(db_session)):
    alert = db.get(Alert, alert_id)
    if not alert:
        raise HTTPException(404, "Alert not found")
    alert.status = "resolved"
    db.commit()
    return {"success": True}


@app.post("/api/alerts/{alert_id}/assign")
def assign_alert(alert_id: str, body: dict, db: Session = __import__("fastapi").Depends(db_session)):
    alert = db.get(Alert, alert_id)
    if not alert:
        raise HTTPException(404, "Alert not found")
    alert.assigned_to = body.get("assignedTo") or body.get("assigned_to") or ""
    db.commit()
    return {"success": True}


# ---------------------------------------------------------------------------
# Maintenance
# ---------------------------------------------------------------------------
@app.get("/api/maintenance")
def list_maintenance(db: Session = __import__("fastapi").Depends(db_session)):
    rows = db.query(Maintenance).all()
    return [
        {column.name: getattr(row, column.name) for column in row.__table__.columns}
        for row in rows
    ]


@app.post("/api/maintenance")
def create_maintenance(body: dict, db: Session = __import__("fastapi").Depends(db_session)):
    machine_id = body.get("machineId") or body.get("machine_id")
    if not machine_id or not db.get(Machine, str(machine_id)):
        raise HTTPException(404, "Machine not found")
    item = Maintenance(
        id=new_id(),
        machine_id=str(machine_id),
        title=body.get("title", "Maintenance task"),
        description=body.get("description", ""),
        priority=body.get("priority", "medium"),
        status="scheduled",
        assigned_to=body.get("assignedTo", ""),
        due_date=body.get("dueDate", ""),
    )
    db.add(item)
    db.commit()
    return {"id": item.id, "machineId": item.machine_id, "title": item.title}


# ---------------------------------------------------------------------------
# Thresholds
# ---------------------------------------------------------------------------
@app.get("/api/settings/thresholds")
def get_thresholds(db: Session = __import__("fastapi").Depends(db_session)):
    return {
        row.parameter: {"warn": row.warn, "crit": row.crit, "unit": row.unit}
        for row in db.query(Threshold).all()
    }


@app.put("/api/settings/thresholds")
def update_thresholds(body: dict, db: Session = __import__("fastapi").Depends(db_session)):
    for parameter, values in body.items():
        row = db.get(Threshold, parameter)
        if row:
            row.warn = float(values.get("warn", row.warn))
            row.crit = float(values.get("crit", row.crit))
            if "unit" in values:
                row.unit = str(values["unit"])
        else:
            db.add(Threshold(
                parameter=parameter,
                warn=float(values["warn"]),
                crit=float(values["crit"]),
                unit=values.get("unit", ""),
            ))
    db.commit()
    return get_thresholds(db)


# ---------------------------------------------------------------------------
# Simple rule-based machine health/prediction endpoint
# ---------------------------------------------------------------------------
@app.get("/api/predictions")
def predictions(db: Session = __import__("fastapi").Depends(db_session)):
    output = []
    for machine in db.query(Machine).all():
        reasons = []
        score = 100.0
        for parameter in ("temperature", "vibration", "current", "sound"):
            value = float(getattr(machine, parameter) or 0)
            threshold = db.get(Threshold, parameter)
            if threshold and value >= threshold.warn:
                reasons.append(parameter)
                score -= min(30, (value - threshold.warn + 1) * 3)
        score = max(0, round(score))
        output.append({
            "machineId": machine.id,
            "machineName": machine.name,
            "healthScore": score,
            "status": "critical" if score < 50 else "warning" if score < 75 else "healthy",
            "reasons": reasons,
            "what": "Potential equipment degradation" if reasons else "No significant risk detected",
            "where": machine.location,
            "why": ", ".join(reasons) if reasons else "All monitored parameters within limits",
            "impact": "Unplanned downtime risk" if reasons else "Normal operation",
            "action": "Inspect machine and schedule maintenance" if reasons else "Continue routine monitoring",
        })
    return output


@app.get("/api/analytics")
def analytics(db: Session = __import__("fastapi").Depends(db_session), range: str = "7D"):
    machines = db.query(Machine).all()
    return {
        "range": range,
        "totalMachines": len(machines),
        "healthy": sum((machine.health or 0) >= 75 for machine in machines),
        "warning": sum(50 <= (machine.health or 0) < 75 for machine in machines),
        "critical": sum((machine.health or 0) < 50 for machine in machines),
        "averageHealth": round(
            sum(machine.health or 0 for machine in machines) / len(machines), 1
        ) if machines else 0,
        "series": [],
        "oee": 0,
        "mtbf": 0,
        "mttr": 0,
        "energy": 0,
    }


# ---------------------------------------------------------------------------
# Device information (read-only; device is auto-registered at startup)
# ---------------------------------------------------------------------------
@app.get("/api/devices")
def list_devices(db: Session = __import__("fastapi").Depends(db_session)):
    rows = db.query(Device).filter_by(active=True).all()
    return [{
        "id": row.id,
        "deviceId": row.device_id,
        "machineId": row.machine_id,
        "label": row.label,
        "online": bool(
            row.last_seen and (now_utc() - row.last_seen).total_seconds() < 60
        ),
        "lastSeen": row.last_seen.isoformat() if row.last_seen else None,
    } for row in rows]


@app.get("/api/ingest/log")
def get_ingest_logs(
    after: int = 0,
    limit: int = Query(default=100, ge=1, le=300),
    db: Session = __import__("fastapi").Depends(db_session),
):
    rows = (
        db.query(IngestLog)
        .filter(IngestLog.seq > after)
        .order_by(IngestLog.seq)
        .limit(limit)
        .all()
    )
    return {
        "latestSeq": db.query(IngestLog).count(),
        "totalAccepted": db.query(IngestLog).filter_by(ok=True).count(),
        "totalRejected": db.query(IngestLog).filter_by(ok=False).count(),
        "entries": [{
            "seq": row.seq,
            "receivedAt": row.received_at.isoformat() if row.received_at else None,
            "deviceId": row.device_id,
            "machineId": row.machine_id,
            "ok": row.ok,
            "status": row.status,
            "message": row.message,
            "raw": json.loads(row.raw or "{}"),
        } for row in rows],
    }


# ---------------------------------------------------------------------------
# ESP32 telemetry ingestion
# ---------------------------------------------------------------------------
@app.post("/api/ingest/readings")
async def ingest_readings(
    request: Request,
    x_device_key: Optional[str] = Header(default=None, alias="X-Device-Key"),
    db: Session = __import__("fastapi").Depends(db_session),
):
    try:
        payload = await request.json()
        if not isinstance(payload, dict):
            raise ValueError("JSON body must be an object")
    except Exception:
        raise HTTPException(400, "Invalid JSON body")

    device = get_device_session(db, x_device_key)
    if not device:
        db.add(IngestLog(
            device_id="",
            machine_id="",
            ok=False,
            status=401,
            message="Invalid or missing device key",
            raw=json.dumps(payload),
        ))
        db.commit()
        raise HTTPException(401, "Invalid or missing device key")

    machine = db.get(Machine, device.machine_id)
    if not machine:
        raise HTTPException(404, "Machine assigned to device was not found")

    # Preserve every incoming ESP32 field in readings_json.
    readings = json.loads(machine.readings_json or "{}")
    readings.update(payload)
    readings["device_id"] = device.device_id
    readings["last_received_at"] = now_utc().isoformat() + "Z"

    # Only map fields with known units to dashboard values.
    aliases = {
        "temperature_c": "temperature",
        "vibration_rms": "vibration",
        "current_a": "current",
        "voltage_v": "voltage",
        "sound_level": "sound",
    }
    for incoming, target in aliases.items():
        value = payload.get(incoming)
        if value is not None:
            try:
                numeric_value = float(value)
            except (TypeError, ValueError):
                raise HTTPException(422, f"{incoming} must be numeric")
            setattr(machine, target, numeric_value)
            sensor = db.query(Sensor).filter_by(
                machine_id=machine.id, parameter=target
            ).first()
            if sensor:
                sensor.value = numeric_value
                sensor.state = "online"

    # Backward-compatible calibrated fields.
    for target in ("vibration", "current", "voltage", "sound"):
        value = payload.get(target)
        if value is not None:
            try:
                numeric_value = float(value)
            except (TypeError, ValueError):
                raise HTTPException(422, f"{target} must be numeric")
            setattr(machine, target, numeric_value)
            sensor = db.query(Sensor).filter_by(
                machine_id=machine.id, parameter=target
            ).first()
            if sensor:
                sensor.value = numeric_value
                sensor.state = "online"

    if payload.get("power_w") is not None:
        machine.power = float(payload["power_w"])
    elif payload.get("power") is not None:
        machine.power = float(payload["power"])
    if payload.get("rpm") is not None:
        machine.rpm = float(payload["rpm"])

    machine.readings_json = json.dumps(readings)
    machine.updated_at = now_utc()
    device.last_seen = now_utc()

    db.add(IngestLog(
        device_id=device.device_id,
        machine_id=machine.id,
        ok=True,
        status=200,
        message="Accepted",
        raw=json.dumps(payload),
    ))
    db.commit()

    return {
        "accepted": True,
        "deviceId": device.device_id,
        "machineId": machine.id,
        "storedFields": list(payload.keys()),
    }


# ---------------------------------------------------------------------------
# Local run
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host="0.0.0.0", port=int(os.getenv("PORT", "8000")), reload=True)
