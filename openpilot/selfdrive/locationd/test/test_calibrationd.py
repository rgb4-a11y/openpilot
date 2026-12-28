import random

import numpy as np

from openpilot.common.test import OpenpilotTestCase
import openpilot.cereal.messaging as messaging
from openpilot.cereal import log
from openpilot.common.params import Params
from openpilot.selfdrive.locationd.calibrationd import Calibrator, INPUTS_NEEDED, INPUTS_WANTED, BLOCK_SIZE, MIN_SPEED_FILTER, \
                                                         MAX_YAW_RATE_FILTER, SMOOTH_CYCLES, HEIGHT_INIT, MAX_ALLOWED_PITCH_SPREAD, MAX_ALLOWED_YAW_SPREAD, \
                                                         MOUNT_MOVED_YAW


def process_messages(c, cam_odo_calib, cycles,
                     cam_odo_speed=MIN_SPEED_FILTER + 1,
                     carstate_speed=MIN_SPEED_FILTER + 1,
                     cam_odo_yr=0.0,
                     cam_odo_speed_std=1e-3,
                     cam_odo_height_std=1e-3):
  old_rpy_weight_prev = 0.0
  for _ in range(cycles):
    assert (old_rpy_weight_prev - c.old_rpy_weight < 1/SMOOTH_CYCLES + 1e-3)
    old_rpy_weight_prev = c.old_rpy_weight
    c.handle_v_ego(carstate_speed)
    c.handle_cam_odom([cam_odo_speed,
                       np.sin(cam_odo_calib[2]) * cam_odo_speed,
                       -np.sin(cam_odo_calib[1]) * cam_odo_speed],
                        [0.0, 0.0, cam_odo_yr],
                        [0.0, 0.0, 0.0],
                        [cam_odo_speed_std, cam_odo_speed_std, cam_odo_speed_std],
                        [0.0, 0.0, HEIGHT_INIT.item()],
                        [cam_odo_height_std, cam_odo_height_std, cam_odo_height_std])

