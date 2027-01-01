"""sunnylink must never get a recording: no file, no live video, no microphone. Nothing real is sent or read."""
import json
from types import SimpleNamespace
from unittest import mock

from openpilot.common.test import OpenpilotTestCase
from openpilot.sunnypilot.sunnylink import utils
from openpilot.sunnypilot.sunnylink.athena import sunnylinkd
from openpilot.system.athena import athenad
from openpilot.system.athena.rpc import METHOD_NOT_FOUND, dumps_call, handle

URL = "https://example.invalid/x"
FILE = "00000051--1a85309007--5/dcamera.hevc"


def call(method, params=None):
  return json.loads(handle(dumps_call(method, params, 1)))


class TestRecordingsPrivate(OpenpilotTestCase):
  def setup_method(self):
    self.methods = dict(sunnylinkd.dispatcher)
    self.queue = mock.patch.object(athenad, "upload_queue")
    self.upload_queue = self.queue.start()

  def teardown_method(self):
    self.queue.stop()
    sunnylinkd.dispatcher.clear()
    dict.update(sunnylinkd.dispatcher, self.methods)

  def test_the_commands_exist_upstream(self):
    """If upstream renames one, the block must follow."""
    assert set(sunnylinkd.RECORDING_METHODS) <= set(self.methods)

  def test_no_new_command_slips_by(self):
    """A new upstream command that sends files or video must be looked at before sunnylink gets it."""
    sunnylinkd.block_recordings()
    words = ("upload", "stream", "clip", "file", "camera", "video", "audio", "snapshot", "record")
    left = {m for m in sunnylinkd.dispatcher if any(w in m.lower() for w in words)}
    assert left == {"toggleLogUpload", "listUploadQueue", "cancelUpload"}

  def test_files_and_streams_refused(self):
    sunnylinkd.block_recordings()
    calls = {"uploadFileToUrl": {"fn": FILE, "url": URL, "headers": {}},
             "uploadFilesToUrls": {"files_data": [{"fn": FILE, "url": URL, "headers": {}}]},
             "listDataDirectory": {}, "startStream": {"sdp": "x", "enabled": True}}
    for method, params in calls.items():
      assert call(method, params)["error"]["code"] == METHOD_NOT_FOUND, method
    self.upload_queue.put_nowait.assert_not_called()

  def test_no_live_sound_or_video(self):
    sunnylinkd.block_recordings()
    with mock.patch.object(athenad, "getMessage", return_value={"ok": 1}) as get:
      for service in ("rawAudioData", "cabinEncodeData", "qNarrowRoadEncodeData", "livestreamCabinEncodeData", "thumbnail"):
        assert "error" in call("getMessage", {"service": service}), service
      get.assert_not_called()
      assert call("getMessage", {"service": "deviceState", "timeout": 5})["result"] == {"ok": 1}
      get.assert_called_once_with("deviceState", 5)

  def test_session_blocks_before_it_connects(self):
    def connect(*args, **kwargs):
      assert "uploadFileToUrl" not in sunnylinkd.dispatcher
      raise ConnectionError
    with mock.patch.object(sunnylinkd, "create_connection", side_effect=connect) as c, mock.patch.object(sunnylinkd, "die_with_parent"), \
         mock.patch.object(sunnylinkd, "SunnylinkApi"):
      with self.assertRaises(SystemExit):
        sunnylinkd.run_session("wss://example.invalid", 0)
      c.assert_called_once()

  def test_settings_cannot_open_it_again(self):
    saved = []
    with mock.patch.object(sunnylinkd, "save_param_from_base64_encoded_string", lambda k, v, c: saved.append(k)), \
         mock.patch.object(sunnylinkd, "params", mock.MagicMock()):
      sunnylinkd.saveParams({"EnableSunnylinkUploader": "MQ==", "AthenadUploadQueue": "W10=", "CameraOffset": "MA=="})
    assert saved == ["CameraOffset"]

  def test_sunnylink_uploader_never_runs(self):
    everything_on = SimpleNamespace(get_bool=lambda k: k != "NetworkMetered", get=lambda k: "abc")
    assert utils.use_sunnylink_uploader(everything_on) is False
