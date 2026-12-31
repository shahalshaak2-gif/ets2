#!/usr/bin/env python3
"""
WinController - Euro Truck Simulator 2 (ETS2) Custom Edition (Wi-Fi + Bluetooth)
================================================================================
Turns your Android phone (via APK or Browser) into a landscape ETS2 Steering
Wheel, Pedals & Cab Dashboard over Wi-Fi (UDP / Web) or Bluetooth RFCOMM.

Features:
  - DirectInput Hardware ScanCode input (works with ETS2 out of the box)
  - Full Press & Hold support for Steering, Throttle, Brake, Horn & Retarder
  - Full ETS2 Cab Switchboard: Engine, Parking Brake, Blinkers, Lights, High
    Beam, Wipers, Cruise Control, Sequential Gears, Trailer, Camera, Map
  - Optional Xbox 360 Virtual Analog Mode (`pip install vgamepad`) for smooth
    analog steering + analog gas/brake pedals in ETS2
  - Ultra-low-latency Wi-Fi UDP (port 8766), Wi-Fi Web Cockpit (port 8765),
    and Native Windows Bluetooth RFCOMM (channel 4)

Run:
    python win_controller_ets2.py
    python win_controller_ets2.py --headless --port 8765 --udp-port 8766 --bt-channel 4
"""

from __future__ import annotations

import argparse
import ctypes
import json
import random
import socket
import sys
import threading
import time
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Optional

IS_WINDOWS = sys.platform == "win32"

try:
    import vgamepad as vg  # type: ignore

    HAS_VGAMEPAD = True
except Exception:
    vg = None
    HAS_VGAMEPAD = False

# ---------------------------------------------------------------------------
# Windows DirectInput Hardware ScanCodes (ETS2 Compatible)
# ---------------------------------------------------------------------------

INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008

SCAN_CODES: dict[str, tuple[int, bool]] = {
    "esc": (0x01, False),
    "1": (0x02, False),
    "2": (0x03, False),
    "3": (0x04, False),
    "q": (0x10, False),
    "w": (0x11, False),
    "e": (0x12, False),
    "r": (0x13, False),
    "t": (0x14, False),
    "p": (0x19, False),
    "lbracket": (0x1A, False),  # [ Left Blinker
    "rbracket": (0x1B, False),  # ] Right Blinker
    "enter": (0x1C, False),
    "lctrl": (0x1D, False),     # Shift Down
    "a": (0x1E, False),
    "s": (0x1F, False),
    "d": (0x20, False),
    "f": (0x21, False),         # Hazard Lights
    "h": (0x23, False),         # Horn
    "k": (0x25, False),         # High Beam
    "l": (0x26, False),         # Headlights
    "lshift": (0x2A, False),    # Shift Up
    "c": (0x2E, False),         # Cruise Control
    "b": (0x30, False),         # Engine Brake
    "n": (0x31, False),         # Air Horn
    "m": (0x32, False),         # World Map
    "space": (0x39, False),     # Parking Brake
    "f3": (0x3D, False),        # Route Advisor HUD
    # Arrow keys (extended)
    "up": (0x48, True),
    "down": (0x50, True),
    "left": (0x4B, True),
    "right": (0x4D, True),
}

# Default Euro Truck Simulator 2 PC Key Bindings
ETS2_KEYMAP: dict[str, str] = {
    "gas": "w",
    "brake": "s",
    "steer_left": "a",
    "steer_right": "d",
    "engine": "e",
    "handbrake": "space",
    "blinker_left": "lbracket",
    "blinker_right": "rbracket",
    "hazards": "f",
    "lights": "l",
    "highbeam": "k",
    "wipers": "p",
    "horn": "h",
    "airhorn": "n",
    "cruise": "c",
    "eng_brake": "b",
    "shift_up": "lshift",
    "shift_down": "lctrl",
    "trailer": "t",
    "cam_cabin": "1",
    "cam_chase": "2",
    "map": "m",
    "advisor": "f3",
    "pause": "esc",
}

if IS_WINDOWS:
    ULONG_PTR = ctypes.POINTER(ctypes.c_ulong)

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", ctypes.c_long),
            ("dy", ctypes.c_long),
            ("mouseData", ctypes.c_ulong),
            ("dwFlags", ctypes.c_ulong),
            ("time", ctypes.c_ulong),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", ctypes.c_ushort),
            ("wScan", ctypes.c_ushort),
            ("dwFlags", ctypes.c_ulong),
            ("time", ctypes.c_ulong),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", ctypes.c_ulong),
            ("wParamL", ctypes.c_ushort),
            ("wParamH", ctypes.c_ushort),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _anonymous_ = ("_union",)
        _fields_ = [("type", ctypes.c_ulong), ("_union", _INPUT_UNION)]

    _send_input = ctypes.windll.user32.SendInput
    _send_input.argtypes = (ctypes.c_uint, ctypes.POINTER(INPUT), ctypes.c_int)
    _send_input.restype = ctypes.c_uint


