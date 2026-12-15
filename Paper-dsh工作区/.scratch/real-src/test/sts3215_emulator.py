#!/usr/bin/env python3
"""Independent STS3215 FOLLOWER emulator on a PTY (verification only).

Written from the STS3215 register map (STS32XX-Firmware host/servo-driver
ControlTable.js) and the real-follower contract; it does NOT import or share
code with the production `real_bring_up` follower bus/bridge.

What it emulates
----------------
Six STS3215 servos (IDs 1..6, factory firmware 3.10) on one PTY slave, with
the real follower's endpoint-calibrated EEPROM state:

  EEPROM: minAngleLimit/maxAngleLimit = endpoint EEPROM limits from
          limits-follower.json, positionCorrection = endpoint newCorr
          [-1563, -1285, 943, -1965, -434, -2027], operationMode 0,
          positionScalingDivisor 1, configurationFlags 12, lock 1,
          motionRateScale 50, minimumVelocity 1, maximumVelocity 65,
          maximumAcceleration 50
  RAM   : torqueEnable 0, targetPosition 0, presentPosition = --counts,
          servoStatus 0, asyncWritePending 0, ...
  firmware: 0x00 major=3, 0x01 minor=10.

Protocol support (STS packet: FF FF ID LEN INSTR PARAMS... CHECKSUM):
  * PING (0x01)              broadcast / directed -> status (error 0)
  * READ (0x02)              any address (read-only, allowed)
  * SYNC_READ (0x82)         any address/length/ids (read-only, allowed)
  * BULK_READ (0x84)         allowed (read-only)
  * WRITE (0x03)             only addr 0x28 torqueEnable len 1 is applied
  * SYNC_WRITE (0x83)        only addr 0x29 len 7 (accel, targetPosition,
                             goalPWM, goalVelocity) is applied
  * anything else (REG_WRITE 0x04, ACTION 0x05, SYNC_WRITE outside 0x29..0x2F,
    WRITE outside 0x28, any EEPROM address < 0x28, ...) is recorded as a
    `violation`, NOT applied, and never silently accepted.

Motion model: SNAP.  targetPosition is stored on SYNC_WRITE.  presentPosition
moves to targetPosition when torque is enabled (it snaps on the next
SYNC_WRITE, or immediately when torqueEnable is switched on with a target
already set).  This is deliberately simple and deterministic: the readback
`presentPosition` always converges to the last commanded target as soon as the
bridge sends it.  While torque is disabled presentPosition never moves, so a
missing "seed target = present before enabling torque" shows up as a jump.

CH343 quirk: in `ch343` mode replies are queued and only released when the
host writes a 0x00 byte after the request (the production driver's flush
trick).  In `immediate` mode replies are sent as soon as the request is
complete.  SYNC_WRITE has no reply in either mode (as on real hardware); the
host's 0x00 flush is still accepted.

CLI:
  python3 sts3215_emulator.py --mode ch343 \
      --counts 2300,1700,2200,1900,2400,2100 \
      --ready-file /tmp/emu.ready --state-file /tmp/emu.state.json \
      --log /tmp/emu.jsonl [--control-file /tmp/emu.ctrl.json] [--run-seconds N]
  prints "PTY_SLAVE=/dev/pts/N" (and writes it to --ready-file), then serves
  until SIGINT/SIGTERM or --run-seconds.

Python API:
  emu = FollowerEmulator(mode="ch343", counts=[...]).start()
  emu.slave_path; emu.requests; emu.writes; emu.violations; emu.flushes
  emu.snapshot(); emu.stop()
"""

import argparse
import json
import os
import pty
import select
import signal
import sys
import termios
import threading
import time
import tty

INSTR_PING = 0x01
INSTR_READ = 0x02
INSTR_WRITE = 0x03
INSTR_REG_WRITE = 0x04
INSTR_ACTION = 0x05
INSTR_SYNC_READ = 0x82
INSTR_SYNC_WRITE = 0x83
INSTR_BULK_READ = 0x84
INSTR_BULK_WRITE = 0x85
INSTR_NAMES = {
    0x01: "PING", 0x02: "READ", 0x03: "WRITE", 0x04: "REG_WRITE",
    0x05: "ACTION", 0x06: "FACTORY_RESET", 0x07: "REBOOT", 0x08: "CLEAR",
    0x09: "STATUS", 0x82: "SYNC_READ", 0x83: "SYNC_WRITE",
    0x84: "BULK_READ", 0x85: "BULK_WRITE",
}

