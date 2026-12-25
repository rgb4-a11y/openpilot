"""Why did it let go? What was that? Kestrel's memory of the drive's last drop-outs and alerts.

Read-only: kestreld feeds it what selfdrived, carControl and carState publish, and it turns the most
recent drop-out or alert into one plain sentence. Pure (no messaging), so it is tested offline.

A "drop" is steering (carControl.latActive) or openpilot (selfdriveState.enabled) going from on to off.
Its cause comes from the onroad events seen around that moment, most serious first, then from the
driver's own inputs (wheel, brake, gas).
"""
import re
from collections import deque
from dataclasses import dataclass, field

KEEP_S = 600.0               # forget anything older than ten minutes
CAUSE_BEFORE_S = 2.0         # events this long before a drop can explain it
CAUSE_AFTER_S = 0.5          # ...and this long after (selfdrived and carControl are not in step)
LEAD_UP_S = 4.0              # a car complaint this soon before his takeover is probably why he took over
DRIVER_BEFORE_S = 1.0
DRIVER_AFTER_S = 0.3
DRIVER_EVERY_S = 0.5         # a held pedal or wheel is noted this often, so holding on never pushes older drops' causes out
PREFER_CAR_CAUSE_S = 120.0   # "why did it let go" means the car's drop, not his own override after it

# Events that never explain a drop on their own.
QUIET = {"personalityChanged", "userBookmark", "userBookmarkNotPaired", "preLaneChangeLeft", "preLaneChangeRight",
         "laneChange", "laneTurnLeft", "laneTurnRight", "hyundaiRadarTracksConfirmed", "startup", "startupMaster",
         "startupNoControl", "startupNoCar", "startupNoSecOcKey", "pcmEnable", "buttonEnable", "lkasEnable",
         "silentLkasEnable", "cruiseMismatch", "speedLimitPreActive", "speedLimitActive"}

# Caused by Rich himself.
DRIVER_EVENTS = {"steerOverride", "steerDisengage", "pedalPressed", "buttonCancel", "gasPressedOverride",
                 "pedalPressedAlertOnly", "lkasDisable", "silentLkasDisable"}

