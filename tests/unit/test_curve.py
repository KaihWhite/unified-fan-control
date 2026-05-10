import pytest

from nvidia_fan_control.curve import interpolate


def test_below_first_anchor_returns_first_duty():
    anchors = [(40, 30), (60, 50), (75, 80), (85, 100)]
    assert interpolate(anchors, 20) == 30
    assert interpolate(anchors, 40) == 30


def test_above_last_anchor_returns_last_duty():
    anchors = [(40, 30), (60, 50), (75, 80), (85, 100)]
    assert interpolate(anchors, 85) == 100
    assert interpolate(anchors, 200) == 100


def test_exact_anchor_returns_that_duty():
    anchors = [(40, 30), (60, 50), (75, 80), (85, 100)]
    assert interpolate(anchors, 60) == 50
    assert interpolate(anchors, 75) == 80


def test_midpoint_interpolation():
    anchors = [(40, 30), (60, 50)]
    # Halfway between 40 and 60: temp = 50 → duty = 40
    assert interpolate(anchors, 50) == 40


def test_linear_interpolation_rounded_to_int():
    anchors = [(0, 0), (100, 100)]
    # temp=33 → duty=33
    assert interpolate(anchors, 33) == 33
    # temp=33.7 → duty=34 (round-half-even Python default; 34 either way here)
    assert interpolate(anchors, 33.7) == 34


def test_single_anchor_always_returns_that_duty():
    anchors = [(50, 75)]
    assert interpolate(anchors, 0) == 75
    assert interpolate(anchors, 50) == 75
    assert interpolate(anchors, 100) == 75


def test_empty_anchors_raises():
    with pytest.raises(ValueError):
        interpolate([], 50)


def test_steep_slope_no_overflow():
    anchors = [(50, 0), (50.001, 100)]
    assert interpolate(anchors, 50.0005) == 50  # midpoint