class Ets2InputDriver:
    """Drives Euro Truck Simulator 2 via DirectInput ScanCodes or Xbox 360 vgamepad."""

    def __init__(self, logger: Optional[Callable[[str], None]] = None) -> None:
        self._log = logger or (lambda msg: None)
        self._lock = threading.Lock()
        self.mode = "keyboard"       # "keyboard" or "xbox360"
        self.drive_scheme = "wasd"   # "wasd" or "arrows"
        self.keymap = dict(ETS2_KEYMAP)

        self._held_keys: set[str] = set()
        self._xbox_pad: Any = None
        self._steer_val: float = 0.0
        self._gas_val: float = 0.0
        self._brake_val: float = 0.0

    def set_mode(self, mode: str) -> tuple[bool, str]:
        with self._lock:
            self.release_all()
            if mode == "xbox360":
                if not HAS_VGAMEPAD:
                    return False, "vgamepad not installed (pip install vgamepad)"
                try:
                    if self._xbox_pad is None:
                        self._xbox_pad = vg.VX360Gamepad()
                    self.mode = "xbox360"
                    self._log("[Driver] Xbox 360 Analog Wheel/Pedals active")
                    return True, "Xbox 360 Analog Mode"
                except Exception as exc:
                    return False, f"ViGEmBus error: {exc}"
            self.mode = "keyboard"
            self._log("[Driver] ETS2 Keyboard (ScanCode) active")
            return True, "ETS2 Keyboard (ScanCode)"

    def set_drive_scheme(self, scheme: str) -> None:
        with self._lock:
            self.release_all()
            self.drive_scheme = "arrows" if scheme == "arrows" else "wasd"
            self._log(f"[ETS2] Drive keys: {self.drive_scheme.upper()}")

    def _send_scancode(self, key_name: str, pressed: bool) -> None:
        entry = SCAN_CODES.get(key_name.lower())
        if not entry:
            return
        scancode, extended = entry
        if not IS_WINDOWS:
            return
        flags = KEYEVENTF_SCANCODE
        if extended:
            flags |= KEYEVENTF_EXTENDEDKEY
        if not pressed:
            flags |= KEYEVENTF_KEYUP
        inp = INPUT(
            type=INPUT_KEYBOARD,
            ki=KEYBDINPUT(wVk=0, wScan=scancode, dwFlags=flags, time=0, dwExtraInfo=None),
        )
        _send_input(1, ctypes.byref(inp), ctypes.sizeof(INPUT))

    def _set_key_state(self, key_name: str, pressed: bool) -> None:
        if pressed and key_name not in self._held_keys:
            self._held_keys.add(key_name)
            self._send_scancode(key_name, True)
        elif not pressed and key_name in self._held_keys:
            self._held_keys.discard(key_name)
            self._send_scancode(key_name, False)

    def _drive_key(self, role: str) -> str:
        if self.drive_scheme == "arrows":
            return {"gas": "up", "brake": "down", "steer_left": "left", "steer_right": "right"}[role]
        return {"gas": "w", "brake": "s", "steer_left": "a", "steer_right": "d"}[role]

    def set_steering(self, value: float) -> None:
        """Steering angle in [-1.0 (full left), +1.0 (full right)]."""
        val = max(-1.0, min(1.0, float(value)))
        with self._lock:
            self._steer_val = val
            if self.mode == "xbox360" and self._xbox_pad is not None:
                self._xbox_pad.left_joystick_float(x_value_float=val, y_value_float=0.0)
                self._xbox_pad.update()
                return

            deadzone = 0.16
            self._set_key_state(self._drive_key("steer_left"), val < -deadzone)
            self._set_key_state(self._drive_key("steer_right"), val > deadzone)

    def set_pedal(self, pedal: str, value: float) -> None:
        """pedal: 'gas' or 'brake', value in [0.0, 1.0]."""
        val = max(0.0, min(1.0, float(value)))
        with self._lock:
            if pedal == "gas":
                self._gas_val = val
            else:
                self._brake_val = val

            if self.mode == "xbox360" and self._xbox_pad is not None:
                if pedal == "gas":
                    self._xbox_pad.right_trigger_float(val)
                else:
                    self._xbox_pad.left_trigger_float(val)
                self._xbox_pad.update()
                return

            self._set_key_state(self._drive_key(pedal), val > 0.1)

    def set_button(self, name: str, pressed: bool) -> bool:
        btn = name.lower().strip()
        if btn in ("gas", "brake"):
            self.set_pedal(btn, 1.0 if pressed else 0.0)
            return True

        with self._lock:
            key_name = self.keymap.get(btn)
            if not key_name:
                return False
            self._set_key_state(key_name, pressed)
            return True

    def tap_button(self, name: str) -> bool:
        btn = name.lower().strip()
        key_name = self.keymap.get(btn)
        if not key_name:
            return False
        with self._lock:
            self._send_scancode(key_name, True)
            time.sleep(0.03)
            self._send_scancode(key_name, False)
        return True

    def release_all(self) -> None:
        for k in list(self._held_keys):
            self._send_scancode(k, False)
        self._held_keys.clear()
        self._steer_val = 0.0
        self._gas_val = 0.0
        self._brake_val = 0.0
        if self._xbox_pad is not None:
            self._xbox_pad.reset()
            self._xbox_pad.update()


