"""Demo-only checker for PDD 8.5 / 8.6 (right turn from the extreme right lane).

No plate is spawned in the world — the challenge UI shows 5.15.1 only as an
icon. A right turn is legal only after the ego has already travelled in the
rightmost approach lane (SUMO index 0). Clipping that lane while the car is
already rotating into the turn does not count.
"""

from __future__ import annotations

from typing import Any


def _lane_index_str(lane_or_index: Any) -> str:
    if lane_or_index is None:
        return ""
    if hasattr(lane_or_index, "index"):
        return str(getattr(lane_or_index, "index", "") or "")
    return str(lane_or_index or "")


def _sumo_lane_num(lane_index: str) -> int | None:
    if not lane_index or ":" in lane_index or lane_index.startswith("junction"):
        return None
    try:
        return int(lane_index.rsplit("_", 1)[-1])
    except (TypeError, ValueError):
        return None


def _is_junction_lane(lane_index: str) -> bool:
    return ":" in lane_index or lane_index.startswith("junction")


def _edge_key(lane_index: str) -> str | None:
    """``lane_-1523427991#1_1`` → ``lane_-1523427991#1``."""
    if not lane_index or _is_junction_lane(lane_index):
        return None
    if not lane_index.startswith("lane_"):
        return None
    return lane_index.rsplit("_", 1)[0]


class ExtremeRightTurnRule:
    """Right turn must be prepared from the rightmost approach lane."""

    # Metres already driven in the rightmost lane before the connector.
    # A swing that only clips that lane during the turn stays under this.
    MIN_RIGHT_LANE_M = 12.0

    def __init__(self) -> None:
        self._latched = False
        # Last ordinary approach lane before entering the junction.
        self._approach_lane: str | None = None
        self._edge: str | None = None
        self._last_along: float | None = None
        self._right_m = 0.0

    def reset(self) -> None:
        self._latched = False
        self._approach_lane = None
        self._edge = None
        self._last_along = None
        self._right_m = 0.0

    def check_violation(self, vehicle: Any, for_reward: bool = False) -> bool:
        _ = for_reward
        return self._is_violating(vehicle)

    def _is_violating(self, vehicle: Any) -> bool:
        if self._latched:
            return True
        lane_index = _lane_index_str(getattr(vehicle, "lane", None))
        if not lane_index:
            return False

        if not _is_junction_lane(lane_index):
            self._note_approach(vehicle, lane_index)
            return False

        # Inside the junction: a right-turn connector is legal only when the
        # rightmost lane was taken in advance.
        if self._right_m >= self.MIN_RIGHT_LANE_M or not self._approach_lane:
            return False
        if not self._is_right_turn_connector(
            vehicle, self._approach_lane, lane_index
        ):
            return False
        self._latched = True
        return True

    def _note_approach(self, vehicle: Any, lane_index: str) -> None:
        edge = _edge_key(lane_index)
        if edge != self._edge:
            self._edge = edge
            self._last_along = None
            self._right_m = 0.0
        previous = self._approach_lane
        previous_along = self._last_along
        self._approach_lane = lane_index

        along = None
        lane = getattr(vehicle, "lane", None)
        try:
            along = float(lane.local_coordinates(vehicle.position)[0])
        except Exception:
            along = None
        delta = 0.0
        if (
            lane_index == previous
            and along is not None
            and previous_along is not None
        ):
            delta = along - previous_along
            if not (0.0 < delta < 8.0):
                delta = 0.0
        if along is not None:
            self._last_along = along

        num = _sumo_lane_num(lane_index)
        if num is None:
            return
        if num == 0:
            self._right_m += delta
        elif delta > 0.5:
            self._right_m = 0.0

    def _is_right_turn_connector(
        self, vehicle: Any, approach_lane: str, junction_lane: str
    ) -> bool:
        """True if ``junction_lane`` is a right-turn via/exit for this approach edge."""
        if junction_lane.startswith("junction"):
            # Generic junction pad — wait for a concrete ``lane_:…`` connector.
            return False
        try:
            rn = vehicle.engine.current_map.road_network
        except Exception:
            return False

        candidates = [approach_lane]
        try:
            for peer in rn.get_peer_lanes_from_index(approach_lane) or []:
                idx = _lane_index_str(peer)
                if idx and idx not in candidates:
                    candidates.append(idx)
        except Exception:
            pass

        edge = _edge_key(approach_lane)
        for lane_id in candidates:
            if edge and _edge_key(lane_id) != edge:
                continue
            try:
                lane = rn.get_lane(lane_id)
            except Exception:
                continue
            for turn in getattr(lane, "turns", None) or []:
                if str(turn.get("direction") or "").lower() != "r":
                    continue
                via = str(turn.get("via_lane") or "")
                to_lane = str(turn.get("to_lane") or "")
                if junction_lane in {via, to_lane}:
                    return True
                if via and (via in junction_lane or junction_lane in via):
                    return True
        return False
