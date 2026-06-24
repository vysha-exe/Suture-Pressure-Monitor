"""
Suture pressure dashboard — reads Arduino serial output and streams live data to the browser.

Usage:
  pip install -r requirements.txt
  python dashboard/app.py --port COM3

Open http://127.0.0.1:8000 in your browser.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import re
import threading
import time
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import serial
import serial.tools.list_ports
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from body_parts import (
    BASELINE_DURATION_S,
    DEFAULT_BODY_PART_ID,
    PRESSURE_MAX,
    all_body_parts_payload,
    baseline_max_for_thresholds,
    body_part_payload,
    classify_pressure,
    get_body_part,
    pressure_to_newtons,
    thresholds_for_body_part,
)

MAX_HISTORY = 900

LINE_PATTERN = re.compile(
    r"Pressure:\s*(\d+)\s*\|\s*Stable:\s*(\d+)\s*\|\s*Status:\s*(.+)",
    re.IGNORECASE,
)

STATIC_DIR = Path(__file__).parent / "static"
DATA_DIR = Path(__file__).parent / "data" / "sutures"


@dataclass
class SessionStats:
    session_start: float = field(default_factory=time.time)
    count: int = 0
    total: int = 0
    minimum: int | None = None
    maximum: int | None = None
    low_count: int = 0
    good_count: int = 0
    high_count: int = 0

    def record(self, pressure: int, zone: str) -> None:
        self.count += 1
        self.total += pressure
        self.minimum = pressure if self.minimum is None else min(self.minimum, pressure)
        self.maximum = pressure if self.maximum is None else max(self.maximum, pressure)
        if zone == "low":
            self.low_count += 1
        elif zone == "good":
            self.good_count += 1
        else:
            self.high_count += 1

    def snapshot(self) -> dict:
        avg = round(self.total / self.count) if self.count else 0
        pct = lambda n: round(100 * n / self.count, 1) if self.count else 0.0
        return {
            "count": self.count,
            "min": self.minimum if self.minimum is not None else 0,
            "max": self.maximum if self.maximum is not None else 0,
            "avg": avg,
            "pct_low": pct(self.low_count),
            "pct_good": pct(self.good_count),
            "pct_high": pct(self.high_count),
            "session_seconds": round(time.time() - self.session_start),
        }


def status_label(zone: str) -> str:
    return {"low": "Too Low", "good": "Good", "high": "Too High"}[zone]


def in_baseline_phase(elapsed_s: float) -> bool:
    return elapsed_s < BASELINE_DURATION_S


@dataclass
class SutureSession:
    session_id: str
    start_time: float
    points: list[dict] = field(default_factory=list)
    stats: SessionStats = field(default_factory=SessionStats)
    baseline_violations: int = 0

    def elapsed(self, ts: float) -> float:
        return max(0.0, ts - self.start_time)


class SerialBridge:
    def __init__(self) -> None:
        self.clients: set[WebSocket] = set()
        self.history: deque[dict] = deque(maxlen=MAX_HISTORY)
        self.stats = SessionStats()
        self.latest_pressure: int | None = None
        self.latest_zone: str = "good"
        self.serial_connected = False
        self.serial_port_name: str | None = None
        self.last_error: str | None = None
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop = threading.Event()
        self.suture: SutureSession | None = None
        self.body_part_id = DEFAULT_BODY_PART_ID
        part = get_body_part(DEFAULT_BODY_PART_ID)
        self.threshold_low, self.threshold_high = thresholds_for_body_part(part)
        self.baseline_max_pressure = baseline_max_for_thresholds(
            self.threshold_low, self.threshold_high
        )

    def set_body_part(self, part_id: str) -> dict:
        part = get_body_part(part_id)
        with self._lock:
            self.body_part_id = part_id
            self.threshold_low, self.threshold_high = thresholds_for_body_part(part)
            self.baseline_max_pressure = baseline_max_for_thresholds(
                self.threshold_low, self.threshold_high
            )
        payload = body_part_payload(part)
        self._broadcast({"type": "body_part_changed", **payload})
        return payload

    def current_body_part_info(self) -> dict:
        return body_part_payload(get_body_part(self.body_part_id))

    def attach_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def start_suture(self) -> dict:
        with self._lock:
            session_id = datetime.now().strftime("suture_%Y%m%d_%H%M%S")
            self.suture = SutureSession(session_id=session_id, start_time=time.time())
        return {
            "session_id": session_id,
            "started_at": self.suture.start_time,
            "baseline_duration_s": BASELINE_DURATION_S,
            "baseline_max_pressure": self.baseline_max_pressure,
        }

    def end_suture(self) -> dict:
        with self._lock:
            if not self.suture:
                return {"error": "No active suture session"}
            session = self.suture
            self.suture = None

        DATA_DIR.mkdir(parents=True, exist_ok=True)
        csv_path = DATA_DIR / f"{session.session_id}.csv"
        self._write_suture_csv(csv_path, session)

        stats = session.stats.snapshot()
        return {
            "session_id": session.session_id,
            "filename": csv_path.name,
            "download_url": f"/api/suture/download/{csv_path.name}",
            "point_count": len(session.points),
            "duration_seconds": round(time.time() - session.start_time),
            "baseline_violations": session.baseline_violations,
            "stats": stats,
        }

    def _write_suture_csv(self, path: Path, session: SutureSession) -> None:
        stats = session.stats.snapshot()
        with path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["Suture session datasheet"])
            writer.writerow(["Session ID", session.session_id])
            part_info = self.current_body_part_info()
            writer.writerow(["Body part", part_info["name"]])
            writer.writerow(["Target force (N)", f"{part_info['n_min']}–{part_info['n_max']}"])
            writer.writerow(
                ["Started", datetime.fromtimestamp(session.start_time).isoformat()]
            )
            writer.writerow(["Readings", stats["count"]])
            writer.writerow(["Duration (s)", stats["session_seconds"]])
            writer.writerow(["Average pressure", stats["avg"]])
            writer.writerow(["Min pressure", stats["min"]])
            writer.writerow(["Max pressure", stats["max"]])
            writer.writerow(["% too low", stats["pct_low"]])
            writer.writerow(["% good", stats["pct_good"]])
            writer.writerow(["% too high", stats["pct_high"]])
            writer.writerow(["Baseline duration (s)", BASELINE_DURATION_S])
            writer.writerow(["Baseline max pressure", self.baseline_max_pressure])
            writer.writerow(["Baseline violations", session.baseline_violations])
            writer.writerow([])
            writer.writerow(
                [
                    "elapsed_s",
                    "timestamp",
                    "phase",
                    "pressure_live",
                    "pressure_stable",
                    "force_n",
                    "zone",
                    "status",
                    "baseline_ok",
                ]
            )
            for point in session.points:
                writer.writerow(
                    [
                        f"{point['elapsed_s']:.3f}",
                        datetime.fromtimestamp(point["timestamp"]).isoformat(),
                        point.get("phase", ""),
                        point["pressure"],
                        point["stable_pressure"],
                        pressure_to_newtons(point["stable_pressure"]),
                        point["zone"],
                        status_label(point["zone"]),
                        point.get("baseline_ok", ""),
                    ]
                )

    def reset_session(self) -> None:
        with self._lock:
            self.history.clear()
            self.stats = SessionStats()
            self.latest_pressure = None
            self.latest_zone = "good"

    def build_payload(
        self,
        live_pressure: int,
        stable_pressure: int,
        zone: str,
        ts: float | None = None,
    ) -> dict:
        ts = ts if ts is not None else time.time()
        with self._lock:
            stats = self.stats.snapshot()
            self.latest_pressure = stable_pressure
            self.latest_zone = zone
        return {
            "type": "reading",
            "pressure": live_pressure,
            "stable_pressure": stable_pressure,
            "force_newtons": pressure_to_newtons(stable_pressure),
            "zone": zone,
            "label": status_label(zone),
            "timestamp": ts,
            "threshold_low": self.threshold_low,
            "threshold_high": self.threshold_high,
            "stats": stats,
            "connected": self.serial_connected,
            "port": self.serial_port_name,
            "unit_label": "pressure",
            "body_part": self.current_body_part_info(),
        }

    async def register(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self.clients.add(websocket)
        with self._lock:
            snapshot = list(self.history)
            stats = self.stats.snapshot()
            connected = self.serial_connected
            port = self.serial_port_name
            error = self.last_error
            latest = self.latest_pressure
            zone = self.latest_zone

        part_info = self.current_body_part_info()
        await websocket.send_json(
            {
                "type": "init",
                "history": snapshot,
                "stats": stats,
                "connected": connected,
                "port": port,
                "error": error,
                "latest_pressure": latest,
                "zone": zone,
                "label": status_label(zone),
                "threshold_low": self.threshold_low,
                "threshold_high": self.threshold_high,
                "unit_label": "pressure",
                "body_parts": all_body_parts_payload(),
                "body_part": part_info,
                "pressure_max": PRESSURE_MAX,
            }
        )

    async def unregister(self, websocket: WebSocket) -> None:
        self.clients.discard(websocket)

    def _broadcast(self, payload: dict) -> None:
        if not self._loop or not self.clients:
            return

        async def _send() -> None:
            dead: list[WebSocket] = []
            for client in list(self.clients):
                try:
                    await client.send_json(payload)
                except Exception:
                    dead.append(client)
            for client in dead:
                self.clients.discard(client)

        asyncio.run_coroutine_threadsafe(_send(), self._loop)

    def ingest_reading(self, live_pressure: int, stable_pressure: int) -> None:
        zone = classify_pressure(
            stable_pressure, self.threshold_low, self.threshold_high
        )
        ts = time.time()
        with self._lock:
            self.stats.record(stable_pressure, zone)
            point = {
                "pressure": live_pressure,
                "stable_pressure": stable_pressure,
                "timestamp": ts,
                "zone": zone,
            }
            self.history.append(point)

            if self.suture:
                elapsed_s = self.suture.elapsed(ts)
                suture_point = dict(point)
                suture_point["elapsed_s"] = elapsed_s
                baseline = in_baseline_phase(elapsed_s)
                suture_point["phase"] = "baseline" if baseline else "active"
                if baseline:
                    ok = stable_pressure <= self.baseline_max_pressure
                    suture_point["baseline_ok"] = ok
                    if not ok:
                        self.suture.baseline_violations += 1
                else:
                    self.suture.stats.record(stable_pressure, zone)
                self.suture.points.append(suture_point)

        self._broadcast(
            self.build_payload(live_pressure, stable_pressure, zone, ts)
        )

    def set_connection_state(
        self, connected: bool, port: str | None = None, error: str | None = None
    ) -> None:
        self.serial_connected = connected
        self.serial_port_name = port
        self.last_error = error
        self._broadcast(
            {
                "type": "connection",
                "connected": connected,
                "port": port,
                "error": error,
            }
        )

    def parse_line(self, line: str) -> tuple[int, int] | None:
        match = LINE_PATTERN.search(line.strip())
        if not match:
            return None
        live = int(match.group(1))
        stable = int(match.group(2))
        return live, stable

    def serial_worker(self, port: str, baud: int) -> None:
        while not self._stop.is_set():
            try:
                with serial.Serial(port, baud, timeout=1) as ser:
                    self.set_connection_state(True, port)
                    ser.reset_input_buffer()
                    while not self._stop.is_set():
                        raw = ser.readline()
                        if not raw:
                            continue
                        try:
                            line = raw.decode("utf-8", errors="ignore")
                        except Exception:
                            continue
                        parsed = self.parse_line(line)
                        if parsed is not None:
                            live, stable = parsed
                            self.ingest_reading(live, stable)
            except serial.SerialException as exc:
                self.set_connection_state(False, port, str(exc))
                if self._stop.wait(2):
                    break
            except Exception as exc:
                self.set_connection_state(False, port, str(exc))
                if self._stop.wait(2):
                    break

    def start_serial(self, port: str, baud: int) -> None:
        thread = threading.Thread(
            target=self.serial_worker, args=(port, baud), daemon=True
        )
        thread.start()

    def stop(self) -> None:
        self._stop.set()


def find_arduino_port(explicit: str | None) -> str:
    if explicit:
        return explicit

    hints = ("arduino", "ch340", "cp210", "usb serial", "usb-serial")
    for device in serial.tools.list_ports.comports():
        blob = f"{device.description} {device.manufacturer or ''}".lower()
        if any(h in blob for h in hints):
            return device.device

    ports = [p.device for p in serial.tools.list_ports.comports()]
    if not ports:
        raise SystemExit(
            "No serial ports found. Connect the Arduino and pass --port COM3 (Windows) or /dev/ttyUSB0 (Linux)."
        )
    if len(ports) == 1:
        return ports[0]
    raise SystemExit(
        "Multiple serial ports detected. Specify one explicitly, e.g. --port COM3\n"
        + "\n".join(f"  {p.device}: {p.description}" for p in serial.tools.list_ports.comports())
    )


bridge = SerialBridge()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    bridge.attach_loop(asyncio.get_running_loop())
    yield


app = FastAPI(title="Suture Pressure Dashboard", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/api/body-parts")
async def list_body_parts() -> list[dict]:
    return all_body_parts_payload()


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/suture/download/{filename}")
async def download_suture(filename: str) -> FileResponse:
    safe_name = Path(filename).name
    path = DATA_DIR / safe_name
    if not path.exists():
        from fastapi import HTTPException

        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(path, media_type="text/csv", filename=safe_name)


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    await bridge.register(websocket)
    try:
        while True:
            message = await websocket.receive_text()
            if message == "reset":
                bridge.reset_session()
                await websocket.send_json({"type": "reset_ack"})
            elif message == "start_suture":
                info = bridge.start_suture()
                await websocket.send_json({"type": "suture_started", **info})
            elif message == "end_suture":
                result = bridge.end_suture()
                await websocket.send_json({"type": "suture_saved", **result})
            elif message.startswith("set_body_part:"):
                part_id = message.split(":", 1)[1]
                try:
                    info = bridge.set_body_part(part_id)
                    await websocket.send_json({"type": "body_part_changed", **info})
                except KeyError:
                    await websocket.send_json(
                        {"type": "error", "message": f"Unknown body part: {part_id}"}
                    )
    except WebSocketDisconnect:
        await bridge.unregister(websocket)


def main() -> None:
    parser = argparse.ArgumentParser(description="Suture pressure live dashboard")
    parser.add_argument("--port", help="Serial port (e.g. COM3)")
    parser.add_argument("--baud", type=int, default=9600)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--web-port", type=int, default=8000)
    args = parser.parse_args()

    serial_port = find_arduino_port(args.port)
    print(f"Using serial port: {serial_port} @ {args.baud} baud")
    print(f"Dashboard: http://{args.host}:{args.web_port}")

    bridge.start_serial(serial_port, args.baud)

    import uvicorn

    uvicorn.run(app, host=args.host, port=args.web_port, log_level="info")


if __name__ == "__main__":
    main()
