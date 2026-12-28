"""Minimal Home Assistant client for Kestrel's car turns: the Assist pipeline over websocket, TTS over REST.

The comma calls OUT to HA (it sits behind the phone's NAT), so it cannot be a Wyoming satellite.
Instead it drives assist_pipeline/run directly, in two halves:
  1. stt only:          car audio -> Kestrel pipeline STT (Speaker Gate lives here) -> transcript
  2. intent only:       gated text -> Kestrel conversation agent -> reply text
then tts_get_url asks for the reply as 16 kHz mono WAV in the pipeline's own voice.
Splitting the run is what lets the car catch speed commands before Kestrel sees them.
"""
import io
import json
import queue
import ssl
import time
import wave
from dataclasses import dataclass

import requests
import websocket

SAMPLE_RATE = 16000


class HAError(Exception):
  pass


@dataclass
class IntentReply:
  speech: str
  conversation_id: str | None
  continue_conversation: bool


class HAClient:
  def __init__(self, base_url: str, token: str, pipeline_id: str | None = None, timeout: float = 10.0):
    self.base = base_url.rstrip("/")
    self.token = token
    self.pipeline_id = pipeline_id or None
    self.timeout = timeout
    self._pipeline: dict | None = None
    self.sent_bytes = 0   # mic audio the last run was given
    self.last_stt_engine: str | None = None   # what the last run's stt-start named (bench check reads it)

  # --- websocket plumbing ---------------------------------------------------
  def _connect(self) -> "websocket.WebSocket":
    url = self.base.replace("https://", "wss://").replace("http://", "ws://") + "/api/websocket"
    ws = websocket.create_connection(url, timeout=self.timeout, sslopt={"cert_reqs": ssl.CERT_REQUIRED})
    msg = json.loads(ws.recv())
    if msg.get("type") != "auth_required":
      ws.close()
      raise HAError(f"unexpected hello: {msg.get('type')}")
    ws.send(json.dumps({"type": "auth", "access_token": self.token}))
    msg = json.loads(ws.recv())
    if msg.get("type") != "auth_ok":
      ws.close()
      raise HAError("auth failed")
    return ws

  @staticmethod
  def _call(ws, mid: int, payload: dict) -> dict:
    ws.send(json.dumps({"id": mid, **payload}))
    while True:
      msg = json.loads(ws.recv())
      if msg.get("id") == mid and msg.get("type") == "result":
        if not msg.get("success"):
          raise HAError(str(msg.get("error")))
        return msg.get("result") or {}

  def pipeline(self) -> dict:
    """Kestrel pipeline config (cached): which pipeline, its TTS engine, voice and language."""
    if self._pipeline is not None:
      return self._pipeline
    ws = self._connect()
    try:
      pid = self.pipeline_id
      if not pid:
        pid = self._call(ws, 1, {"type": "assist_pipeline/pipeline/list"}).get("preferred_pipeline")
      self._pipeline = self._call(ws, 2, {"type": "assist_pipeline/pipeline/get", "pipeline_id": pid})
    finally:
      ws.close()
    return self._pipeline

  def _events(self, ws, mid: int, deadline: float):
    while time.monotonic() < deadline:
      ws.settimeout(0.05)  # short, so queued mic audio is forwarded every ~50 ms
      try:
        raw = ws.recv()
      except websocket.WebSocketTimeoutException:
        yield None
        continue
      msg = json.loads(raw)
      if msg.get("id") != mid:
        continue
      if msg.get("type") == "result" and not msg.get("success"):
        raise HAError(str(msg.get("error")))
      if msg.get("type") == "event":
        ev = msg["event"]
        if ev.get("type") == "error":
          raise HAError(f"{ev['data'].get('code')}: {ev['data'].get('message')}")
        yield ev
    raise HAError("timeout")

  # --- the two halves of a turn ---------------------------------------------
  def transcribe(self, audio: "queue.Queue[bytes | None]", max_seconds: float = 12.0,
                 require_stt: str | None = None, quiet_s: float | None = None) -> str:
    """Stream PCM chunks from `audio` (None ends it) into the pipeline's STT. Returns the raw transcript,
    still carrying any Speaker Gate tag.

    require_stt: the STT engine HA must report in this run's stt-start event (e.g. "stt.speaker_gate").
    The car trusts untagged text as Rich only because Speaker Gate withholds everyone else; if the
    pipeline's STT were ever changed to a plain engine, untagged text would no longer mean Rich. So a
    run whose stt-start names any other engine, or that never says, raises instead of returning text.

    quiet_s: listening for an objection. The mic closes after this long unless he has started talking
    (max_seconds is then the limit). A run that ends without a transcript raises instead of returning "",
    which has to mean that he said nothing."""
    pid = self.pipeline()["id"]
    ws = self._connect()
    try:
      ws.send(json.dumps({"id": 1, "type": "assist_pipeline/run", "start_stage": "stt", "end_stage": "stt",
                          "input": {"sample_rate": SAMPLE_RATE}, "pipeline": pid, "timeout": max_seconds + 10}))
      deadline = time.monotonic() + max_seconds + 15
      handler = None
      engine = None
      self.last_stt_engine = None
      sending = True
      opened = time.monotonic()
      audio_deadline = opened + (max_seconds if quiet_s is None else min(quiet_s, max_seconds))
      self.sent_bytes = 0
      events = self._events(ws, 1, deadline)
      for ev in events:
        if ev is not None:
          t = ev["type"]
          if t == "run-start":
            handler = ev["data"]["runner_data"]["stt_binary_handler_id"]
          elif t == "stt-start":
            engine = (ev.get("data") or {}).get("engine")
            self.last_stt_engine = engine
          elif t == "stt-vad-start":
            audio_deadline = opened + max_seconds
          elif t == "stt-vad-end":
            sending = False
          elif t == "stt-end":
            if require_stt and engine != require_stt:
              raise HAError(f"stt engine {engine!r} is not {require_stt!r}; refusing the transcript")
            return (ev["data"].get("stt_output") or {}).get("text", "")
          elif t == "run-end":
            if quiet_s is not None:
              raise HAError("the run ended without a transcript")
            return ""
        if handler is not None and sending:
          ws.settimeout(self.timeout)   # a weak signal may take longer than the 50 ms used for listening
          # forward everything queued so far
          while True:
            try:
              chunk = audio.get_nowait()
            except queue.Empty:
              break
            if chunk is None or time.monotonic() > audio_deadline:
              sending = False
              break
            ws.send_binary(bytes([handler]) + chunk)
            self.sent_bytes += len(chunk)
          if not sending:
            ws.send_binary(bytes([handler]))  # end of audio
      return ""
    finally:
      ws.close()

  def converse(self, text: str, conversation_id: str | None) -> IntentReply:
    pid = self.pipeline()["id"]
    ws = self._connect()
    try:
      payload = {"type": "assist_pipeline/run", "start_stage": "intent", "end_stage": "intent",
                 "input": {"text": text}, "pipeline": pid, "timeout": 60}
      if conversation_id:
        payload["conversation_id"] = conversation_id
      ws.send(json.dumps({"id": 1, **payload}))
      for ev in self._events(ws, 1, time.monotonic() + 65):
        if ev is not None and ev["type"] == "intent-end":
          out = ev["data"].get("intent_output") or {}
          speech = (((out.get("response") or {}).get("speech") or {}).get("plain") or {}).get("speech", "")
          return IntentReply(speech, out.get("conversation_id"), bool(out.get("continue_conversation")))
        if ev is not None and ev["type"] == "run-end":
          break
      return IntentReply("", conversation_id, False)
    finally:
      ws.close()

  def run_script(self, name: str, data: dict | None = None) -> dict:
    """Run one of the house's own scripts and return what it answers with."""
    r = requests.post(f"{self.base}/api/services/script/{name}?return_response", timeout=self.timeout,
                      headers={"Authorization": f"Bearer {self.token}"}, json=data or {})
    r.raise_for_status()
    out = r.json().get("service_response")
    return out if isinstance(out, dict) else {}

  def home_position(self) -> tuple[float, float]:
    r = requests.get(f"{self.base}/api/states/zone.home", timeout=self.timeout,
                     headers={"Authorization": f"Bearer {self.token}"})
    r.raise_for_status()
    a = r.json()["attributes"]
    return float(a["latitude"]), float(a["longitude"])

  def speak_on_phone(self, service: str, text: str) -> None:
    """Have Rich's Android phone say it, so it comes out of the car when the phone is connected to it.

    The phone's own TTS voice, on its media stream (the app's default). HA answering 200 means it took
    the message, not that the phone spoke."""
    r = requests.post(f"{self.base}/api/services/notify/{service}", timeout=self.timeout,
                      headers={"Authorization": f"Bearer {self.token}"},
                      json={"message": "TTS", "data": {"tts_text": text, "ttl": 0, "priority": "high"}})
    r.raise_for_status()

  def speak_wav(self, text: str) -> bytes:
    """Reply audio in Kestrel's own pipeline voice, as 16 kHz mono 16-bit WAV."""
    p = self.pipeline()
    options = {"preferred_format": "wav", "preferred_sample_rate": SAMPLE_RATE,
               "preferred_sample_channels": 1, "preferred_sample_bytes": 2}
    if p.get("tts_voice"):
      options["voice"] = p["tts_voice"]
    headers = {"Authorization": f"Bearer {self.token}"}
    with requests.Session() as s:   # one connection for both requests: a TLS handshake less on the phone's signal
      r = s.post(f"{self.base}/api/tts_get_url", headers=headers, timeout=self.timeout,
                 json={"engine_id": p["tts_engine"], "message": text,
                       "language": p.get("tts_language"), "options": options})
      r.raise_for_status()
      path = r.json().get("path") or r.json()["url"]
      url = path if path.startswith("http") else self.base + path
      a = s.get(url, headers=headers, timeout=30)
      a.raise_for_status()
    return fix_wav(a.content)