# ---------------------------------------------------------------------------
# Unified ETS2 Dispatcher (Wi-Fi HTTP, Wi-Fi UDP, Bluetooth RFCOMM)
# ---------------------------------------------------------------------------


class Ets2Dispatcher:
    def __init__(
        self,
        driver: Ets2InputDriver,
        pin: str = "",
        logger: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.driver = driver
        self.pin = pin.strip()
        self._log = logger or (lambda msg: None)

    def check_pin(self, supplied: str) -> bool:
        return (not self.pin) or (supplied.strip() == self.pin)

    def execute(self, payload: dict[str, Any], source: str = "Wi-Fi") -> tuple[bool, str]:
        cmd = str(payload.get("cmd", "")).lower().strip()
        if cmd == "steer":
            self.driver.set_steering(float(payload.get("value", 0.0)))
            return True, "ok"

        if cmd == "pedal":
            which = str(payload.get("which", "gas")).lower()
            if which not in ("gas", "brake"):
                return False, f"Unknown pedal: {which}"
            self.driver.set_pedal(which, float(payload.get("value", 0.0)))
            return True, "ok"

        if cmd == "btn":
            name = str(payload.get("name", ""))
            down = bool(payload.get("down", False))
            ok = self.driver.set_button(name, down)
            if ok and down:
                self._log(f"[{source}] ETS2 {name.upper()} ON")
            return ok, "ok" if ok else f"Unknown button: {name}"

        if cmd == "tap":
            name = str(payload.get("name", ""))
            ok = self.driver.tap_button(name)
            if ok:
                self._log(f"[{source}] ETS2 {name.upper()}")
            return ok, "ok" if ok else f"Unknown button: {name}"

        if cmd == "release_all":
            self.driver.release_all()
            return True, "ok"

        return False, f"Unknown command: {cmd}"


# ---------------------------------------------------------------------------
# Landscape ETS2 Steering Wheel & Truck Cab Web Dashboard (Served over Wi-Fi)
# ---------------------------------------------------------------------------

ETS2_COCKPIT_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
<title>ETS2 Truck Controller - WinController</title>
<style>
  :root {
    --bg: #0b0f17;
    --panel: #151c28;
    --panel-2: #1e293b;
    --amber: #f59e0b;
    --green: #22c55e;
    --red: #ef4444;
    --blue: #38bdf8;
    --text: #f8fafc;
    --muted: #94a3b8;
    --border: rgba(255,255,255,0.1);
  }
  * { box-sizing: border-box; user-select: none; -webkit-user-select: none; touch-action: none; }
  html, body {
    margin: 0; padding: 0; width: 100%; height: 100%; overflow: hidden;
    background: radial-gradient(circle at 50% 0%, #1c2536 0%, var(--bg) 70%);
    color: var(--text); font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  }
  .cockpit {
    display: flex; flex-direction: column; width: 100vw; height: 100dvh; padding: 8px 12px 10px; gap: 8px;
  }
  .top-strip {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 6px 12px;
  }
  .title { font-weight: 800; font-size: 14px; color: var(--amber); letter-spacing: 0.4px; }
  .hud-btns { display: flex; gap: 6px; align-items: center; }
  .pill {
    font-size: 11px; padding: 3px 9px; border-radius: 999px;
    background: rgba(34,197,94,0.18); color: var(--green); font-weight: 700;
  }
  .pill.err { background: rgba(239,68,68,0.18); color: var(--red); }
  .mini {
    padding: 5px 10px; border-radius: 8px; border: 1px solid var(--border);
    background: var(--panel-2); color: var(--text); font-size: 11px; font-weight: 700;
  }
  .mini.on { background: var(--amber); color: #111827; border-color: var(--amber); }

  .main {
    flex: 1; display: grid; grid-template-columns: 1.25fr 1.25fr 0.95fr; gap: 10px; min-height: 0;
  }
  .box {
    background: var(--panel); border: 1px solid var(--border); border-radius: 16px;
    padding: 10px; display: flex; flex-direction: column; justify-content: space-between;
  }

  /* Left Steering Zone */
  .steer-header { display: flex; justify-content: space-between; font-size: 11px; color: var(--muted); }
  .steer-track {
    position: relative; flex: 1; margin: 8px 0; border-radius: 16px;
    background: linear-gradient(90deg, rgba(245,158,11,0.14), rgba(15,23,42,0.9) 50%, rgba(245,158,11,0.14));
    border: 2px solid rgba(245,158,11,0.35);
    display: flex; align-items: center; justify-content: center;
  }
  .steer-center-line {
    position: absolute; width: 2px; height: 70%; background: rgba(255,255,255,0.18);
  }
  .steer-knob {
    position: absolute; width: 64px; height: 64px; border-radius: 50%;
    left: 50%; top: 50%; transform: translate(-50%, -50%);
    background: radial-gradient(circle at 35% 35%, #fbbf24, #b45309);
    border: 3px solid #fef3c7; display: flex; align-items: center; justify-content: center;
    font-weight: 900; font-size: 12px; color: #111827; box-shadow: 0 6px 16px rgba(0,0,0,0.5);
  }
  .blinker-row { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 6px; }

  /* Center Cab Switchboard */
  .switch-grid {
    display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px; flex: 1;
  }
  .sw {
    border-radius: 11px; border: 1px solid var(--border); background: var(--panel-2);
    color: var(--text); font-weight: 700; font-size: 11px; padding: 6px 4px;
    display: flex; flex-direction: column; align-items: center; justify-content: center; text-align: center;
  }
  .sw small { font-size: 9px; color: var(--muted); font-weight: 500; }
  .sw.active { background: var(--amber); color: #111827; transform: scale(0.96); }
  .sw.red { background: rgba(239,68,68,0.2); border-color: rgba(239,68,68,0.45); color: #fecaca; }
  .sw.green { background: rgba(34,197,94,0.2); border-color: rgba(34,197,94,0.45); color: #bbf7d0; }

  /* Right Pedals */
  .gear-row { display: grid; grid-template-columns: 1fr 1fr; gap: 6px; margin-bottom: 8px; }
  .pedals { flex: 1; display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
  .pedal {
    border-radius: 16px; border: 2px solid var(--border);
    display: flex; flex-direction: column; align-items: center; justify-content: center;
    font-weight: 900; font-size: 15px; letter-spacing: 0.6px;
  }
  .pedal small { font-size: 10px; opacity: 0.85; font-weight: 600; margin-top: 4px; }
  .pedal-brake { background: linear-gradient(180deg, #991b1b, #450a0a); border-color: #ef4444; }
  .pedal-gas { background: linear-gradient(180deg, #166534, #052e16); border-color: #22c55e; }
  .pedal.active { filter: brightness(1.35); transform: scale(0.96); }

  .pin-modal {
    position: fixed; inset: 0; background: rgba(11,15,23,0.92); z-index: 20;
    display: none; align-items: center; justify-content: center;
  }
  .pin-card {
    background: var(--panel); padding: 18px; border-radius: 16px; border: 1px solid var(--border);
    display: flex; gap: 8px;
  }
  .pin-card input {
    width: 130px; padding: 10px; border-radius: 10px; border: 1px solid var(--border);
    background: var(--bg); color: #fff; font-size: 16px; user-select: text;
  }
  .pin-card button {
    padding: 10px 16px; border-radius: 10px; border: none; background: var(--amber); color: #111827; font-weight: 800;
  }
</style>
</head>
<body>
<div class="pin-modal" id="pinModal">
  <div class="pin-card">
    <input id="pinInput" type="password" inputmode="numeric" placeholder="PC PIN">
    <button onclick="savePin()">Unlock</button>
  </div>
</div>

<div class="cockpit">
  <div class="top-strip">
    <div class="title">ETS2 TRUCK COCKPIT</div>
    <div class="hud-btns">
      <span id="status" class="pill">Wi-Fi Ready</span>
      <button id="tiltBtn" class="mini" onclick="toggleTilt()">Tilt Steer: OFF</button>
      <button class="mini" data-tap="pause">PAUSE</button>
      <button class="mini" onclick="goFull()">FULL</button>
    </div>
  </div>

  <div class="main">
    <!-- Left: Steering + Blinkers -->
    <div class="box">
      <div class="steer-header">
        <span>STEERING WHEEL</span>
        <span id="steerAngle">0%</span>
      </div>
      <div class="steer-track" id="steerTrack">
        <div class="steer-center-line"></div>
        <div class="steer-knob" id="steerKnob">STEER</div>
      </div>
      <div class="blinker-row">
        <div class="sw" data-tap="blinker_left">&#9664; Left<small>[</small></div>
        <div class="sw red" data-tap="hazards">Hazard<small>F</small></div>
        <div class="sw" data-tap="blinker_right">Right &#9654;<small>]</small></div>
      </div>
    </div>

    <!-- Center: Cab Dashboard Switches -->
    <div class="box">
      <div class="switch-grid">
        <div class="sw green" data-tap="engine">Engine<small>E</small></div>
        <div class="sw red" data-tap="handbrake">P-Brake<small>Space</small></div>
        <div class="sw" data-tap="cruise">Cruise<small>C</small></div>

        <div class="sw" data-tap="lights">Lights<small>L</small></div>
        <div class="sw" data-tap="highbeam">Hi-Beam<small>K</small></div>
        <div class="sw" data-tap="wipers">Wipers<small>P</small></div>

        <div class="sw" data-hold="horn">Horn<small>H</small></div>
        <div class="sw" data-hold="airhorn">Air Horn<small>N</small></div>
        <div class="sw" data-hold="eng_brake">Retarder<small>B</small></div>

        <div class="sw" data-tap="trailer">Trailer<small>T</small></div>
        <div class="sw" data-tap="cam_cabin">Cam 1<small>Cabin</small></div>
        <div class="sw" data-tap="cam_chase">Cam 2<small>Chase</small></div>
      </div>
    </div>

    <!-- Right: Sequential Gears + Brake / Gas Pedals -->
    <div class="box">
      <div class="gear-row">
        <div class="sw" data-tap="shift_down">Gear &minus;<small>LCtrl</small></div>
        <div class="sw" data-tap="shift_up">Gear +<small>LShift</small></div>
      </div>
      <div class="pedals">
        <div class="pedal pedal-brake" data-hold="brake">BRAKE<small>Reverse</small></div>
        <div class="pedal pedal-gas" data-hold="gas">GAS<small>Throttle</small></div>
      </div>
    </div>
  </div>
</div>

<script>
  let pin = localStorage.getItem("wc_pin") || "";
  let tiltOn = false;
  const statusEl = document.getElementById("status");
  const pinModal = document.getElementById("pinModal");

  function setStatus(ok, txt) {
    statusEl.textContent = txt;
    statusEl.className = ok ? "pill" : "pill err";
  }

  function savePin() {
    pin = document.getElementById("pinInput").value.trim();
    localStorage.setItem("wc_pin", pin);
    pinModal.style.display = "none";
    checkPing();
  }

  function goFull() {
    if (!document.fullscreenElement) document.documentElement.requestFullscreen().catch(() => {});
    else document.exitFullscreen().catch(() => {});
  }

  async function checkPing() {
    try {
      const r = await fetch("/api/ping");
      const d = await r.json();
      if (d.pin_required && !pin) pinModal.style.display = "flex";
      setStatus(true, "Wi-Fi Ready");
    } catch {
      setStatus(false, "Offline");
    }
  }

  function send(payload) {
    fetch("/api/ets2", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Pin": pin },
      body: JSON.stringify(payload),
      keepalive: true
    }).then(r => {
      if (r.status === 401) pinModal.style.display = "flex";
    }).catch(() => setStatus(false, "Offline"));
  }

  // Tap buttons (toggle cab switches)
  document.querySelectorAll("[data-tap]").forEach(el => {
    const name = el.getAttribute("data-tap");
    const fire = e => {
      e.preventDefault();
      el.classList.add("active");
      if (navigator.vibrate) navigator.vibrate(12);
      send({ cmd: "tap", name });
      setTimeout(() => el.classList.remove("active"), 130);
    };
    el.addEventListener("touchstart", fire, { passive: false });
    el.addEventListener("mousedown", fire);
  });

  // Hold buttons (gas, brake, horn, airhorn, retarder)
  document.querySelectorAll("[data-hold]").forEach(el => {
    const name = el.getAttribute("data-hold");
    const down = e => {
      e.preventDefault();
      if (!el.classList.contains("active")) {
        el.classList.add("active");
        if (navigator.vibrate) navigator.vibrate(10);
        send({ cmd: "btn", name, down: true });
      }
    };
    const up = e => {
      e.preventDefault();
      if (el.classList.contains("active")) {
        el.classList.remove("active");
        send({ cmd: "btn", name, down: false });
      }
    };
    el.addEventListener("touchstart", down, { passive: false });
    el.addEventListener("touchend", up, { passive: false });
    el.addEventListener("touchcancel", up, { passive: false });
    el.addEventListener("mousedown", down);
    el.addEventListener("mouseup", up);
    el.addEventListener("mouseleave", up);
  });

  // Steering slider (multi-touch)
  const track = document.getElementById("steerTrack");
  const knob = document.getElementById("steerKnob");
  const angleEl = document.getElementById("steerAngle");
  let steerTouchId = null;
  let lastSteer = 0;

  function applySteer(norm) {
    norm = Math.max(-1, Math.min(1, norm));
    const maxPx = track.clientWidth / 2 - 36;
    knob.style.transform = `translate(calc(-50% + ${norm * maxPx}px), -50%)`;
    angleEl.textContent = Math.round(norm * 100) + "%";
    const rounded = Math.round(norm * 20) / 20;
    if (rounded !== lastSteer) {
      lastSteer = rounded;
      send({ cmd: "steer", value: rounded });
    }
  }

  function updateSteerFromX(clientX) {
    const r = track.getBoundingClientRect();
    const maxPx = r.width / 2 - 36;
    const dx = clientX - (r.left + r.width / 2);
    applySteer(dx / maxPx);
  }

  track.addEventListener("touchstart", e => {
    e.preventDefault();
    if (steerTouchId === null && e.changedTouches.length > 0) {
      steerTouchId = e.changedTouches[0].identifier;
      updateSteerFromX(e.changedTouches[0].clientX);
    }
  }, { passive: false });

  track.addEventListener("touchmove", e => {
    e.preventDefault();
    for (const t of e.changedTouches) {
      if (t.identifier === steerTouchId) {
        updateSteerFromX(t.clientX);
        break;
      }
    }
  }, { passive: false });

  const resetSteer = e => {
    if (!e || !e.changedTouches) { steerTouchId = null; applySteer(0); return; }
    for (const t of e.changedTouches) {
      if (t.identifier === steerTouchId) { steerTouchId = null; applySteer(0); }
    }
  };
  track.addEventListener("touchend", resetSteer);
  track.addEventListener("touchcancel", resetSteer);

  // Optional Tilt-to-Steer (DeviceOrientation)
  function toggleTilt() {
    tiltOn = !tiltOn;
    const btn = document.getElementById("tiltBtn");
    btn.textContent = tiltOn ? "Tilt Steer: ON" : "Tilt Steer: OFF";
    btn.classList.toggle("on", tiltOn);
    if (!tiltOn) applySteer(0);
  }
  window.addEventListener("deviceorientation", e => {
    if (!tiltOn || steerTouchId !== null) return;
    // In landscape, beta represents steering tilt (-35 deg .. +35 deg)
    const tilt = (e.beta || 0) / 35;
    applySteer(tilt);
  });

  checkPing();
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# Wi-Fi HTTP + Low-Latency UDP Server
# ---------------------------------------------------------------------------


def get_local_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


class WifiEts2Server:
    def __init__(
        self,
        dispatcher: Ets2Dispatcher,
        http_port: int = 8765,
        udp_port: int = 8766,
        logger: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.dispatcher = dispatcher
        self.http_port = http_port
        self.udp_port = udp_port
        self._log = logger or (lambda msg: None)
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._udp_sock: Optional[socket.socket] = None
        self._udp_running = False

    def start(self) -> tuple[bool, str]:
        if self._httpd is not None:
            return True, f"http://{get_local_ip()}:{self.http_port} (UDP:{self.udp_port})"

        dispatcher = self.dispatcher

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_json(self, code: int, data: dict[str, Any]) -> None:
                body = json.dumps(data).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802
                if self.path in ("/", "/index.html"):
                    body = ETS2_COCKPIT_HTML.encode("utf-8")
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path == "/api/ping":
                    self._send_json(
                        HTTPStatus.OK,
                        {"ok": True, "app": "WinController-ETS2", "pin_required": bool(dispatcher.pin)},
                    )
                else:
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False})

            def do_POST(self) -> None:  # noqa: N802
                if self.path not in ("/api/ets2", "/api/cmd"):
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False})
                    return
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(min(length, 16384))
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except Exception:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False})
                    return
                supplied = self.headers.get("X-Pin") or str(payload.get("pin", ""))
                if not dispatcher.check_pin(supplied):
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "Invalid PIN"})
                    return
                ok, msg = dispatcher.execute(payload, source="Wi-Fi")
                self._send_json(HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST, {"ok": ok, "message": msg})

        try:
            self._httpd = ThreadingHTTPServer(("0.0.0.0", self.http_port), Handler)
            threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        except OSError as exc:
            return False, f"HTTP failed: {exc}"

        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.bind(("0.0.0.0", self.udp_port))
            sock.settimeout(1.0)
            self._udp_sock = sock
            self._udp_running = True
            threading.Thread(target=self._udp_loop, daemon=True).start()
        except OSError as exc:
            self._log(f"[Wi-Fi UDP] Bind error: {exc}")

        info = f"http://{get_local_ip()}:{self.http_port} (UDP:{self.udp_port})"
        self._log(f"[Wi-Fi] ETS2 Cockpit listening at {info}")
        return True, info

    def _udp_loop(self) -> None:
        assert self._udp_sock is not None
        while self._udp_running:
            try:
                data, _ = self._udp_sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                payload = json.loads(data.decode("utf-8"))
                if self.dispatcher.check_pin(str(payload.get("pin", ""))):
                    self.dispatcher.execute(payload, source="Wi-Fi UDP")
            except Exception:
                continue

    def stop(self) -> None:
        self._udp_running = False
        if self._udp_sock is not None:
            try:
                self._udp_sock.close()
            except OSError:
                pass
            self._udp_sock = None
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
            self._log("[Wi-Fi] Stopped")


# ---------------------------------------------------------------------------
# Bluetooth RFCOMM Server
# ---------------------------------------------------------------------------


class BluetoothEts2Server:
    def __init__(
        self,
        dispatcher: Ets2Dispatcher,
        channel: int = 4,
        logger: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.dispatcher = dispatcher
        self.channel = channel
        self._log = logger or (lambda msg: None)
        self._sock: Optional[socket.socket] = None
        self._running = False

    def start(self) -> tuple[bool, str]:
        if self._running:
            return True, f"RFCOMM Channel {self.channel}"
        if not hasattr(socket, "AF_BLUETOOTH"):
            return False, "Bluetooth sockets unavailable in this Python build"
        try:
            sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
            sock.bind((socket.BDADDR_ANY, self.channel))
            sock.listen(1)
            sock.settimeout(1.0)
        except OSError as exc:
            return False, f"Turn ON PC Bluetooth: {exc}"

        self._sock = sock
        self._running = True
        threading.Thread(target=self._accept_loop, daemon=True).start()
        info = f"RFCOMM Channel {self.channel}"
        self._log(f"[Bluetooth] Listening on {info}")
        return True, info

    def _accept_loop(self) -> None:
        assert self._sock is not None
        while self._running:
            try:
                client, addr = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            self._log(f"[Bluetooth] ETS2 Pad connected: {addr}")
            buf = ""
            try:
                while self._running:
                    chunk = client.recv(1024)
                    if not chunk:
                        break
                    buf += chunk.decode("utf-8", errors="ignore")
                    while "\n" in buf:
                        line, buf = buf.split("\n", 1)
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            self.dispatcher.execute(json.loads(line), source="Bluetooth")
                        except json.JSONDecodeError:
                            continue
            except OSError:
                pass
            finally:
                try:
                    client.close()
                except OSError:
                    pass
                self.dispatcher.driver.release_all()
                self._log(f"[Bluetooth] Disconnected: {addr}")

    def stop(self) -> None:
        self._running = False
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
            self._log("[Bluetooth] Stopped")


# ---------------------------------------------------------------------------
# Desktop GUI (Tkinter)
# ---------------------------------------------------------------------------


def launch_gui(
    driver: Ets2InputDriver,
    wifi: WifiEts2Server,
    bt: BluetoothEts2Server,
    pin: str,
    log_queue: list[str],
) -> None:
    import tkinter as tk
    from tkinter import scrolledtext

    root = tk.Tk()
    root.title("WinController - Euro Truck Simulator 2 (Wi-Fi + Bluetooth)")
    root.geometry("610x520")
    root.configure(bg="#0b0f17")

    card = "#151c28"
    tk.Label(
        root,
        text="Euro Truck Simulator 2 Controller (Wi-Fi + Bluetooth)",
        font=("Segoe UI", 14, "bold"),
        bg="#0b0f17",
        fg="#f59e0b",
    ).pack(pady=(12, 2))
    tk.Label(
        root,
        text="Use the Android APK (UDP Wi-Fi / Bluetooth) or open the Wi-Fi URL in Phone Browser",
        font=("Segoe UI", 9),
        bg="#0b0f17",
        fg="#94a3b8",
    ).pack(pady=(0, 8))

    info = tk.Frame(root, bg=card, padx=14, pady=10)
    info.pack(fill="x", padx=16, pady=4)

    wifi_var = tk.StringVar(value="Wi-Fi: Starting...")
    bt_var = tk.StringVar(value="Bluetooth: Starting...")
    pin_var = tk.StringVar(value=f"PIN: {pin if pin else 'Disabled'}   |   Driver: Keyboard (ScanCode)")

    tk.Label(info, textvariable=wifi_var, font=("Consolas", 10, "bold"), bg=card, fg="#22c55e", anchor="w").pack(fill="x")
    tk.Label(info, textvariable=bt_var, font=("Consolas", 10), bg=card, fg="#38bdf8", anchor="w").pack(fill="x", pady=(3, 0))
    tk.Label(info, textvariable=pin_var, font=("Consolas", 10, "bold"), bg=card, fg="#facc15", anchor="w").pack(fill="x", pady=(3, 0))

    ctrl_row = tk.Frame(root, bg="#0b0f17")
    ctrl_row.pack(fill="x", padx=16, pady=8)

    def switch_driver() -> None:
        target = "xbox360" if driver.mode == "keyboard" else "keyboard"
        ok, msg = driver.set_mode(target)
        pin_var.set(f"PIN: {pin if pin else 'Disabled'}   |   Driver: {msg}")
        if ok:
            drv_btn.config(text="Mode: Xbox 360 Analog" if driver.mode == "xbox360" else "Mode: Keyboard")

    def switch_keys() -> None:
        nxt = "arrows" if driver.drive_scheme == "wasd" else "wasd"
        driver.set_drive_scheme(nxt)
        key_btn.config(text=f"Drive Keys: {driver.drive_scheme.upper()}")

    drv_btn = tk.Button(ctrl_row, text="Mode: Keyboard", command=switch_driver, bg="#d97706", fg="white", relief="flat", padx=12, pady=6)
    drv_btn.pack(side="left", padx=(0, 8))

    key_btn = tk.Button(ctrl_row, text="Drive Keys: WASD", command=switch_keys, bg="#2563eb", fg="white", relief="flat", padx=12, pady=6)
    key_btn.pack(side="left")

    legend = (
        "ETS2 Default Keys -> Drive: WASD/Arrows | Engine: E | P-Brake: Space | Cruise: C\n"
        "Blinkers: [ / ] | Hazard: F | Lights: L | Hi-Beam: K | Wipers: P | Horn: H/N | Gears: LShift/LCtrl"
    )
    tk.Label(root, text=legend, font=("Consolas", 8), bg="#111827", fg="#cbd5e1", justify="left", padx=10, pady=6).pack(
        fill="x", padx=16, pady=(0, 6)
    )

    log_box = scrolledtext.ScrolledText(root, height=11, bg="#020617", fg="#e2e8f0", font=("Consolas", 9), relief="flat")
    log_box.pack(fill="both", expand=True, padx=16, pady=(0, 12))

    ok_w, msg_w = wifi.start()
    wifi_var.set(f"Wi-Fi: {msg_w}" if ok_w else f"Wi-Fi Error: {msg_w}")
    ok_b, msg_b = bt.start()
    bt_var.set(f"Bluetooth: {msg_b}" if ok_b else f"Bluetooth: {msg_b}")

    def pump() -> None:
        while log_queue:
            log_box.insert(tk.END, log_queue.pop(0) + "\n")
            log_box.see(tk.END)
        root.after(150, pump)

    pump()

    def on_close() -> None:
        driver.release_all()
        wifi.stop()
        bt.stop()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.mainloop()


def main() -> None:
    parser = argparse.ArgumentParser(description="WinController - Euro Truck Simulator 2 Edition")
    parser.add_argument("--port", type=int, default=8765, help="Wi-Fi HTTP port")
    parser.add_argument("--udp-port", type=int, default=8766, help="Wi-Fi UDP port")
    parser.add_argument("--bt-channel", type=int, default=4, help="Bluetooth RFCOMM channel")
    parser.add_argument("--pin", type=str, default=None, help="4-digit PIN ('' to disable)")
    parser.add_argument("--headless", action="store_true", help="Run without GUI")
    args = parser.parse_args()

    pin = f"{random.randint(1000, 9999)}" if args.pin is None else args.pin
    log_queue: list[str] = []

    def log(msg: str) -> None:
        line = f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"
        log_queue.append(line)
        print(line, flush=True)

    driver = Ets2InputDriver(logger=log)
    dispatcher = Ets2Dispatcher(driver=driver, pin=pin, logger=log)
    wifi = WifiEts2Server(dispatcher=dispatcher, http_port=args.port, udp_port=args.udp_port, logger=log)
    bt = BluetoothEts2Server(dispatcher=dispatcher, channel=args.bt_channel, logger=log)

    if args.headless:
        ok_w, msg_w = wifi.start()
        ok_b, msg_b = bt.start()
        print(f"Wi-Fi     : {msg_w} ({'ON' if ok_w else 'OFF'})")
        print(f"Bluetooth : {msg_b} ({'ON' if ok_b else 'OFF'})")
        print(f"PIN       : {pin if pin else 'Disabled'}")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            driver.release_all()
            wifi.stop()
            bt.stop()
        return

    try:
        launch_gui(driver, wifi, bt, pin, log_queue)
    except Exception as exc:
        log(f"GUI unavailable ({exc}); running headless.")
        wifi.start()
        bt.start()
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            driver.release_all()
            wifi.stop()
            bt.stop()


if __name__ == "__main__":
    main()
