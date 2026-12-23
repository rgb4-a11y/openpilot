"""sunnylink must never see or touch Kestrel's settings. Every setting here is fake: nothing real is read or written."""
import base64
import json
from types import SimpleNamespace
from unittest import mock

from openpilot.common.test import OpenpilotTestCase
from openpilot.sunnypilot.sunnylink.athena import sunnylinkd
from openpilot.sunnypilot.sunnylink.backups import manager

SETTINGS = {
  "KestrelHAToken": "secret-token", "KestrelHAUrl": "https://home.invalid", "KestrelGateEnabled": "1",
  "KestrelGateSpeakers": "rich", "KestrelSomethingNew": "1", "CameraOffset": "-0.04", "SpeedLimitOffset": "5",
}


class FakeParams:
  def all_keys(self, flag=None):
    return [k.encode() for k in SETTINGS]

  def get_type(self, key):
    return SimpleNamespace(value=0)

  def get(self, key, **kwargs):
    return None

  def put(self, *args, **kwargs):
    pass


def fake_read(key, params=None, get_default=False):
  return SETTINGS[key].encode()


def b64(text):
  return base64.b64encode(text.encode()).decode()


class TestKestrelPrivate(OpenpilotTestCase):
  def setup_method(self):
    self.saved = {}

    def save(key, value, compression=False):
      self.saved[key] = value
    self.patches = [mock.patch.object(sunnylinkd, "Params", FakeParams), mock.patch.object(sunnylinkd, "params", FakeParams())]
    for module in (sunnylinkd, manager):
      self.patches += [mock.patch.object(module, "get_param_as_byte", fake_read),
                       mock.patch.object(module, "save_param_from_base64_encoded_string", save)]
    for p in self.patches:
      p.start()
    self.backups = manager.BackupManagerSP.__new__(manager.BackupManagerSP)
    self.backups.params = FakeParams()

  def teardown_method(self):
    for p in self.patches:
      p.stop()

  def test_not_listed(self):
    assert sunnylinkd.getParamsAllKeys() == ["CameraOffset", "SpeedLimitOffset"]

  def test_not_readable(self):
    for compression in (False, True):
      out = sunnylinkd.getParams(list(SETTINGS), compression)
      assert set(out) == {"CameraOffset", "SpeedLimitOffset", "params"}
      assert {p["key"] for p in json.loads(out["params"])} == {"CameraOffset", "SpeedLimitOffset"}

  def test_other_settings_still_readable(self):
    assert sunnylinkd.getParams(["CameraOffset"])["CameraOffset"] == b64("-0.04")

  def test_not_writable(self):
    sunnylinkd.saveParams({k: b64("x") for k in [*SETTINGS, "kestrelHAUrl"]})
    assert set(self.saved) == {"CameraOffset", "SpeedLimitOffset"}

  def test_not_backed_up(self):
    assert self.backups._collect_config_data() == {"CameraOffset": b64("-0.04"), "SpeedLimitOffset": b64("5")}

  def test_not_restored(self):
    self.backups._apply_config({k: b64("x") for k in [*SETTINGS, "KESTRELHAURL", "kestrelgateenabled"]})
    assert set(self.saved) == {"CameraOffset", "SpeedLimitOffset"}
