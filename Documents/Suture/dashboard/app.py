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
import json
import re
import threading
import time
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

import serial
import serial.tools.list_ports
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

THRESHOLD_LOW = 100
THRESHOLD_HIGH = 200
MAX_HISTORY = 900

LINE_PATTERN = re.compile(
    r"Pressure:\s*(\d+)\s*\|\s*(?:Stable:\s*(\d+)\s*\|\s*)?Status:\s*(.+)",
    re.IGNORECASE,
)

STATIC_DIR = Path(__file__).parent / "static"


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


def classify_pressure(pressure: int) -> str:
    if pressure < THRESHOLD_LOW:
        return "low"
    if pressure <= THRESHOLD_HIGH:
        return "good"
    return "high"


def status_label(zone: str) -> str:
    return {"low": "Too Low", "good": "Good", "high": "Too High"}[zone]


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

    def attach_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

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
            "zone": zone,
            "label": status_label(zone),
            "timestamp": ts,
            "threshold_low": THRESHOLD_LOW,
            "threshold_high": THRESHOLD_HIGH,
            "stats": stats,
            "connected": self.serial_connected,
            "port": self.serial_port_name,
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
                "threshold_low": THRESHOLD_LOW,
                "threshold_high": THRESHOLD_HIGH,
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
        zone = classify_pressure(stable_pressure)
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
        stable = int(match.group(2)) if match.group(2) else live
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


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    await bridge.register(websocket)
    try:
        while True:
            message = await websocket.receive_text()
            if message == "reset":
                bridge.reset_session()
                await websocket.send_json({"type": "reset_ack"})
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