class TestCalibrationd(OpenpilotTestCase):

  def test_read_saved_params(self):
    msg = messaging.new_message('extrinsicsCalibration')
    msg.extrinsicsCalibration.validBlocks = random.randint(1, 10)
    msg.extrinsicsCalibration.rpyCalib = [random.random() for _ in range(3)]
    msg.extrinsicsCalibration.height = [random.random() for _ in range(1)]
    Params().put("CalibrationParams", msg.to_bytes(), block=True)
    c = Calibrator(param_put=True)

    np.testing.assert_allclose(msg.extrinsicsCalibration.rpyCalib, c.rpy)
    np.testing.assert_allclose(msg.extrinsicsCalibration.height, c.height)
    assert msg.extrinsicsCalibration.validBlocks == c.valid_blocks


  def test_calibration_basics(self):
    c = Calibrator(param_put=False)
    process_messages(c, [0.0, 0.0, 0.0], BLOCK_SIZE * (INPUTS_WANTED + 1))
    assert c.valid_blocks == INPUTS_WANTED
    np.testing.assert_allclose(c.rpy, np.zeros(3))
    np.testing.assert_allclose(c.height, HEIGHT_INIT)
    c.reset()


  def test_calibration_low_speed_reject(self):
    c = Calibrator(param_put=False)
    process_messages(c, [0.0, 0.0, 0.0], BLOCK_SIZE * INPUTS_WANTED, cam_odo_speed=MIN_SPEED_FILTER - 1)
    process_messages(c, [0.0, 0.0, 0.0], BLOCK_SIZE * INPUTS_WANTED, carstate_speed=MIN_SPEED_FILTER - 1)
    assert c.valid_blocks == 0
    np.testing.assert_allclose(c.rpy, np.zeros(3))
    np.testing.assert_allclose(c.height, HEIGHT_INIT)


  def test_calibration_yaw_rate_reject(self):
    c = Calibrator(param_put=False)
    process_messages(c, [0.0, 0.0, 0.0], BLOCK_SIZE * INPUTS_WANTED, cam_odo_yr=MAX_YAW_RATE_FILTER)
    assert c.valid_blocks == 0
    np.testing.assert_allclose(c.rpy, np.zeros(3))
    np.testing.assert_allclose(c.height, HEIGHT_INIT)


  def test_calibration_speed_std_reject(self):
    c = Calibrator(param_put=False)
    process_messages(c, [0.0, 0.0, 0.0], BLOCK_SIZE * INPUTS_WANTED, cam_odo_speed_std=1e3)
    assert c.valid_blocks == INPUTS_NEEDED
    np.testing.assert_allclose(c.rpy, np.zeros(3))


  def test_calibration_speed_std_height_reject(self):
    c = Calibrator(param_put=False)
    process_messages(c, [0.0, 0.0, 0.0], BLOCK_SIZE * INPUTS_WANTED, cam_odo_height_std=1e3)
    assert c.valid_blocks == INPUTS_NEEDED
    np.testing.assert_allclose(c.rpy, np.zeros(3))


  def test_calibration_auto_reset(self):
    c = Calibrator(param_put=False)
    process_messages(c, [0.0, 0.0, 0.0], BLOCK_SIZE * (INPUTS_NEEDED + 1))
    assert c.valid_blocks == INPUTS_NEEDED
    np.testing.assert_allclose(c.rpy, [0.0, 0.0, 0.0], atol=1e-3)
    process_messages(c, [0.0, MAX_ALLOWED_PITCH_SPREAD*0.9, MOUNT_MOVED_YAW*0.9], BLOCK_SIZE + 10)
    assert c.valid_blocks == INPUTS_NEEDED + 1
    assert c.cal_status == log.ExtrinsicsCalibration.Status.calibrated

    c = Calibrator(param_put=False)
    process_messages(c, [0.0, 0.0, 0.0], BLOCK_SIZE * (INPUTS_NEEDED + 1))
    assert c.valid_blocks == INPUTS_NEEDED
    np.testing.assert_allclose(c.rpy, [0.0, 0.0, 0.0])
    process_messages(c, [0.0, MAX_ALLOWED_PITCH_SPREAD*1.1, 0.0], BLOCK_SIZE + 10)
    assert c.valid_blocks == 0
    assert c.cal_status == log.ExtrinsicsCalibration.Status.recalibrating
    np.testing.assert_allclose(c.rpy, [0.0, MAX_ALLOWED_PITCH_SPREAD*1.1, 0.0], atol=1e-2)

    c = Calibrator(param_put=False)
    process_messages(c, [0.0, 0.0, 0.0], BLOCK_SIZE * (INPUTS_NEEDED + 1))
    assert c.valid_blocks == INPUTS_NEEDED
    np.testing.assert_allclose(c.rpy, [0.0, 0.0, 0.0])
    process_messages(c, [0.0, 0.0, MAX_ALLOWED_YAW_SPREAD*1.1], BLOCK_SIZE + 10)
    assert c.valid_blocks == 0
    assert c.cal_status == log.ExtrinsicsCalibration.Status.recalibrating
    np.testing.assert_allclose(c.rpy, [0.0, 0.0, MAX_ALLOWED_YAW_SPREAD*1.1], atol=1e-2)

  def _saved(self, yaw_deg):
    msg = messaging.new_message('extrinsicsCalibration')
    msg.extrinsicsCalibration.validBlocks = INPUTS_WANTED
    msg.extrinsicsCalibration.rpyCalib = [0.0, 0.0, float(np.radians(yaw_deg))]
    msg.extrinsicsCalibration.height = HEIGHT_INIT.tolist()
    Params().put("CalibrationParams", msg.to_bytes(), block=True)
    c = Calibrator(param_put=True)
    c.param_put = False
    assert c.cal_status == log.ExtrinsicsCalibration.Status.calibrated
    return c

  def _drive_at(self, c, yaw_deg, cycles):
    # the camera sees its real yaw relative to the calibration in use
    for _ in range(cycles):
      process_messages(c, [0.0, 0.0, np.radians(yaw_deg) - c.get_smooth_rpy()[2]], 1)

  def test_mount_moved_past_yaw_limit(self):
    # 2026-12-28 drive 42: saved -2.87 deg, device reseated at about -4.9
    c = self._saved(-2.87)
    self._drive_at(c, -4.9, BLOCK_SIZE)
    assert c.cal_status == log.ExtrinsicsCalibration.Status.recalibrating
    assert c.valid_blocks == 0
    # out of range for good: ends as invalid, never as calibrated
    self._drive_at(c, -4.9, BLOCK_SIZE * INPUTS_NEEDED)
    assert c.cal_status == log.ExtrinsicsCalibration.Status.invalid
    # and stays invalid, however far past the limit it is
    for yaw in (-4.9, -5.6, -4.6, -6.5):
      for _ in range(4):
        self._drive_at(c, yaw, BLOCK_SIZE // 2)
        assert c.cal_status == log.ExtrinsicsCalibration.Status.invalid

  def test_mount_moved_within_limits_recalibrates(self):
    for start, new in ((-2.87, -1.5), (0.0, 1.5), (2.0, 0.0)):
      c = self._saved(start)
      self._drive_at(c, new, BLOCK_SIZE)
      assert c.cal_status == log.ExtrinsicsCalibration.Status.recalibrating
      self._drive_at(c, new, BLOCK_SIZE * INPUTS_NEEDED + 1)
      assert c.cal_status == log.ExtrinsicsCalibration.Status.calibrated
      np.testing.assert_allclose(c.rpy[2], np.radians(new), atol=np.radians(0.05))

  def test_normal_yaw_noise_keeps_calibration(self):
    c = self._saved(-2.87)
    for i in range(20):
      self._drive_at(c, -2.87 + (0.5 if i % 2 else -0.5), BLOCK_SIZE)
      assert c.cal_status == log.ExtrinsicsCalibration.Status.calibrated

  def test_mount_straightened_after_invalid(self):
    c = self._saved(-2.87)
    self._drive_at(c, -4.9, BLOCK_SIZE * (INPUTS_NEEDED + 1))
    assert c.cal_status == log.ExtrinsicsCalibration.Status.invalid
    self._drive_at(c, -1.0, BLOCK_SIZE)
    assert c.cal_status == log.ExtrinsicsCalibration.Status.recalibrating
    self._drive_at(c, -1.0, BLOCK_SIZE * INPUTS_NEEDED + 1)
    assert c.cal_status == log.ExtrinsicsCalibration.Status.calibrated

  def test_nan_odometry_is_not_a_move(self):
    c = self._saved(-0.5)
    process_messages(c, [0.0, 0.0, float("nan")], BLOCK_SIZE)
    assert c.cal_status == log.ExtrinsicsCalibration.Status.calibrated