def fix_wav(raw: bytes) -> bytes:
  """Give a WAV a header whose sizes match the bytes actually received.

  HA's Kokoro TTS streams its WAV, so the RIFF and data sizes are placeholders (0xFFFFFFFF). Python's
  wave module trusts them: the reply read as 37 hours long, kestreld slept that long and soundd refused
  it as over a minute. Unknown layouts are returned unchanged."""
  if len(raw) < 12 or raw[:4] != b"RIFF" or raw[8:12] != b"WAVE":
    return raw
  pos, fmt = 12, None
  while pos + 8 <= len(raw):
    cid, size = raw[pos:pos + 4], int.from_bytes(raw[pos + 4:pos + 8], "little")
    body = pos + 8
    if cid == b"fmt ":
      fmt = raw[body:body + size]
    elif cid == b"data":
      if fmt is None or len(fmt) < 16 or int.from_bytes(fmt[0:2], "little") != 1:
        return raw  # not plain PCM
      channels = int.from_bytes(fmt[2:4], "little")
      rate = int.from_bytes(fmt[4:8], "little")
      width = int.from_bytes(fmt[14:16], "little") // 8
      data = raw[body:body + size] if size < len(raw) - body else raw[body:]
      frame = channels * width
      if frame <= 0:
        return raw
      data = data[:len(data) - len(data) % frame]
      out = io.BytesIO()
      with wave.open(out, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes(data)
      return out.getvalue()
    pos = body + size + (size & 1)
  return raw