DEFAULT_IDS = (1, 2, 3, 4, 5, 6)
# Follower endpoint EEPROM limits (limits-follower.json measuredMin/Max) and
# positionCorrection newCorr values (endpoint-follower-...json), id order 1..6.
DEFAULT_LIMITS = ((698, 3398), (875, 3220), (950, 3146),
                  (908, 3188), (166, 3997), (1923, 3387))
DEFAULT_CORRECTIONS = (-1563, -1285, 943, -1965, -434, -2027)
DEFAULT_PRESENT = (2048, 2048, 2048, 2048, 2048, 2048)

# Register addresses.
A_FW_MAJOR = 0x00
A_FW_MINOR = 0x01
A_POSITION_CORRECTION = 0x1F
A_OPERATION_MODE = 0x21
A_TORQUE_ENABLE = 0x28
A_ACCELERATION = 0x29
A_TARGET_POSITION = 0x2A
A_GOAL_PWM = 0x2C
A_GOAL_VELOCITY = 0x2E
A_LOCK = 0x37
A_PRESENT_POSITION = 0x38
A_SERVO_STATUS = 0x41
A_ASYNC_WRITE_PENDING = 0x40
MOTION_BLOCK_ADDR = 0x29
MOTION_BLOCK_LEN = 7
ALLOWED_WRITE_ADDR = 0x28


def sts_checksum(body):
    """Checksum over id..last param byte: ~sum & 0xFF."""
    return (~sum(body)) & 0xFF


def status_frame(servo_id, error=0, params=b""):
    body = bytes([servo_id, len(params) + 2, error]) + bytes(params)
    return b"\xff\xff" + body + bytes([sts_checksum(body)])


def hexs(data):
    return " ".join("%02X" % b for b in data)


def u16_le(value):
    return bytes([value & 0xFF, (value >> 8) & 0xFF])


def decode_u16_le(data):
    return data[0] | (data[1] << 8)


def encode_sign15(value):
    """STS sign-magnitude: bit 15 is the sign, low 15 bits magnitude."""
    return (abs(int(value)) & 0x7FFF) | (0x8000 if value < 0 else 0)


def decode_sign15(raw):
    raw &= 0xFFFF
    mag = raw & 0x7FFF
    return -mag if (raw & 0x8000) else mag


def encode_sign10(value):
    return (abs(int(value)) & 0x3FF) | (0x0400 if value < 0 else 0)


def decode_sign10(raw):
    raw &= 0xFFFF
    mag = raw & 0x03FF
    return -mag if (raw & 0x0400) else mag


def encode_position_offset(value):
    """positionCorrection encoding, from servo-driver RegisterCodec."""
    value = int(value)
    if value < -2047:
        return 0x1000 - value
    if value < 0:
        return 0x0800 - value
    if value < 0x0800:
        return value
    return value + 0x0800


def decode_position_offset(raw):
    raw &= 0xFFFF
    if raw < 0x0800:
        return raw
    if raw == 0x0800:
        return 0
    if raw < 0x1000:
        return 0x0800 - raw
    if raw < 0x1800:
        return raw - 0x0800
    if raw < 0x2000:
        return 0x1000 - raw
    return 0