PLAIN = {
  "steerOverride": "you turned the wheel",
  "steerDisengage": "you turned the wheel",
  "pedalPressed": "you pressed a pedal",
  "pedalPressedAlertOnly": "you pressed a pedal",
  "gasPressedOverride": "you pressed the gas",
  "buttonCancel": "the cancel button was pressed",
  "lkasDisable": "the lane keeping button turned steering off",
  "silentLkasDisable": "the lane keeping button turned steering off",
  "pcmDisable": "the car's own cruise turned off",
  "cruiseDisabled": "cruise control turned off",
  "steerSaturated": "the turn needed more steering than the car lets it use",
  "steerTempUnavailable": "the car's steering stopped taking commands for a moment",
  "steerTempUnavailableSilent": "the car's steering stopped taking commands for a moment",
  "steerUnavailable": "the car reported a steering fault",
  "steerTimeLimit": "the car's steering time limit ran out",
  "manualSteeringRequired": "it needed you to steer",
  "manualLongitudinalRequired": "it needed you to handle the speed",
  "controlsMismatchLateral": "the steering safety check and openpilot disagreed",
  "controlsMismatch": "the safety check and openpilot disagreed",
  "belowSteerSpeed": "you were below the speed it can steer at",
  "speedTooLow": "you dropped below the speed it can drive at",
  "speedTooHigh": "you were faster than it can handle",
  "belowEngageSpeed": "you were below the speed it can engage at",
  "driverDistracted1": "driver monitoring thought you weren't watching the road",
  "driverDistracted2": "driver monitoring thought you weren't watching the road",
  "driverDistracted3": "driver monitoring thought you weren't watching the road",
  "driverUnresponsive1": "driver monitoring couldn't see you paying attention",
  "driverUnresponsive2": "driver monitoring couldn't see you paying attention",
  "driverUnresponsive3": "driver monitoring couldn't see you paying attention",
  "tooDistracted": "driver monitoring locked it out for being distracted too often",
  "sleepWarning": "driver monitoring thought you looked drowsy",
  "seatbeltNotLatched": "a seatbelt came unlatched",
  "silentSeatbeltNotLatched": "a seatbelt came unlatched",
  "doorOpen": "a door was open",
  "silentDoorOpen": "a door was open",
  "wrongGear": "the car wasn't in drive",
  "silentWrongGear": "the car wasn't in drive",
  "reverseGear": "the car was in reverse",
  "silentReverseGear": "the car was in reverse",
  "parkBrake": "the parking brake was on",
  "silentParkBrake": "the parking brake was on",
  "brakeHold": "brake hold came on",
  "silentBrakeHold": "brake hold came on",
  "espDisabled": "stability control is off",
  "espActive": "stability control stepped in",
  "fcw": "a forward collision warning went off",
  "stockFcw": "the car's own collision warning went off",
  "aeb": "emergency braking kicked in",
  "stockAeb": "the car's own emergency braking kicked in",
  "ldw": "you drifted toward a lane line",
  "laneChangeBlocked": "something was in your blind spot, so it held the lane change",
  "resumeRequired": "you need to press resume to move off again",
  "resumeBlocked": "it couldn't resume on its own",
  "accFaulted": "the cruise system faulted",
  "radarFault": "the radar faulted",
  "radarTempUnavailable": "the radar dropped out for a moment",
  "calibrationInvalid": "the camera needs to recalibrate",
  "calibrationRecalibrating": "the camera is recalibrating",
  "calibrationIncomplete": "the camera is still calibrating",
  "posenetInvalid": "the camera lost track of the car's motion",
  "locationdTemporaryError": "it briefly lost track of where the car is",
  "paramsdTemporaryError": "it briefly lost track of the car's steering model",
  "vehicleSensorsInvalid": "the car's sensors gave bad data",
  "sensorDataInvalid": "the comma's sensors gave bad data",
  "canError": "it lost messages from the car",
  "canBusMissing": "it lost messages from the car",
  "commIssue": "two of its processes stopped talking in time",
  "commIssueAvgFreq": "two of its processes stopped talking in time",
  "processNotRunning": "one of its processes stopped",
  "selfdrivedLagging": "it fell behind",
  "modeldLagging": "the driving model fell behind",
  "cameraMalfunction": "the camera had a problem",
  "cameraFrameRate": "the camera dropped frames",
  "overheat": "the comma is overheating",
  "lowMemory": "the comma ran low on memory",
  "outOfSpace": "the comma is out of storage",
  "relayMalfunction": "the harness relay had a problem",
  "excessiveActuation": "it asked for more than it should have and stopped itself",
  "wrongCruiseMode": "cruise is in the wrong mode",
  "wrongCarMode": "the car's drive mode doesn't allow it",
  "wrongCarModeAlertOnly": "the car's drive mode doesn't allow it",
  "carNotReady": "the car wasn't ready",
  "noGps": "it has no GPS",
  "fanMalfunction": "the comma's fan has a problem",
  "invalidLkasSetting": "the car's lane keeping setting is wrong for openpilot",
  "stockLkas": "the car's own lane keeping stepped in",
  "personalityChanged": "the following distance changed",
  "userBookmark": "a bookmark was saved",
  "userBookmarkNotPaired": "a bookmark was saved",
  "cruiseMismatch": "the car's cruise and openpilot disagreed, which is harmless",
}

DRIVER_INPUTS = (("steering", "you turned the wheel"), ("brake", "you pressed the brake"), ("gas", "you pressed the gas"))


def plain(name: str) -> str:
  if name in PLAIN:
    return PLAIN[name]
  words = re.sub(r"(?<!^)(?=[A-Z])", " ", name).lower()
  return f"of a {words} event"


