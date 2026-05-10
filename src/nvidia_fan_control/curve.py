"""Linear interpolation between (temp_c, duty_pct) anchor points."""
from __future__ import annotations


Anchor = tuple[float, int]


def interpolate(anchors: list[Anchor], temp: float) -> int:
    """Return the duty % for ``temp`` given a sorted list of anchors.

    Below the first anchor, returns the first anchor's duty.
    Above the last anchor, returns the last anchor's duty.
    Between anchors, linearly interpolates and rounds to the nearest int.

    Anchors are assumed to be strictly monotonically increasing in temp.
    Validation of that invariant is the config loader's responsibility.
    """
    if not anchors:
        raise ValueError("anchors must be non-empty")

    if temp <= anchors[0][0]:
        return anchors[0][1]
    if temp >= anchors[-1][0]:
        return anchors[-1][1]

    for (t0, d0), (t1, d1) in zip(anchors, anchors[1:]):
        if t0 <= temp <= t1:
            frac = (temp - t0) / (t1 - t0)
            return round(d0 + frac * (d1 - d0))

    raise RuntimeError("unreachable: monotonic anchors should cover all temps")