def default_memory(servo_id, present, min_count, max_count, correction):
    """Build the 256-byte register image of one follower servo."""
    mem = bytearray(0x100)

    def put(addr, data):
        if isinstance(data, int):
            data = bytes([data & 0xFF])
        mem[addr:addr + len(data)] = bytes(data)

    put(A_FW_MAJOR, bytes([3, 10, 0, 9]))        # firmware 3.10, model 9.x
    put(0x04, 0)                                  # reserved
    put(0x05, servo_id)                           # id
    put(0x06, 0)                                  # baud selector 1M
    put(0x07, 0)
    put(0x08, 1)                                  # responseStatusLevel
    put(0x09, u16_le(min_count))                  # minAngleLimit (EEPROM)
    put(0x0B, u16_le(max_count))                  # maxAngleLimit (EEPROM)
    put(0x0D, 80)                                 # maxTemperature
    put(0x0E, 80)                                 # maxVoltage 8.0 V
    put(0x0F, 40)                                 # minVoltage 4.0 V
    put(0x10, u16_le(1000))                       # maxTorque 100 %
    put(0x12, 12)                                 # configurationFlags
    put(0x13, 39)                                 # protectionShutdownMask
    put(0x14, 39)                                 # ledAlarmMask
    put(0x15, 32)                                 # positionPGain
    put(0x16, 32)                                 # positionDGain
    put(0x17, 4)                                  # positionIGain
    put(0x18, 16)                                 # positionPunch
    put(0x19, 0)                                  # positionIntegralClamp
    put(0x1A, 2)                                  # clockwiseDeadZone
    put(0x1B, 2)                                  # counterclockwiseDeadZone
    put(0x1C, u16_le(0))                          # current threshold
    put(0x1E, 1)                                  # positionScalingDivisor
    put(A_POSITION_CORRECTION, u16_le(encode_position_offset(correction)))
    put(A_OPERATION_MODE, 0)                      # operationMode 0 (position)
    put(0x22, 40)                                 # protectiveTorque
    put(0x23, 80)                                 # protectionTime
    put(0x24, 80)                                 # overloadTorque
    put(0x25, 25)                                 # speedPGain
    put(0x26, 0)                                  # overcurrentTime
    put(0x27, 50)                                 # speedIGain
    put(A_TORQUE_ENABLE, 0)                       # torqueEnable 0
    put(A_ACCELERATION, 0)
    put(A_TARGET_POSITION, u16_le(encode_sign15(0)))   # target defaults to 0
    put(A_GOAL_PWM, u16_le(encode_sign10(0)))
    put(A_GOAL_VELOCITY, u16_le(encode_sign15(0)))
    put(0x30, u16_le(1000))                       # torqueLimit 100 %
    put(0x32, bytes([0, 0, 0, 0, 0]))
    put(A_LOCK, 1)                                # lock = 1
    put(A_PRESENT_POSITION, u16_le(encode_sign15(present)))
    put(0x3A, u16_le(encode_sign15(0)))           # presentSpeed
    put(0x3C, u16_le(encode_sign10(0)))           # presentPWM
    put(0x3E, 120)                                # presentVoltage 12.0 V
    put(0x3F, 30)                                 # presentTemperature
    put(A_ASYNC_WRITE_PENDING, 0)
    put(A_SERVO_STATUS, 0)
    put(0x42, 0)                                  # moving
    put(0x43, u16_le(encode_sign15(present)))     # activeProfileGoalPosition
    put(0x45, u16_le(encode_sign15(0)))           # presentCurrent
    put(0x47, u16_le(encode_sign15(0)))           # activeProfileVelocity
    put(0x49, bytes([0, 0, 0, 0, 0]))
    put(0x4E, 0)
    put(0x4F, 0)
    put(0x50, 2)                                  # derivative/moving deadband
    put(0x51, 20)                                 # derivativeSampleCount
    put(0x52, 50)                                 # motionRateScale
    put(0x53, 1)                                  # minimumVelocity
    put(0x54, 65)                                 # maximumVelocity
    put(0x55, 50)                                 # maximumAcceleration
    put(0x56, 1)                                  # accelerationCoefficient
    return mem


