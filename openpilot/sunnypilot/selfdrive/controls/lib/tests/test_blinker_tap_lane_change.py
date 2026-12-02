"""rbpilot: tap the signal = lane change, lock it = stay in lane and plan the turn."""
from opendbc.car.structs import car
from openpilot.cereal import custom, log
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase

from openpilot.selfdrive.controls.lib.desire_helper import DesireHelper, LaneChangeState

BlinkerLever = custom.CarStateSP.BlinkerLever


def cs(v_mph, left=False, right=False, bsm_left=False, bsm_right=False):
  c = car.CarState.new_message()
  c.vEgo = v_mph * CV.MPH_TO_MS
  c.leftBlinker, c.rightBlinker = left, right
  c.leftBlindspot, c.rightBlindspot = bsm_left, bsm_right
  return c


def sp(left=BlinkerLever.none, right=BlinkerLever.none):
  s = custom.CarStateSP.new_message()
  s.leftBlinkerLever, s.rightBlinkerLever = left, right
  return s


class TestBlinkerTapLaneChange(OpenpilotTestCase):
  def setUp(self):
    params = Params()
    params.put_bool("BlinkerTapLaneChange", True)
    params.put("AutoLaneChangeTimer", 0)  # Nudge: a tap must still change lanes without a nudge
    params.put_bool("LaneTurnDesire", False)
    self.dh = DesireHelper()

  def step(self, carstate, carstate_sp, n=1, prob=0.0):
    for _ in range(n):
      self.dh.update(carstate, True, prob, False, False, carstate_sp)

  def test_tap_changes_lanes_without_nudge(self):
    self.step(cs(45, left=True), sp(left=BlinkerLever.pending), n=3)
    assert self.dh.lane_change_state == LaneChangeState.preLaneChange
    self.step(cs(45, left=True), sp(left=BlinkerLever.tap))
    assert self.dh.lane_change_state == LaneChangeState.laneChangeStarting
    assert self.dh.desire == log.Desire.laneChangeLeft

  def test_one_lane_change_per_tap(self):
    self.step(cs(45, right=True), sp(right=BlinkerLever.pending))
    self.step(cs(45, right=True), sp(right=BlinkerLever.tap), n=20, prob=0.5)
    assert self.dh.lane_change_state == LaneChangeState.laneChangeStarting
    # lane change done, lamps still flashing: no second lane change
    self.step(cs(45, right=True), sp(right=BlinkerLever.tap), n=20, prob=0.0)
    assert self.dh.lane_change_state == LaneChangeState.off
    # a second tap starts another
    self.step(cs(45, right=True), sp(right=BlinkerLever.pending))
    self.step(cs(45, right=True), sp(right=BlinkerLever.tap))
    assert self.dh.lane_change_state == LaneChangeState.laneChangeStarting

  def test_hold_stays_in_lane(self):
    Params().put("AutoLaneChangeTimer", 1)  # even with Nudgeless set
    self.dh = DesireHelper()
    self.step(cs(55, left=True), sp(left=BlinkerLever.pending))
    self.step(cs(55, left=True), sp(left=BlinkerLever.hold), n=100)
    assert self.dh.lane_change_state == LaneChangeState.off
    assert self.dh.desire == log.Desire.none

  def test_hold_plans_turn_below_turn_speed(self):
    self.step(cs(12, right=True), sp(right=BlinkerLever.hold))
    assert self.dh.desire == log.Desire.turnRight
    self.step(cs(30, right=True), sp(right=BlinkerLever.hold))
    assert self.dh.desire == log.Desire.none

  def test_tap_never_turns(self):
    self.step(cs(12, left=True), sp(left=BlinkerLever.tap), n=5)
    assert self.dh.desire == log.Desire.none
    assert self.dh.lane_change_state == LaneChangeState.off

  def test_blindspot_blocks_tap(self):
    self.step(cs(45, left=True, bsm_left=True), sp(left=BlinkerLever.pending))
    self.step(cs(45, left=True, bsm_left=True), sp(left=BlinkerLever.tap), n=20)
    assert self.dh.lane_change_state == LaneChangeState.preLaneChange
    # blind spot clears while still flashing: go
    self.step(cs(45, left=True), sp(left=BlinkerLever.tap))
    assert self.dh.lane_change_state == LaneChangeState.laneChangeStarting

  def test_unknown_lever_keeps_stock_behavior(self):
    # Nudge mode, car without lever info: waits for a nudge like stock
    self.step(cs(45, left=True), sp(BlinkerLever.unknown, BlinkerLever.unknown), n=20)
    assert self.dh.lane_change_state == LaneChangeState.preLaneChange

  def test_toggle_off_keeps_stock_behavior(self):
    Params().put_bool("BlinkerTapLaneChange", False)
    self.dh = DesireHelper()
    self.step(cs(45, left=True), sp(left=BlinkerLever.tap), n=20)
    assert self.dh.lane_change_state == LaneChangeState.preLaneChange