def ago(seconds: float) -> str:
  s = max(0.0, seconds)
  if s < 10:
    return "just now"
  if s < 60:
    return f"{int(round(s / 5.0) * 5)} seconds ago"
  if s < 105:
    return "about a minute ago"
  return f"about {int(round(s / 60.0))} minutes ago"


@dataclass
class Drop:
  t: float
  what: str                  # "steering" or "openpilot"


@dataclass
class Alert:
  t: float
  text1: str
  text2: str
  name: str                  # event name from alertType ("steerSaturated/warning" -> "steerSaturated")


@dataclass(frozen=True)
class Cause:
  text: str
  by_driver: bool


@dataclass
class DriveLog:
  drops: deque = field(default_factory=lambda: deque(maxlen=50))
  alerts: deque = field(default_factory=lambda: deque(maxlen=50))
  events: deque = field(default_factory=lambda: deque(maxlen=400))      # (t, name, rank)
  inputs: deque = field(default_factory=lambda: deque(maxlen=4000))     # all three held for KEEP_S fit; (t, "steering" | "brake" | "gas")
  _noted: dict = field(default_factory=dict)   # input -> when last kept
  _lat: bool | None = None
  _enabled: bool | None = None
  _alert_key: tuple = ()

  # --- feeding ---------------------------------------------------------------
  def car(self, t: float, enabled: bool | None = None, lat_active: bool | None = None) -> None:
    if enabled is not None:
      if self._enabled and not enabled:
        self._add_drop(t, "openpilot")
      self._enabled = enabled
    if lat_active is not None:
      if self._lat and not lat_active:
        self._add_drop(t, "steering")
      self._lat = lat_active

  def _add_drop(self, t: float, what: str) -> None:
    # steering and openpilot often fall together; that is one drop, and openpilot is the bigger word
    if self.drops and t - self.drops[-1].t < 0.5:
      if what == "openpilot":
        self.drops[-1].what = "openpilot"
      return
    self.drops.append(Drop(t, what))

  def driver(self, t: float, steering: bool, brake: bool, gas: bool) -> None:
    for name, on in (("steering", steering), ("brake", brake), ("gas", gas)):
      if on and t - self._noted.get(name, -1e9) >= DRIVER_EVERY_S:
        self._noted[name] = t
        self.inputs.append((t, name))

  def onroad_events(self, t: float, events) -> None:
    """events: iterable of (name, flags) where flags has immediateDisable, softDisable, userDisable,
    overrideLateral, overrideLongitudinal (missing = False)."""
    for name, flags in events:
      self.events.append((t, name, _rank(name, flags)))

  def alert(self, t: float, text1: str, text2: str, alert_type: str) -> None:
    key = (text1, text2, alert_type)
    if key == self._alert_key:
      return
    self._alert_key = key
    if text1 or text2:
      self.alerts.append(Alert(t, text1, text2, (alert_type or "").split("/")[0]))

  def prune(self, now: float) -> None:
    for dq in (self.drops, self.alerts):
      while dq and now - dq[0].t > KEEP_S:
        dq.popleft()
    for dq in (self.events, self.inputs):
      while dq and now - dq[0][0] > KEEP_S:
        dq.popleft()

  # --- reading ---------------------------------------------------------------
  def cause(self, drop: Drop) -> Cause | None:
    best = None
    for t, name, rank in self.events:
      if drop.t - CAUSE_BEFORE_S <= t <= drop.t + CAUSE_AFTER_S and rank > 0:
        if best is None or rank > best[0]:
          best = (rank, name)
    if best is not None:
      return Cause(plain(best[1]), best[1] in DRIVER_EVENTS)
    seen = {name for t, name in self.inputs if drop.t - DRIVER_BEFORE_S <= t <= drop.t + DRIVER_AFTER_S}
    for name, text in DRIVER_INPUTS:
      if name in seen:
        return Cause(text, True)
    return None

  def lead_up(self, drop: Drop) -> str | None:
    """When Rich took over, what the car was complaining about just before (e.g. steerSaturated)."""
    best = None
    for t, name, rank in self.events:
      if drop.t - LEAD_UP_S <= t <= drop.t + CAUSE_AFTER_S and rank > 0 and name not in DRIVER_EVENTS:
        if best is None or rank > best[0]:
          best = (rank, name)
    return plain(best[1]) if best is not None else None

  def last_drop(self, now: float) -> Drop | None:
    recent = [d for d in self.drops if now - d.t <= KEEP_S]
    if not recent:
      return None
    for d in reversed(recent):
      if now - d.t > PREFER_CAR_CAUSE_S:
        break
      c = self.cause(d)
      if c is None or not c.by_driver:
        return d
    return recent[-1]

  def last_alert(self, now: float) -> Alert | None:
    for a in reversed(self.alerts):
      if now - a.t <= KEEP_S and a.name not in ("userBookmark", "userBookmarkNotPaired"):
        return a
    return None

  def explain_drop(self, now: float) -> str | None:
    d = self.last_drop(now)
    if d is None:
      return None
    who = "Steering let go" if d.what == "steering" else "openpilot disengaged"
    c = self.cause(d)
    if c is None:
      a = self._alert_near(d.t)
      if a is not None:
        return f"{who} {ago(now - d.t)}. The screen said: {_alert_words(a)}."
      return f"{who} {ago(now - d.t)}, and I didn't see a reason for it."
    if c.by_driver and (lead := self.lead_up(d)) is not None:
      return f"{who} {ago(now - d.t)} because {c.text}, right after {lead}."
    return f"{who} {ago(now - d.t)} because {c.text}."

  def explain_alert(self, now: float) -> str | None:
    a = self.last_alert(now)
    if a is None:
      return None
    s = f"{ago(now - a.t).capitalize()} the screen said: {_alert_words(a)}."
    if a.name in PLAIN:
      s += f" That means {PLAIN[a.name]}."
    return s

  def explain(self, now: float, kind: str) -> str:
    self.prune(now)
    if kind == "drop":
      return self.explain_drop(now) or "Nothing's let go in the last ten minutes."
    if kind == "alert":
      return self.explain_alert(now) or "I haven't seen an alert in the last ten minutes."
    d = self.last_drop(now)
    a = self.last_alert(now)
    if d is not None and (a is None or d.t >= a.t - CAUSE_BEFORE_S):
      return self.explain_drop(now) or ""
    if a is not None:
      return self.explain_alert(now) or ""
    return "Nothing's happened in the last ten minutes."

  def _alert_near(self, t: float) -> Alert | None:
    for a in reversed(self.alerts):
      if t - CAUSE_BEFORE_S <= a.t <= t + 2.0:
        return a
    return None


def _rank(name: str, flags: dict) -> int:
  if name in QUIET:
    return 0
  if flags.get("immediateDisable"):
    return 5
  if flags.get("softDisable"):
    return 4
  if flags.get("userDisable"):
    return 3
  if flags.get("overrideLateral") or flags.get("overrideLongitudinal"):
    return 2
  return 1 if name in PLAIN else 0


def _alert_words(a: Alert) -> str:
  parts = [p.strip().rstrip(".!") for p in (a.text1, a.text2) if p and p.strip()]
  return ", ".join(parts).replace("\n", " ")


FLAG_NAMES = ("immediateDisable", "softDisable", "userDisable", "overrideLateral", "overrideLongitudinal")


def from_capnp(events) -> list[tuple[str, dict]]:
  """onroadEvents / onroadEventsSP message events -> (name, flags). Never raises."""
  out = []
  try:
    for e in events:
      try:
        out.append((str(e.name), {k: bool(getattr(e, k, False)) for k in FLAG_NAMES}))
      except Exception:
        continue
  except Exception:
    pass
  return out