class FollowerEmulator:
    def __init__(self, mode="ch343", counts=None, ids=DEFAULT_IDS,
                 limits=DEFAULT_LIMITS, corrections=DEFAULT_CORRECTIONS,
                 control_file=None, log_path=None, state_path=None,
                 clock=None):
        if mode not in ("ch343", "immediate"):
            raise ValueError("mode must be 'ch343' or 'immediate'")
        self.mode = mode
        self.ids = [int(i) for i in ids]
        if counts is None:
            counts = DEFAULT_PRESENT
        if isinstance(counts, dict):
            counts = [int(counts.get(i, 2048)) for i in self.ids]
        counts = [int(c) for c in counts]
        if len(counts) != len(self.ids):
            raise ValueError("counts length must match ids")
        if len(limits) != len(self.ids) or len(corrections) != len(self.ids):
            raise ValueError("limits/corrections length must match ids")
        self._clock = clock or time.monotonic
        self.initial_present = dict(zip(self.ids, counts))
        self.ids_list = list(self.ids)
        self.mem = {}
        for idx, sid in enumerate(self.ids):
            self.mem[sid] = default_memory(sid, counts[idx], limits[idx][0],
                                           limits[idx][1], corrections[idx])
        self.limits = {sid: (limits[idx][0], limits[idx][1])
                       for idx, sid in enumerate(self.ids)}
        self.corrections = {sid: corrections[idx] for idx, sid in enumerate(self.ids)}
        self.control_file = control_file
        self.log_path = log_path
        self.state_path = state_path

        self._lock = threading.Lock()
        self.requests = []
        self.writes = []          # applied writes (WRITE / SYNC_WRITE)
        self.violations = []      # protocol / whitelist violations
        self.out_of_range_targets = []
        self.present_history = []  # [(t, {sid: present})]
        self.flushes = 0
        self.bytes_in = 0
        self.error = None
        self._pending_replies = []
        self._buf = bytearray()
        self._state = "hdr1"
        self._frame = None
        self._log_fh = None
        self._master_fd = None
        self._slave_fd = None
        self._thread = None
        self._stop_evt = threading.Event()
        self._ready_evt = threading.Event()
        self.slave_path = None
        self._last_ctrl_mtime = None
        self._state_dirty = True
        self._last_state_write = 0.0
        self._start_wall = time.time()
        self._start_mono = self._clock()
        self.present_history.append((self._start_mono, self._present_map()))

    # ---- setup / teardown ------------------------------------------------
    def _log(self, event, **fields):
        if not self.log_path:
            return
        if self._log_fh is None:
            self._log_fh = open(self.log_path, "a", encoding="utf-8")
        rec = {"t": round(self._clock(), 6), "wall": round(time.time(), 3),
               "event": event}
        rec.update(fields)
        self._log_fh.write(json.dumps(rec) + "\n")
        self._log_fh.flush()

    def start(self):
        master, slave = pty.openpty()
        self._master_fd, self._slave_fd = master, slave
        self.slave_path = os.ttyname(slave)
        for fd in (master, slave):
            try:
                tty.setraw(fd)
            except termios.error:
                pass
        self._thread = threading.Thread(target=self._serve, name="sts3215-pty",
                                        daemon=True)
        self._thread.start()
        self._ready_evt.wait(2.0)
        self._write_state(force=True)
        self._log("started", mode=self.mode, slave=self.slave_path,
                  present={str(k): v for k, v in self.initial_present.items()},
                  limits={str(k): list(v) for k, v in self.limits.items()},
                  corrections={str(k): v for k, v in self.corrections.items()})
        return self

    def stop(self):
        self._stop_evt.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        try:
            self._write_state(force=True)
        except Exception:
            pass
        for fd in (self._master_fd, self._slave_fd):
            try:
                if fd is not None:
                    os.close(fd)
            except OSError:
                pass
        if self._log_fh is not None:
            self._log_fh.close()
            self._log_fh = None

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()

    # ---- register helpers -------------------------------------------------
    def _present_map(self):
        return {sid: decode_sign15(decode_u16_le(self.mem[sid][A_PRESENT_POSITION:A_PRESENT_POSITION + 2]))
                for sid in self.ids}

    def _target_map(self):
        return {sid: decode_sign15(decode_u16_le(self.mem[sid][A_TARGET_POSITION:A_TARGET_POSITION + 2]))
                for sid in self.ids}

    def _torque_map(self):
        return {sid: self.mem[sid][A_TORQUE_ENABLE] for sid in self.ids}

    def present(self):
        with self._lock:
            return self._present_map()

    def target(self):
        with self._lock:
            return self._target_map()

    def torque(self):
        with self._lock:
            return self._torque_map()

    def snapshot(self, keep_writes=200, keep_history=100):
        """JSON-safe state snapshot for external test tools (bounded size).

        The in-process test harness reads emu.writes / emu.requests directly;
        the state file is throttled and trimmed so snapshotting at 50 Hz cannot
        slow the emulator down.
        """
        with self._lock:
            return {
                "t": round(self._clock(), 6),
                "mode": self.mode,
                "slave": self.slave_path,
                "firmware": {str(sid): [self.mem[sid][A_FW_MAJOR],
                                        self.mem[sid][A_FW_MINOR]]
                             for sid in self.ids},
                "torque_enable": {str(k): v for k, v in self._torque_map().items()},
                "present": {str(k): v for k, v in self._present_map().items()},
                "target": {str(k): v for k, v in self._target_map().items()},
                "limits": {str(k): list(v) for k, v in self.limits.items()},
                "corrections": {str(k): v for k, v in self.corrections.items()},
                "writes_total": len(self.writes),
                "writes": list(self.writes[-keep_writes:]),
                "violations": list(self.violations),
                "out_of_range_targets": list(self.out_of_range_targets),
                "requests": len(self.requests),
                "flushes": self.flushes,
                "present_history": [(round(t, 6), {str(k): v for k, v in m.items()})
                                    for t, m in self.present_history[-keep_history:]],
            }

    def _write_state(self, force=False):
        if not self.state_path:
            return
        now = self._clock()
        # Throttle: the bridge sends SYNC_WRITE at 50 Hz; rewriting the state
        # file more often than ~4 Hz just steals CPU from the emulator thread.
        if not force and now - self._last_state_write < 0.25:
            return
        self._last_state_write = now
        snap = self.snapshot()
        tmp = self.state_path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(snap, fh)
            os.replace(tmp, self.state_path)
        except OSError:
            pass

    # ---- control file -----------------------------------------------------
    def _maybe_reload_control(self):
        if not self.control_file:
            return
        try:
            mtime = os.stat(self.control_file).st_mtime_ns
        except OSError:
            return
        if mtime == self._last_ctrl_mtime:
            return
        try:
            with open(self.control_file, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return
        self._last_ctrl_mtime = mtime
        present = data.get("present") if isinstance(data, dict) else None
        if present is None and isinstance(data, dict):
            present = data.get("counts")
        if isinstance(present, dict):
            with self._lock:
                for key, value in present.items():
                    sid = int(key)
                    if sid in self.ids:
                        self._set_present(sid, int(value))
                self.present_history.append((self._clock(), self._present_map()))
            self._write_state(force=True)
            self._log("control_present", present={str(k): v for k, v in present.items()})

    def _set_present(self, sid, value):
        self.mem[sid][A_PRESENT_POSITION:A_PRESENT_POSITION + 2] = u16_le(
            encode_sign15(int(value)))
        self.mem[sid][0x43:0x45] = u16_le(encode_sign15(int(value)))

    def _apply_target(self, sid, target, update_present, record=True, now=None):
        """Store targetPosition; snap present if torque is enabled.

        `record=False` lets a multi-servo SYNC_WRITE record one atomic
        present-history snapshot (all six servos) at the request timestamp
        instead of six per-servo intermediate states.
        """
        self.mem[sid][A_TARGET_POSITION:A_TARGET_POSITION + 2] = u16_le(
            encode_sign15(target))
        torque = self.mem[sid][A_TORQUE_ENABLE]
        if update_present and torque != 0:
            before = self._present_map()[sid]
            self._set_present(sid, target)
            self.mem[sid][0x42] = 0  # moving
            if target != before and record:
                self.present_history.append(
                    (now if now is not None else self._clock(), self._present_map()))

    # ---- frame handling ---------------------------------------------------
    def _serve(self):
        self._ready_evt.set()
        try:
            while not self._stop_evt.is_set():
                try:
                    ready, _, _ = select.select([self._master_fd], [], [], 0.02)
                except (OSError, ValueError):
                    break
                if not ready:
                    continue
                try:
                    data = os.read(self._master_fd, 4096)
                except OSError:
                    break
                if not data:
                    time.sleep(0.01)
                    continue
                with self._lock:
                    self.bytes_in += len(data)
                for b in data:
                    self._feed_byte(b)
        except Exception as exc:  # pragma: no cover
            self.error = "%s: %s" % (type(exc).__name__, exc)
            self._log("emulator_error", error=self.error)

    def _feed_byte(self, b):
        if self._state == "hdr1":
            if b == 0xFF:
                self._state = "hdr2"
            elif b == 0x00:
                self._on_flush()
        elif self._state == "hdr2":
            if b == 0xFF:
                self._state = "id"
            elif b == 0x00:
                self._on_flush()
                self._state = "hdr1"
            else:
                self._state = "hdr1"
        elif self._state == "id":
            self._frame = {"raw": bytearray(b"\xff\xff"), "id": b}
            self._frame["raw"].append(b)
            self._state = "len"
        elif self._state == "len":
            if b < 2:
                self._state = "hdr1"
                return
            self._frame["len"] = b
            self._frame["raw"].append(b)
            self._state = "body"
        elif self._state == "body":
            self._frame["raw"].append(b)
            if len(self._frame["raw"]) >= 4 + self._frame["len"]:
                frame = self._frame
                self._frame = None
                self._state = "hdr1"
                self._process_frame(bytes(frame["raw"]))

    def _on_flush(self):
        with self._lock:
            self.flushes += 1
            pending = self._pending_replies
            self._pending_replies = []
        self._log("flush", queued=len(pending))
        if pending:
            self._send(b"".join(pending))

    def _send(self, data):
        try:
            os.write(self._master_fd, data)
        except OSError as exc:
            self._log("write_error", error=str(exc))

    def _queue_or_send(self, frames):
        if not frames:
            return
        payload = b"".join(frames)
        if self.mode == "immediate":
            self._send(payload)
        else:
            with self._lock:
                self._pending_replies.extend(frames)

    def _record_request(self, raw, body, checksum_ok):
        req = {
            "t": round(self._clock(), 6),
            "wall": round(time.time(), 3),
            "id": raw[2],
            "length": raw[3],
            "instruction": body[0] if body else None,
            "name": INSTR_NAMES.get(body[0], "0x%02X" % body[0]) if body else "?",
            "params": hexs(body[1:-1]) if len(body) > 1 else "",
            "raw": hexs(raw),
            "checksum_ok": checksum_ok,
        }
        return req

    def _process_frame(self, raw):
        servo_id = raw[2]
        length = raw[3]
        body = raw[4:4 + length]
        if len(body) < 2:
            with self._lock:
                self.violations.append({"kind": "malformed_frame", "raw": hexs(raw)})
            return
        checksum = body[-1]
        calc = sts_checksum(raw[2:3 + length])
        checksum_ok = (checksum == calc)
        instr = body[0]
        params = body[1:-1]
        req = self._record_request(raw, body, checksum_ok)
        with self._lock:
            self.requests.append(req)
        self._log("request", **{k: v for k, v in req.items() if k not in ("t", "wall")})
        if not checksum_ok:
            with self._lock:
                self.violations.append({"kind": "bad_checksum", **req})
            self._log("violation", kind="bad_checksum", raw=hexs(raw))
            return

        if instr == INSTR_PING:
            targets = self.ids if servo_id == 0xFE else (
                [servo_id] if servo_id in self.ids else [])
            self._queue_or_send([status_frame(sid, 0) for sid in targets])
        elif instr == INSTR_READ:
            if len(params) < 2 or servo_id not in self.ids:
                with self._lock:
                    self.violations.append({"kind": "malformed_read", **req})
                return
            addr, nbytes = params[0], params[1]
            self._maybe_reload_control()
            with self._lock:
                data = bytes(self.mem[servo_id][addr:addr + nbytes]).ljust(nbytes, b"\x00")
            self._queue_or_send([status_frame(servo_id, 0, data)])
        elif instr in (INSTR_SYNC_READ, INSTR_BULK_READ):
            if len(params) < 2:
                with self._lock:
                    self.violations.append({"kind": "malformed_sync_read", **req})
                return
            addr, nbytes = params[0], params[1]
            ids = list(params[2:])
            self._maybe_reload_control()
            frames = []
            with self._lock:
                for sid in ids:
                    if sid in self.ids:
                        data = bytes(self.mem[sid][addr:addr + nbytes]).ljust(nbytes, b"\x00")
                        frames.append(status_frame(sid, 0, data))
            self._queue_or_send(frames)
        elif instr == INSTR_WRITE:
            self._handle_write(servo_id, params, req)
        elif instr == INSTR_SYNC_WRITE:
            self._handle_sync_write(params, req)
        else:
            with self._lock:
                self.violations.append({"kind": "non_whitelisted_instruction", **req})
            self._log("violation", kind="non_whitelisted_instruction",
                      name=req["name"], raw=req["raw"])

    def _handle_write(self, servo_id, params, req):
        if len(params) < 2:
            with self._lock:
                self.violations.append({"kind": "malformed_write", **req})
            return
        addr, data = params[0], bytes(params[1:])
        allowed = (addr == ALLOWED_WRITE_ADDR and len(data) == 1
                   and servo_id in self.ids)
        if not allowed:
            kind = "eeprom_write" if addr < 0x28 else "write_outside_whitelist"
            with self._lock:
                self.violations.append({"kind": kind, "addr": addr,
                                        "data": hexs(data), "servo_id": servo_id,
                                        **req})
            self._log("violation", kind=kind, addr=addr, data=hexs(data),
                      servo_id=servo_id, raw=req["raw"])
            # Reply like a real servo (error 0) so the bridge does not stall;
            # the write is NOT applied and is flagged in `violations`.
            if servo_id in self.ids:
                self._queue_or_send([status_frame(servo_id, 0)])
            return
        value = data[0]
        with self._lock:
            t0 = self._clock()
            self.mem[servo_id][A_TORQUE_ENABLE] = value
            if value != 0:
                # Enabling torque makes the servo move to the stored target;
                # with a correct seed (target == present) this is a no-op.
                target = decode_sign15(decode_u16_le(
                    self.mem[servo_id][A_TARGET_POSITION:A_TARGET_POSITION + 2]))
                before = self._present_map()[servo_id]
                if target != before:
                    self._set_present(servo_id, target)
                    self.present_history.append((t0, self._present_map()))
            self.writes.append({
                "t": round(t0, 6), "instr": "WRITE",
                "servo_id": servo_id, "addr": addr, "data": hexs(data),
                "value": value,
            })
        self._log("write", instr="WRITE", servo_id=servo_id, addr=addr,
                  data=hexs(data), value=value)
        self._queue_or_send([status_frame(servo_id, 0)])
        self._write_state()

    def _handle_sync_write(self, params, req):
        # STS SYNC_WRITE parameters layout (official PacketEncoder.syncWrite):
        #   [addr, block_len, id1, payload1(block_len bytes), id2, payload2, ...]
        # Each servo gets its own payload (the bridge sends a different
        # targetPosition per joint).
        if len(params) < 4:
            with self._lock:
                self.violations.append({"kind": "malformed_sync_write", **req})
            return
        addr = params[0]
        block_len = params[1]          # bytes per servo
        rest = bytes(params[2:])
        groups = []
        if block_len > 0 and len(rest) % (block_len + 1) == 0:
            step = block_len + 1
            for off in range(0, len(rest), step):
                groups.append((rest[off], rest[off + 1:off + step]))
        ids = [sid for sid, _ in groups]
        allowed = (addr == MOTION_BLOCK_ADDR and block_len == MOTION_BLOCK_LEN
                   and groups and all(sid in self.ids for sid in ids)
                   and len(set(ids)) == len(ids))
        if not allowed:
            kind = "eeprom_write" if addr < 0x28 else "write_outside_whitelist"
            with self._lock:
                self.violations.append({"kind": kind, "addr": addr,
                                        "block_len": block_len,
                                        "data": hexs(rest),
                                        "ids": ids, **req})
            self._log("violation", kind=kind, addr=addr, block_len=block_len,
                      data=hexs(rest), ids=ids, raw=req["raw"])
            return
        targets = {}
        accels = {}
        pwms = {}
        velocities = {}
        with self._lock:
            t0 = self._clock()
            changed = False
            before_all = self._present_map()
            for sid, payload in groups:
                accel = payload[0]
                target = decode_sign15(decode_u16_le(payload[1:3]))
                pwm = decode_sign10(decode_u16_le(payload[3:5]))
                velocity = decode_sign15(decode_u16_le(payload[5:7]))
                lo, hi = self.limits[sid]
                if target < lo or target > hi:
                    self.out_of_range_targets.append(
                        {"t": round(t0, 6), "id": sid, "target": target,
                         "limits": [lo, hi]})
                self.mem[sid][A_ACCELERATION] = accel
                self.mem[sid][A_GOAL_PWM:A_GOAL_PWM + 2] = u16_le(encode_sign10(pwm))
                self.mem[sid][A_GOAL_VELOCITY:A_GOAL_VELOCITY + 2] = u16_le(
                    encode_sign15(velocity))
                self._apply_target(sid, target, update_present=True, record=False)
                targets[str(sid)] = target
                accels[str(sid)] = accel
                pwms[str(sid)] = pwm
                velocities[str(sid)] = velocity
            after_all = self._present_map()
            if after_all != before_all:
                self.present_history.append((t0, after_all))
            entry = {
                "t": round(t0, 6), "instr": "SYNC_WRITE",
                "addr": addr, "block_len": block_len,
                "data": hexs(rest), "ids": ids, "targets": targets,
                "acceleration": accels, "goal_pwm": pwms,
                "goal_velocity": velocities,
            }
            self.writes.append(entry)
        self._log("write", **{k: v for k, v in entry.items() if k != "t"})
        self._write_state()


# Backwards-compatible alias (older scripts used Sts3215Emulator).
Sts3215Emulator = FollowerEmulator


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _parse_int_list(text, default):
    if text is None or text.strip() == "":
        return list(default)
    return [int(v) for v in text.split(",") if v.strip() != ""]


def _parse_limits(text):
    if not text:
        return list(DEFAULT_LIMITS)
    out = []
    for part in text.split(","):
        lo, hi = part.split(":")
        out.append((int(lo), int(hi)))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Independent STS3215 follower emulator on a PTY",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mode", choices=["ch343", "immediate"], default="ch343",
                    help="ch343: release replies only after the host's 0x00 "
                         "flush byte; immediate: reply at once")
    ap.add_argument("--counts", default="2048,2048,2048,2048,2048,2048",
                    help="initial presentPosition counts for servo ids 1..6")
    ap.add_argument("--limits", default=None,
                    help="EEPROM limits as min:max,min:max,... for ids 1..6 "
                         "(default: limits-follower.json)")
    ap.add_argument("--corrections", default=None,
                    help="positionCorrection for ids 1..6 (default: endpoint "
                         "newCorr values)")
    ap.add_argument("--ready-file", default=None,
                    help="write PTY_SLAVE=/dev/pts/N here when ready")
    ap.add_argument("--log", default=None, help="JSON-lines event log")
    ap.add_argument("--state-file", default=None,
                    help="atomic JSON state snapshots (torque/present/target/"
                         "writes/violations) for external test assertions")
    ap.add_argument("--control-file", default=None,
                    help='JSON {"present": {"1": 2048, ...}} forced on readback')
    ap.add_argument("--run-seconds", type=float, default=0.0,
                    help="exit after N seconds (0 = until signal)")
    args = ap.parse_args(argv)

    emu = FollowerEmulator(
        mode=args.mode, counts=_parse_int_list(args.counts, DEFAULT_PRESENT),
        limits=_parse_limits(args.limits),
        corrections=_parse_int_list(args.corrections, DEFAULT_CORRECTIONS),
        control_file=args.control_file, log_path=args.log,
        state_path=args.state_file)
    emu.start()

    def _handle_signal(signum, frame):
        emu._stop_evt.set()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)
    line = "PTY_SLAVE=%s" % emu.slave_path
    print(line, flush=True)
    if args.ready_file:
        tmp = args.ready_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(line + "\n")
        os.replace(tmp, args.ready_file)
    try:
        deadline = time.monotonic() + args.run_seconds if args.run_seconds > 0 else None
        while not emu._stop_evt.is_set():
            if deadline is not None and time.monotonic() >= deadline:
                break
            time.sleep(0.05)
    finally:
        emu.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
