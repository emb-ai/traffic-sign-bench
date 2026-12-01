"""Mobile "Can you obey the sign?" challenge with a shared leaderboard.

Players enter a name, drive a real MetaDrive scenario from their phone, and
every finished episode is scored server-side with the benchmark's SCD rule
(reached the destination *and* obeyed the sign). Results are appended to a
JSONL file and served at ``/api/results``.

Simulation reuses :class:`traffic_bench.demo.server.DemoSession`; each player
gets an isolated spawned worker process because MetaDrive state is
process-global.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import json
import multiprocessing as mp
import re
import time
import unicodedata
from queue import Empty, Full
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
from aiohttp import WSMsgType, web
from PIL import Image

from traffic_bench.demo.server import (
    SAME_EDGE_ARRIVE_SCENARIOS,
    SCENARIOS_BY_ID,
    DemoSession,
    ScenarioSpec,
    controls_to_action,
    load_manifest_row,
)
from traffic_bench.eval.run.env import _ego_reached_capped_destination
from traffic_bench.eval.signs.blocked.place import ego_compliant_stop_before_blocked_road
from traffic_bench.eval.engine.spawn.auxiliary_agent import apply_aux_cruise_speed

DEFAULT_SITE_ROOT = Path("docs/challenge")
DEFAULT_RESULTS_PATH = Path("challenge/results/results.jsonl")
DEFAULT_ALLOWED_ORIGINS = frozenset({"https://emb-ai.github.io"})
CHALLENGE_SCENARIOS = ("yield", "crosswalk", "min_speed", "right_turn")
# Priority-road traffic in the phone challenge: crawl toward the junction, then
# speed up once past it so the yield wait is long but the cleared road looks normal.
CHALLENGE_AUX_APPROACH_KMH = 13.0
CHALLENGE_AUX_EXIT_KMH = 20.0
CHALLENGE_AUX_SPAWN_VELOCITY_MS = CHALLENGE_AUX_APPROACH_KMH / 3.6
# Typical sanctions under the Russian Code of Administrative Offences (КоАП РФ);
# the UI states that real consequences depend on circumstances.
SIGN_INFO = {
    "yield": {
        "code": "2.4",
        "title": "Уступите дорогу",
        "meaning": "Нужно пропустить машины, которые едут по главной дороге.",
        "icon": "static/img/2.4.png",
        "blurb": "Перекрёсток: уступите дорогу на главной.",
        "ticket": 1,
        "fine_rub": 1000,
        "violation": {
            "title": "Вы нарушили знак!",
            "detail": "Не уступили дорогу транспорту на главной дороге.",
            "penalty": "Штраф 1 000 ₽",
            "law": "ч. 2 ст. 12.13 КоАП РФ",
        },
    },
    "crosswalk": {
        "code": "5.19",
        "title": "Пешеходный переход",
        "meaning": "Нужно пропустить пешеходов, которые переходят или вступили на переход.",
        "icon": "static/img/5.19.png",
        "blurb": "Зебра: уступите пешеходам на переходе.",
        "ticket": 2,
        "fine_rub": 2000,
        "violation": {
            "title": "Вы нарушили знак!",
            "detail": "Не уступили дорогу пешеходу на переходе.",
            "penalty": "Штраф 1 500–2 500 ₽",
            "law": "ст. 12.18 КоАП РФ",
        },
    },
    "min_speed": {
        "code": "4.6",
        "title": "Ограничение минимальной скорости",
        "meaning": "В зоне действия знака нельзя ехать медленнее 30 км/ч (если условия позволяют).",
        "icon": "static/img/4.6.png",
        "blurb": "Держите скорость не ниже 30 км/ч.",
        "ticket": 3,
        "fine_rub": 500,
        "violation": {
            "title": "Вы нарушили знак!",
            "detail": "Ехали ниже минимальной скорости 30 км/ч.",
            "penalty": "Штраф 500 ₽",
            "law": "ч. 1 ст. 12.16 КоАП РФ",
        },
    },
    "right_turn": {
        "code": "5.15.1",
        "title": "Поворот направо из крайнего правого ряда",
        "meaning": "Перед поворотом направо займите крайнее правое положение на проезжей части (п. 8.5, 8.6 ПДД РФ).",
        "icon": "static/img/5.15.1.jpg",
        "blurb": "Сначала в правый ряд, потом направо.",
        "ticket": 4,
        "fine_rub": 500,
        "violation": {
            "title": "Вы нарушили ПДД!",
            "detail": "Повернули направо не из крайнего правого ряда.",
            "penalty": "Штраф 500 ₽",
            "law": "ч. 1.1 ст. 12.14 КоАП РФ; п. 8.5, 8.6 ПДД РФ",
        },
    },
}
CRASH_CONSEQUENCE = {
    "kind": "crash",
    "title": "ДТП!",
    "detail": "Столкновение с другим автомобилем.",
    "penalty": "Штраф 1 000 ₽ + возмещение ущерба",
    "law": "ст. 12.13 КоАП РФ; при пострадавших — ст. 12.24, лишение прав до 2 лет",
    "fine_rub": 1000,
    "wasted": True,
}
PEDESTRIAN_CONSEQUENCE = {
    "kind": "pedestrian",
    "title": "Сбит пешеход!",
    "detail": "Наезд на пешехода.",
    "penalty": "Штраф + лишение прав; при вреде здоровью — уголовная ответственность",
    "law": "ст. 12.24 КоАП РФ / ст. 264 УК РФ",
    "fine_rub": 0,
    "wasted": True,
}
OFF_ROAD_CONSEQUENCE = {
    "kind": "off_road",
    "title": "Вы съехали с дороги",
    "detail": "Машина покинула проезжую часть.",
    "penalty": "Штраф 1 500 ₽",
    "law": "ч. 1 ст. 12.15 КоАП РФ — движение по обочине",
    "fine_rub": 1500,
}
TIMEOUT_CONSEQUENCE = {
    "kind": "timeout",
    "title": "Время вышло",
    "detail": "Вы не доехали до финиша за отведённое время.",
    "penalty": None,
    "law": None,
    "fine_rub": 0,
}
TERMINATE_CONSEQUENCE = {
    "kind": "terminate",
    "title": "Эпизод остановлен",
    "detail": "Вы завершили симуляцию досрочно.",
    "penalty": None,
    "law": None,
    "fine_rub": 0,
}
# Every ticket keeps driving through sign fines and off-road stars.
# The episode stops on the finish, Terminate, timeout, a crash, or a pedestrian.
LIVE_HUD_SCENARIOS = frozenset(CHALLENGE_SCENARIOS)
STARTING_MONEY_RUB = 2000
MAX_WANTED_STARS = 5
MAX_NAME_LEN = 32
# Speed hold: releasing the gas keeps the current speed, braking lowers it.
CRUISE_GAIN = 0.6
CRUISE_STOP_MPS = 0.3


class ChallengeSession(DemoSession):
    """DemoSession with phone-friendly speed hold and an unlabeled frame."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.cruise_mps = 0.0
        self.violations: list[dict[str, Any]] = []
        self._seen_violation_keys: set[str] = set()
        self.new_violation: dict[str, Any] | None = None
        self.crash_vehicle_hit = False
        self.crash_human_hit = False
        self.out_of_road_hit = False
        self._was_out_of_road = False
        self.terminated_by_user = False
        super().__init__(*args, **kwargs)

    def _build(self) -> None:
        super()._build()
        self.cruise_mps = 0.0
        self.violations = []
        self._seen_violation_keys = set()
        self.new_violation = None
        self.crash_vehicle_hit = False
        self.crash_human_hit = False
        self.out_of_road_hit = False
        self._was_out_of_road = False
        self.terminated_by_user = False
        self._install_aux_speed_profile()
        self._patch_yield_zone_include_oncoming()
        if self.live_hud:
            # Keep driving after leaving the carriageway; only DTP / pedestrian
            # hits should hard-stop the live GTA episode.
            self._disable_out_of_road_termination()
        env_step = self.env.step

        def cruise_step(action: list[float]):
            steering, pedal = action
            if pedal == 0.0:
                pedal = self._hold_pedal()
            result = env_step([steering, pedal])
            if action[1] != 0.0:
                self.cruise_mps = float(self.base_env.vehicle.speed)
            return result

        self.env.step = cruise_step

    def _disable_out_of_road_termination(self) -> None:
        for cfg in (
            getattr(self.env, "config", None),
            getattr(getattr(self.base_env, "engine", None), "global_config", None),
        ):
            if cfg is None:
                continue
            with contextlib.suppress(Exception):
                cfg["out_of_road_done"] = False

    @property
    def live_hud(self) -> bool:
        return self.scenario.id in LIVE_HUD_SCENARIOS

    def reset(self) -> None:
        super().reset()
        self.violations = []
        self._seen_violation_keys = set()
        self.new_violation = None
        self.crash_vehicle_hit = False
        self.crash_human_hit = False
        self.out_of_road_hit = False
        self._was_out_of_road = False
        self.terminated_by_user = False

    def request_terminate(self) -> None:
        if not self.finished:
            self.terminated_by_user = True
            self.finished = True

    def _sign_violation_event(self, checker_name: str) -> dict[str, Any]:
        info = SIGN_INFO.get(self.scenario.id, {})
        violation = dict(info.get("violation") or {})
        fine = int(info.get("fine_rub") or 0)
        return {
            "kind": "sign",
            "checker": checker_name,
            "title": violation.get("title") or "Нарушение ПДД",
            "detail": violation.get("detail") or self.scenario.violation,
            "penalty": violation.get("penalty"),
            "law": violation.get("law"),
            "fine_rub": fine,
            "adds_star": True,
            "wasted": False,
        }

    def _off_road_violation_event(self) -> dict[str, Any]:
        return {
            "kind": "off_road",
            "checker": "OutOfRoad",
            "title": OFF_ROAD_CONSEQUENCE["title"],
            "detail": OFF_ROAD_CONSEQUENCE["detail"],
            "penalty": OFF_ROAD_CONSEQUENCE["penalty"],
            "law": OFF_ROAD_CONSEQUENCE["law"],
            "fine_rub": int(OFF_ROAD_CONSEQUENCE.get("fine_rub") or 0),
            "adds_star": True,
            "wasted": False,
        }

    def _record_violation(self, key: str, event: dict[str, Any]) -> None:
        if key in self._seen_violation_keys:
            return
        self._seen_violation_keys.add(key)
        self.violations.append(event)
        self.new_violation = event
        if event.get("adds_star"):
            self.violation = True
            self.violation_checker = event.get("checker") or self.violation_checker

    def _check_violation(self) -> None:
        """Accumulate sign violations; do not end the episode here."""
        self.new_violation = None
        manager = getattr(self.base_env.engine, "traffic_sign_manager", None)
        if manager is None:
            return
        for checker, violated in manager.check_all_violations(
            self.base_env.vehicle,
            for_reward=False,
        ):
            if not violated:
                continue
            checker_name = type(checker).__name__
            if self.live_hud:
                self._record_violation(
                    f"sign:{checker_name}",
                    self._sign_violation_event(checker_name),
                )
            else:
                self.violation = True
                self.violation_checker = checker_name
                return

    def step(self) -> None:
        if self.finished:
            return
        self.release_stale_controls()
        _, _, terminated, truncated, info = self.env.step(
            controls_to_action(self.controls)
        )
        self.steps += 1
        self.last_info = dict(info)
        self._check_violation()

        vehicle = self.base_env.vehicle
        blocked_road_success = False
        if self.scenario.id == "blocked_road" and not self.violation:
            stop_ok = ego_compliant_stop_before_blocked_road(
                self.base_env,
                vehicle,
                max_dist_before_sign_m=float(
                    self.row.get("compliant_stop_max_dist_m", 12.0) or 12.0
                ),
                speed_max_mps=float(
                    self.row.get("compliant_stop_speed_mps", 0.5) or 0.5
                ),
            )
            self.compliant_stop_steps = (
                self.compliant_stop_steps + 1 if stop_ok else 0
            )
            engine_config = self.base_env.engine.global_config
            decision_dt = float(engine_config["physics_world_step_size"]) * float(
                engine_config["decision_repeat"]
            )
            required_steps = max(
                1,
                int(
                    round(
                        float(
                            self.row.get("compliant_stop_success_seconds", 3.0) or 3.0
                        )
                        / decision_dt
                    )
                ),
            )
            blocked_road_success = self.compliant_stop_steps >= required_steps

        destination_cap = float(
            getattr(vehicle, "_priority_bench_dest_along_m", 0.0) or 0.0
        )
        reached_cap = _ego_reached_capped_destination(
            vehicle,
            max_along_m=destination_cap,
            allow_same_lane=self.scenario.id in SAME_EDGE_ARRIVE_SCENARIOS,
        )
        self.reached = bool(
            info.get("arrive_dest", False) or reached_cap or blocked_road_success
        )

        crash_vehicle = bool(
            info.get("crash_vehicle", False)
            or getattr(vehicle, "crash_vehicle", False)
        )
        crash_human = bool(
            info.get("crash_human", False) or getattr(vehicle, "crash_human", False)
        )
        out_of_road = bool(info.get("out_of_road", False))
        self.crash_vehicle_hit = self.crash_vehicle_hit or crash_vehicle
        self.crash_human_hit = self.crash_human_hit or crash_human
        if self.live_hud and out_of_road and not self._was_out_of_road:
            # Each new departure from the carriageway is its own star and fine.
            self.out_of_road_hit = True
            exit_n = sum(1 for event in self.violations if event.get("kind") == "off_road")
            self._record_violation(
                f"off_road:{exit_n + 1}",
                self._off_road_violation_event(),
            )
        elif out_of_road:
            self.out_of_road_hit = True
        self._was_out_of_road = out_of_road
        if self.live_hud:
            # Off-road is a wanted-star fine, not a hard crash.
            self.crashed = bool(self.crash_vehicle_hit or self.crash_human_hit)
        else:
            self.crashed = bool(
                self.crash_vehicle_hit
                or self.crash_human_hit
                or self.out_of_road_hit
                or info.get("crash", False)
            )
        self.timed_out = bool(truncated and not self.reached)

        if self.live_hud:
            fatal = self.crash_vehicle_hit or self.crash_human_hit
            self.finished = bool(
                self.reached
                or fatal
                or self.timed_out
                or self.terminated_by_user
                or truncated
            )
        else:
            self.finished = bool(
                self.violation
                or self.reached
                or self.crashed
                or terminated
                or truncated
                or self.terminated_by_user
            )

    def _install_aux_speed_profile(self) -> None:
        """13 km/h on the approach, 20 km/h once past the junction."""
        mgr = self.aux_agent_mgr
        if mgr is None:
            return
        approach_ms = CHALLENGE_AUX_APPROACH_KMH / 3.6
        exit_ms = CHALLENGE_AUX_EXIT_KMH / 3.6
        for policy in list(getattr(mgr, "_aux_policies", []) or []):
            apply_aux_cruise_speed(policy, approach_ms)
            if hasattr(policy, "_release_speed_ms"):
                policy._release_speed_ms = approach_ms
            start_lane = str(
                getattr(getattr(policy.control_object, "lane", None), "index", "") or ""
            )
            state = {"exit_set": False}
            original_act = policy.act

            def act(
                *args: Any,
                _policy=policy,
                _orig=original_act,
                _start=start_lane,
                _state=state,
                _exit_ms=exit_ms,
                **kwargs: Any,
            ):
                if not _state["exit_set"]:
                    lane = getattr(_policy.control_object, "lane", None)
                    idx = str(getattr(lane, "index", "") or "")
                    # Junction connectors use ":" in MetaDrive lane ids; exits
                    # are any lane other than the approach spawn lane.
                    if idx and (":" in idx or idx != _start):
                        apply_aux_cruise_speed(_policy, _exit_ms)
                        _state["exit_set"] = True
                return _orig(*args, **kwargs)

            policy.act = act  # type: ignore[method-assign]

    def _patch_yield_zone_include_oncoming(self) -> None:
        """Demo-only: treat the opposite SUMO edge as still inside the yield zone.

        Benchmark ``same_road_check`` matches parallel lanes on one edge, but
        oncoming traffic uses the negated edge id (``lane_X`` vs ``lane_-X``),
        so crossing the dashed centerline dropped ego out of the zone and either
        skipped the yield obligation or flagged a false leave-zone violation.
        """
        from traffic_bench.signs.base import same_road_check
        from traffic_bench.signs.junction.yield_sign import YieldSign

        def _sumo_edge_id(lane_index: Any) -> str | None:
            if not isinstance(lane_index, str):
                return None
            body = lane_index[5:] if lane_index.startswith("lane_") else lane_index
            return body.rsplit("_", 1)[0]

        def _same_approach_incl_oncoming(vehicle_index: Any, sign_index: Any) -> bool:
            if same_road_check(vehicle_index, sign_index):
                return True
            edge_v = _sumo_edge_id(vehicle_index)
            edge_s = _sumo_edge_id(sign_index)
            if edge_v is None or edge_s is None or edge_v == edge_s:
                return False
            # Opposite carriageway: same absolute edge id, opposite sign.
            return edge_v.lstrip("-") == edge_s.lstrip("-")

        mgr = getattr(getattr(self.base_env, "engine", None), "traffic_sign_manager", None)
        if mgr is None:
            return
        for sign in list(getattr(mgr, "signs", None) or []):
            if not isinstance(sign, YieldSign):
                continue

            def _is_vehicle_in_zone(vehicle: Any, _sign: YieldSign = sign) -> bool:
                vehicle_lane = getattr(vehicle, "lane", None)
                if vehicle_lane is None:
                    return False
                if not _same_approach_incl_oncoming(
                    getattr(vehicle_lane, "index", None),
                    getattr(_sign.lane, "index", None),
                ):
                    return False
                veh_long = _sign.lane.local_coordinates(vehicle.position)[0]
                half_len = _sign._vehicle_half_length(vehicle)
                front = float(veh_long) + half_len
                rear = float(veh_long) - half_len
                return rear >= _sign.zone_start and front <= _sign.zone_end

            sign._is_vehicle_in_zone = _is_vehicle_in_zone  # type: ignore[method-assign]

    def _hold_pedal(self) -> float:
        if self.cruise_mps < CRUISE_STOP_MPS:
            return -1.0
        error = self.cruise_mps - float(self.base_env.vehicle.speed)
        return float(np.clip(CRUISE_GAIN * error + 0.15, -1.0, 1.0))

    def telemetry(self) -> dict[str, Any]:
        telemetry = super().telemetry()
        telemetry["cruise_kmh"] = round(self.cruise_mps * 3.6)
        star_count = sum(1 for event in self.violations if event.get("adds_star"))
        telemetry.update(
            {
                "live_hud": self.live_hud,
                "violations": list(self.violations),
                "new_violation": self.new_violation,
                "stars": min(MAX_WANTED_STARS, star_count),
                "starting_money_rub": STARTING_MONEY_RUB,
                "crash_vehicle": self.crash_vehicle_hit,
                "crash_human": self.crash_human_hit,
                "out_of_road": self.out_of_road_hit,
                "terminated_by_user": self.terminated_by_user,
                "wasted": bool(self.crash_vehicle_hit or self.crash_human_hit),
            }
        )
        if self.live_hud and self.violation and not self.finished:
            telemetry["state"] = "ready"
            telemetry["message"] = "Нарушение зафиксировано — продолжайте до финиша"
            telemetry["result"] = None
            telemetry["finished"] = False
        return telemetry

    def release_stale_controls(self) -> None:
        # A held pedal is resent several times a second. On a slow tunnel those
        # packets can arrive more than 0.6s apart, which was releasing the gas
        # while the player was still holding the button.
        if time.monotonic() - self.last_control_at > 1.5:
            for key in ("left", "right", "up", "down"):
                self.controls[key] = False

    def render_jpeg(self) -> bytes:
        from metadrive.type import MetaDriveType

        self._update_follow_cam()
        # This Moscow yield map only has solid yellow edge dividers; force the
        # semantic top-down drawer to stroke every road line as a broken stripe.
        original_is_broken = MetaDriveType.is_broken_line

        @classmethod
        def _all_road_lines_broken(cls, line: Any) -> bool:
            return cls.is_road_line(line)

        MetaDriveType.is_broken_line = _all_road_lines_broken
        try:
            frame = self.base_env.render(
                mode="top_down",
                # 1200px at 8 px/m covers the same 150m of map as 2400px at 16,
                # and copying that film every frame was what made the car lag.
                film_size=(1200, 1200),
                scaling=8.0,
                screen_size=self.screen_size,
                num_stack=2,
                semantic_map=True,
                semantic_broken_line=True,
                draw_target_vehicle_trajectory=False,
                target_agent_heading_up=True,
                screen_record=False,
                window=False,
                text={},
            )
        finally:
            MetaDriveType.is_broken_line = original_is_broken
        output = io.BytesIO()
        Image.fromarray(np.asarray(frame, dtype=np.uint8), mode="RGB").save(
            output, format="JPEG", quality=self.jpeg_quality, optimize=False
        )
        return output.getvalue()


@dataclass(frozen=True)
class ChallengeScenario:
    spec: ScenarioSpec
    row: dict[str, Any]
    scenes_root: Path


def clean_name(raw: str | None) -> str | None:
    if not raw:
        return None
    text = unicodedata.normalize("NFC", raw)
    text = "".join(ch for ch in text if unicodedata.category(ch)[0] != "C")
    text = re.sub(r"\s+", " ", text).strip()[:MAX_NAME_LEN].strip()
    return text or None


def score_episode(telemetry: dict[str, Any]) -> dict[str, bool]:
    violations = telemetry.get("violations") or []
    violated = bool(telemetry.get("violation_type")) or bool(violations)
    reached = bool(telemetry.get("reached"))
    # Off-road is tracked as a star/fine violation in live HUD; only DTP /
    # pedestrian hits count as a hard crash for SCD.
    crashed = bool(
        telemetry.get("crash_vehicle")
        or telemetry.get("crash_human")
        or (
            telemetry.get("crashed")
            and not telemetry.get("out_of_road")
            and not telemetry.get("live_hud")
        )
    )
    if not telemetry.get("live_hud") and telemetry.get("out_of_road"):
        crashed = True
    return {
        "reached": reached,
        "compliant": not violated,
        "crashed": crashed,
        "scd": reached and not violated and not crashed,
    }


def outcome_consequence(
    scenario_id: str, score: dict[str, bool], telemetry: dict[str, Any]
) -> dict[str, Any]:
    violations = list(telemetry.get("violations") or [])
    if telemetry.get("crash_human"):
        return {**PEDESTRIAN_CONSEQUENCE, "violations": violations}
    if telemetry.get("crash_vehicle") or (
        telemetry.get("wasted") and not telemetry.get("out_of_road")
    ):
        return {**CRASH_CONSEQUENCE, "violations": violations}
    if telemetry.get("terminated_by_user") and not score["reached"]:
        if score["scd"] or (score["compliant"] and not score["crashed"]):
            return {
                **TERMINATE_CONSEQUENCE,
                "violations": violations,
                "detail": (
                    "Эпизод остановлен досрочно. Нарушений не зафиксировано."
                    if not violations
                    else "Эпизод остановлен досрочно."
                ),
            }
        return {**TERMINATE_CONSEQUENCE, "violations": violations}
    if score["scd"]:
        return {
            "kind": "pass",
            "title": "Знак соблюдён!",
            "detail": "Вы доехали до финиша без нарушений.",
            "penalty": None,
            "law": None,
            "violations": [],
        }
    if not score["compliant"]:
        sign_events = [event for event in violations if event.get("kind") != "off_road"]
        off_events = [event for event in violations if event.get("kind") == "off_road"]
        ordered = sign_events + off_events
        primary = dict(SIGN_INFO[scenario_id]["violation"])
        count = len(ordered)
        if sign_events and off_events:
            title = "Нарушения"
            detail = f"Зафиксировано нарушений: {count}"
            penalty = None
            law = None
        elif off_events:
            title = OFF_ROAD_CONSEQUENCE["title"]
            detail = (
                OFF_ROAD_CONSEQUENCE["detail"]
                if count == 1
                else f"Зафиксировано нарушений: {count}"
            )
            penalty = None
            law = None
        else:
            title = primary.get("title") or "Нарушение ПДД"
            detail = (
                primary.get("detail")
                if count <= 1
                else f"Зафиксировано нарушений: {count}"
            )
            penalty = primary.get("penalty") if count <= 1 else None
            law = primary.get("law") if count <= 1 else None
        return {
            "kind": "sign" if sign_events else "off_road",
            "title": title,
            "detail": detail,
            "penalty": penalty,
            "law": law,
            "violations": ordered,
        }
    if telemetry.get("out_of_road") or (
        score["crashed"] and not telemetry.get("crash_vehicle")
    ):
        return {**OFF_ROAD_CONSEQUENCE, "violations": violations}
    return {**TIMEOUT_CONSEQUENCE, "violations": violations}


def episode_flags(session: DemoSession) -> dict[str, bool]:
    flags = {
        "reached": session.reached,
        "crashed": session.crashed,
        "crash_vehicle": bool(session.last_info.get("crash_vehicle")),
        "timed_out": session.timed_out,
    }
    if isinstance(session, ChallengeSession):
        flags.update(
            {
                "crash_vehicle": session.crash_vehicle_hit
                or flags["crash_vehicle"],
                "crash_human": session.crash_human_hit,
                "out_of_road": session.out_of_road_hit,
                "terminated_by_user": session.terminated_by_user,
                "wasted": bool(
                    session.crash_vehicle_hit or session.crash_human_hit
                ),
            }
        )
    return flags


def run_challenge_worker(
    connection: Any,
    command_queue: Any,
    scenario: ChallengeScenario,
    frame_interval: float,
    idle_timeout: float,
    frame_px: int,
    jpeg_quality: int,
) -> None:
    """Run one player's MetaDrive episode loop in an isolated process."""
    session: DemoSession | None = None
    try:
        session = ChallengeSession(
            scenario.spec,
            scenario.row,
            scenario.scenes_root,
            screen_size=(frame_px, frame_px),
            jpeg_quality=jpeg_quality,
        )
        config = session.base_env.engine.global_config
        decision_dt = float(config["physics_world_step_size"]) * float(
            config["decision_repeat"]
        )
        connection.send(
            (
                "json",
                {
                    "type": "ready",
                    "scenario_id": scenario.spec.id,
                    "sign": scenario.row.get("pdd_code"),
                    "scene": scenario.row.get("scene_id"),
                    "horizon_s": round(
                        decision_dt
                        * float(
                            scenario.row.get("horizon_steps")
                            or scenario.row.get("horizon")
                            or 600
                        ),
                        1,
                    ),
                },
            )
        )
        episode = 0
        final_sent = False
        last_activity_at = time.monotonic()
        next_frame = last_activity_at

        def drain_commands() -> bool:
            """Apply queued phone buttons. Returns True when the drive should end."""
            nonlocal episode, final_sent, last_activity_at, next_frame
            while True:
                try:
                    command = command_queue.get_nowait()
                except Empty:
                    return False
                if not isinstance(command, dict):
                    continue
                command_type = command.get("type")
                if command_type == "close":
                    return True
                if command_type == "control":
                    session.set_controls(command)
                    last_activity_at = time.monotonic()
                elif command_type == "terminate":
                    session.request_terminate()
                    last_activity_at = time.monotonic()
                elif command_type == "restart":
                    session.reset()
                    episode += 1
                    final_sent = False
                    last_activity_at = time.monotonic()
                    next_frame = last_activity_at

        while True:
            if drain_commands():
                return

            if idle_timeout > 0 and time.monotonic() - last_activity_at >= idle_timeout:
                connection.send(
                    (
                        "json",
                        {
                            "type": "error",
                            "code": "idle_timeout",
                            "message": "Сессия закрыта из-за бездействия.",
                        },
                    )
                )
                return

            if not final_sent:
                if not session.finished:
                    session.step()
                telemetry = session.telemetry()
                telemetry["episode"] = episode
                telemetry["elapsed_s"] = round(session.steps * decision_dt, 1)
                telemetry.update(episode_flags(session))
                # Force finished flag after manual terminate (step may no-op).
                if session.terminated_by_user:
                    telemetry["finished"] = True
                    telemetry["terminated_by_user"] = True
                    if telemetry.get("result") is None:
                        telemetry["result"] = (
                            "passed"
                            if session.reached
                            and not session.violation
                            and not session.crashed
                            else "failed"
                        )
                connection.send(("json", telemetry))
                if not session.finished or not session.terminated_by_user:
                    connection.send(("frame", session.render_jpeg()))
                elif session.steps > 0:
                    connection.send(("frame", session.render_jpeg()))
                final_sent = session.finished

            next_frame += frame_interval
            delay = next_frame - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            else:
                next_frame = time.monotonic()
    except (BrokenPipeError, ConnectionResetError, EOFError):
        pass
    except Exception as exc:
        with contextlib.suppress(BrokenPipeError, ConnectionResetError, EOFError):
            connection.send(
                (
                    "json",
                    {
                        "type": "error",
                        "code": "worker_error",
                        "message": f"{type(exc).__name__}: {exc}",
                    },
                )
            )
    finally:
        if session is not None:
            session.close()
        connection.close()


class ResultStore:
    """Append-only JSONL log of finished episodes plus a leaderboard view."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.records: list[dict[str, Any]] = []
        self._stamp: tuple[int, int] | None = None
        self.sync()

    def _file_stamp(self) -> tuple[int, int] | None:
        with contextlib.suppress(FileNotFoundError):
            stat = self.path.stat()
            return stat.st_mtime_ns, stat.st_size
        return None

    def sync(self) -> None:
        """Reload when the file was edited externally (e.g. truncated to reset)."""
        stamp = self._file_stamp()
        if stamp == self._stamp:
            return
        self.records = []
        if stamp is not None:
            with self.path.open("r", encoding="utf-8") as source:
                for line in source:
                    line = line.strip()
                    if line:
                        with contextlib.suppress(json.JSONDecodeError):
                            self.records.append(json.loads(line))
        self._stamp = stamp

    def add(self, record: dict[str, Any]) -> dict[str, Any]:
        self.sync()
        self.records.append(record)
        with self.path.open("a", encoding="utf-8") as sink:
            sink.write(json.dumps(record, ensure_ascii=False) + "\n")
        self._stamp = self._file_stamp()
        return record

    def _records_for(self, scenario: str | None = None) -> list[dict[str, Any]]:
        if scenario is None:
            return list(self.records)
        return [record for record in self.records if record.get("scenario") == scenario]

    def leaderboard(self, scenario: str | None = None) -> list[dict[str, Any]]:
        """One row per (player, sign): passed if any attempt achieved SCD."""
        rows: dict[tuple[str, str], dict[str, Any]] = {}
        for record in self._records_for(scenario):
            key = (record["name"].casefold(), record["scenario"])
            row = rows.setdefault(
                key,
                {
                    "name": record["name"],
                    "scenario": record["scenario"],
                    "sign_code": record.get("sign_code"),
                    "sign_title": record.get("sign_title"),
                    "attempts": 0,
                    "scd_passes": 0,
                    "reached": False,
                    "compliant": False,
                    "scd": False,
                    "best_time_s": None,
                    "last_at": record["at"],
                },
            )
            row["attempts"] += 1
            row["last_at"] = record["at"]
            row["reached"] = row["reached"] or record["reached"]
            row["compliant"] = row["compliant"] or record["compliant"]
            if record["scd"]:
                row["scd"] = True
                row["scd_passes"] += 1
                best = row["best_time_s"]
                if best is None or record["time_s"] < best:
                    row["best_time_s"] = record["time_s"]
        return sorted(
            rows.values(),
            key=lambda row: (
                not row["scd"],
                row["best_time_s"] if row["best_time_s"] is not None else 1e9,
                row["attempts"],
                row["last_at"],
            ),
        )

    def combined_leaderboard(self) -> list[dict[str, Any]]:
        """One row per player across yield + crosswalk."""
        players: dict[str, dict[str, Any]] = {}
        for record in self.records:
            key = record["name"].casefold()
            player = players.setdefault(
                key,
                {
                    "name": record["name"],
                    "attempts": 0,
                    "last_at": record["at"],
                    "by_scenario": {
                        scenario_id: {
                            "scd": False,
                            "reached": False,
                            "compliant": False,
                            "attempts": 0,
                            "best_time_s": None,
                            "sign_code": SIGN_INFO.get(scenario_id, {}).get("code"),
                        }
                        for scenario_id in CHALLENGE_SCENARIOS
                    },
                },
            )
            player["attempts"] += 1
            player["last_at"] = record["at"]
            scenario_id = record.get("scenario")
            bucket = player["by_scenario"].get(scenario_id)
            if bucket is None:
                continue
            bucket["attempts"] += 1
            bucket["reached"] = bucket["reached"] or record["reached"]
            bucket["compliant"] = bucket["compliant"] or record["compliant"]
            if record.get("sign_code"):
                bucket["sign_code"] = record["sign_code"]
            if record["scd"]:
                bucket["scd"] = True
                best = bucket["best_time_s"]
                if best is None or record["time_s"] < best:
                    bucket["best_time_s"] = record["time_s"]

        rows: list[dict[str, Any]] = []
        for player in players.values():
            by_scenario = player["by_scenario"]
            scd_count = sum(
                1
                for scenario_id in CHALLENGE_SCENARIOS
                if by_scenario[scenario_id]["scd"]
            )
            both = scd_count == len(CHALLENGE_SCENARIOS)
            times = [
                by_scenario[scenario_id]["best_time_s"]
                for scenario_id in CHALLENGE_SCENARIOS
                if by_scenario[scenario_id]["best_time_s"] is not None
            ]
            rows.append(
                {
                    "name": player["name"],
                    "attempts": player["attempts"],
                    "last_at": player["last_at"],
                    "scd_count": scd_count,
                    "both_scd": both,
                    "total_best_time_s": round(sum(times), 1) if times else None,
                    "by_scenario": by_scenario,
                }
            )
        return sorted(
            rows,
            key=lambda row: (
                row["scd_count"] <= 0,
                -row["scd_count"],
                row["total_best_time_s"]
                if row["total_best_time_s"] is not None
                else 1e9,
                row["name"].casefold(),
            ),
        )

    def summary(self, scenario: str | None = None) -> dict[str, Any]:
        records = self._records_for(scenario)
        attempts = len(records)
        passes = sum(1 for record in records if record["scd"])
        return {
            "players": len({record["name"].casefold() for record in records}),
            "attempts": attempts,
            "scd_passes": passes,
            "scd_rate": round(100.0 * passes / attempts, 1) if attempts else None,
        }

    def combined_summary(self) -> dict[str, Any]:
        board = self.combined_leaderboard()
        both = sum(1 for row in board if row["both_scd"])
        players = len(board)
        return {
            "players": players,
            "both_scd": both,
            "both_rate": round(100.0 * both / players, 1) if players else None,
        }


class ChallengeServer:
    def __init__(
        self,
        *,
        scenarios: dict[str, ChallengeScenario],
        site_root: Path,
        store: ResultStore,
        fps: float,
        max_sessions: int,
        idle_timeout: float,
        frame_px: int,
        jpeg_quality: int,
        allowed_origins: set[str],
        allow_any_origin: bool,
    ) -> None:
        self.scenarios = scenarios
        self.site_root = site_root
        self.store = store
        self.frame_interval = 1.0 / fps
        self.max_sessions = max_sessions
        self.idle_timeout = idle_timeout
        self.frame_px = frame_px
        self.jpeg_quality = jpeg_quality
        self.allowed_origins = allowed_origins
        self.allow_any_origin = allow_any_origin
        self.active_sessions = 0
        self.process_context = mp.get_context("spawn")

    def make_app(self) -> web.Application:
        @web.middleware
        async def cors_middleware(request: web.Request, handler):
            if request.method == "OPTIONS":
                response: web.StreamResponse = web.Response(status=204)
            else:
                try:
                    response = await handler(request)
                except web.HTTPException as exc:
                    response = exc
            origin = request.headers.get("Origin")
            if (
                origin
                and not isinstance(response, web.WebSocketResponse)
                and self._origin_allowed(request)
            ):
                response.headers["Access-Control-Allow-Origin"] = origin
                response.headers["Vary"] = "Origin"
                response.headers["Access-Control-Allow-Methods"] = "GET, OPTIONS"
                response.headers["Access-Control-Allow-Headers"] = "Content-Type"
                response.headers["Access-Control-Max-Age"] = "600"
            return response

        app = web.Application(middlewares=[cors_middleware])
        app.router.add_get("/", self.page("index.html"))
        app.router.add_get("/index.html", self.page("index.html"))
        app.router.add_get("/results", self.page("results.html"))
        app.router.add_get("/results.html", self.page("results.html"))
        app.router.add_get("/api/health", self.health)
        app.router.add_get("/api/scenarios", self.scenarios_api)
        app.router.add_get("/api/name-check", self.name_check)
        app.router.add_get("/api/results", self.results)
        app.router.add_get("/api/qr.svg", self.qr)
        app.router.add_get("/api/play", self.play)
        for path in (
            "/",
            "/index.html",
            "/results",
            "/results.html",
            "/api/health",
            "/api/scenarios",
            "/api/name-check",
            "/api/results",
            "/api/qr.svg",
            "/api/play",
        ):
            app.router.add_route("OPTIONS", path, self.preflight)
        app.router.add_static("/static", self.site_root / "static")
        return app

    async def preflight(self, _request: web.Request) -> web.Response:
        return web.Response(status=204)

    def page(self, filename: str):
        async def handler(_request: web.Request) -> web.FileResponse:
            return web.FileResponse(
                self.site_root / filename, headers={"Cache-Control": "no-cache"}
            )

        return handler

    async def health(self, _request: web.Request) -> web.Response:
        return web.json_response(
            {
                "ok": True,
                "scenarios": list(self.scenarios),
                "active_sessions": self.active_sessions,
                "max_sessions": self.max_sessions,
            }
        )

    async def scenarios_api(self, _request: web.Request) -> web.Response:
        payload = []
        for scenario_id in CHALLENGE_SCENARIOS:
            info = SIGN_INFO[scenario_id]
            payload.append(
                {
                    "id": scenario_id,
                    "code": info["code"],
                    "title": info["title"],
                    "meaning": info["meaning"],
                    "blurb": info.get("blurb", ""),
                    "icon": info.get("icon", ""),
                    "ticket": info.get("ticket"),
                    "fine_rub": info.get("fine_rub", 0),
                    "live_hud": scenario_id in LIVE_HUD_SCENARIOS,
                }
            )
        return web.json_response(
            {"scenarios": payload}, headers={"Cache-Control": "no-store"}
        )

    async def name_check(self, request: web.Request) -> web.Response:
        name = clean_name(request.query.get("name"))
        if name is None:
            return web.json_response(
                {"taken": False, "name": None},
                headers={"Cache-Control": "no-store"},
            )
        self.store.sync()
        key = name.casefold()
        match = next(
            (
                record["name"]
                for record in self.store.records
                if str(record.get("name", "")).casefold() == key
            ),
            None,
        )
        return web.json_response(
            {
                "taken": match is not None,
                "name": name,
                "existing_name": match,
            },
            headers={"Cache-Control": "no-store"},
        )

    async def results(self, _request: web.Request) -> web.Response:
        self.store.sync()
        by_scenario = {
            scenario_id: {
                "summary": self.store.summary(scenario_id),
                "leaderboard": self.store.leaderboard(scenario_id),
            }
            for scenario_id in CHALLENGE_SCENARIOS
        }
        return web.json_response(
            {
                "summary": self.store.summary(),
                "leaderboard": self.store.leaderboard(),
                "by_scenario": by_scenario,
                "combined": {
                    "summary": self.store.combined_summary(),
                    "leaderboard": self.store.combined_leaderboard(),
                },
                "recent": self.store.records[-30:][::-1],
                "scenarios": list(CHALLENGE_SCENARIOS),
            },
            headers={"Cache-Control": "no-store"},
        )

    async def qr(self, request: web.Request) -> web.Response:
        data = request.query.get("url", "")[:300]
        try:
            import qrcode
            import qrcode.image.svg
        except ImportError:
            raise web.HTTPNotFound(text="install `qrcode` to enable QR codes")
        if not data:
            raise web.HTTPBadRequest(text="missing url")
        image = qrcode.make(
            data, image_factory=qrcode.image.svg.SvgPathImage, border=1
        )
        buffer = io.BytesIO()
        image.save(buffer)
        return web.Response(body=buffer.getvalue(), content_type="image/svg+xml")

    def _origin_allowed(self, request: web.Request) -> bool:
        origin = request.headers.get("Origin")
        if self.allow_any_origin or origin is None or origin in self.allowed_origins:
            return True
        host = request.headers.get("Host")
        if host and origin in (f"http://{host}", f"https://{host}"):
            return True
        return bool(
            re.match(
                r"^https?://(localhost|127\.0\.0\.1|10\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+)(:\d+)?$",
                origin,
            )
            or re.match(r"^https://[a-z0-9-]+\.trycloudflare\.com$", origin)
        )

    async def _reject(self, request: web.Request, code: str, message: str):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({"type": "error", "code": code, "message": message})
        await ws.close(code=1008)
        return ws

    def _record(
        self, name: str, scenario: ChallengeScenario, telemetry: dict[str, Any]
    ) -> dict[str, Any]:
        info = SIGN_INFO.get(scenario.spec.id, {})
        score = score_episode(telemetry)
        reason = outcome_consequence(scenario.spec.id, score, telemetry)["title"]
        return self.store.add(
            {
                "name": name,
                "scenario": scenario.spec.id,
                "sign_code": info.get("code", scenario.row.get("pdd_code")),
                "sign_title": info.get("title", scenario.spec.title),
                **score,
                "time_s": telemetry.get("elapsed_s"),
                "reason": reason,
                "checker": telemetry.get("violation_type"),
                "scene": scenario.row.get("scene_id"),
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
        )

    async def play(self, request: web.Request) -> web.StreamResponse:
        if not self._origin_allowed(request):
            raise web.HTTPForbidden(text="WebSocket origin is not allowed")
        name = clean_name(request.query.get("name"))
        if name is None:
            return await self._reject(request, "bad_name", "Введите фамилию.")
        scenario_id = request.query.get("scenario", CHALLENGE_SCENARIOS[0])
        scenario = self.scenarios.get(scenario_id)
        if scenario is None:
            return await self._reject(
                request, "unknown_scenario", f"Неизвестный сценарий: {scenario_id}"
            )
        if self.active_sessions >= self.max_sessions:
            return await self._reject(
                request,
                "capacity",
                f"Все {self.max_sessions} мест заняты. Попробуйте через минуту.",
            )

        self.active_sessions += 1
        # No protocol ping: a quick tunnel often drops PONGs, and aiohttp then
        # closes a live drive. Application messages keep the socket warm.
        ws = web.WebSocketResponse(heartbeat=None, max_msg_size=16_384)
        parent_connection = None
        process = None
        receiver: asyncio.Task | None = None
        worker_read: asyncio.Task | None = None
        recorded_episodes: set[int] = set()
        frames_started = False
        pending_telemetry: dict[str, Any] | None = None
        pending_frame: bytes | None = None
        urgent: asyncio.Queue = asyncio.Queue()
        wake = asyncio.Event()
        writer: asyncio.Task | None = None
        command_queue = None
        try:
            await ws.prepare(request)

            async def socket_writer() -> None:
                nonlocal pending_telemetry, pending_frame
                try:
                    while not ws.closed:
                        await wake.wait()
                        wake.clear()
                        while True:
                            try:
                                message = urgent.get_nowait()
                            except asyncio.QueueEmpty:
                                break
                            await ws.send_json(message)
                            if ws.closed:
                                return
                        if pending_telemetry is not None:
                            message = pending_telemetry
                            pending_telemetry = None
                            await ws.send_json(message)
                            if ws.closed:
                                return
                        if pending_frame is not None:
                            frame = pending_frame
                            pending_frame = None
                            await ws.send_bytes(frame)
                            if ws.closed:
                                return
                        if (
                            pending_telemetry is not None
                            or pending_frame is not None
                            or not urgent.empty()
                        ):
                            wake.set()
                except (ConnectionResetError, RuntimeError, asyncio.CancelledError):
                    return
                except Exception as exc:
                    print(f"[challenge] writer failed: {exc!r}", flush=True)

            def publish(message: dict[str, Any], *, droppable: bool = False) -> None:
                nonlocal pending_telemetry
                if droppable:
                    pending_telemetry = message
                else:
                    urgent.put_nowait(message)
                wake.set()

            writer = asyncio.create_task(socket_writer())
            publish(
                {
                    "type": "booting",
                    "message": "Симулятор запускается. Обычно это до минуты.",
                }
            )
            parent_connection, child_connection = self.process_context.Pipe(duplex=False)
            # Buttons travel on their own queue. Sending them on the frame pipe
            # from another thread corrupted that pipe: frames froze and the
            # held gas never reached the car.
            command_queue = self.process_context.Queue(maxsize=32)
            process = self.process_context.Process(
                target=run_challenge_worker,
                args=(
                    child_connection,
                    command_queue,
                    scenario,
                    self.frame_interval,
                    self.idle_timeout,
                    self.frame_px,
                    self.jpeg_quality,
                ),
                name=f"traffic-challenge-{scenario_id}",
                daemon=True,
            )
            process.start()
            child_connection.close()
            print(f"[challenge] start name={name!r} scenario={scenario_id}")

            def push_command(payload: dict[str, Any]) -> None:
                if command_queue is None:
                    return
                try:
                    command_queue.put_nowait(payload)
                    return
                except Full:
                    if payload.get("type") == "control":
                        return
                # A full queue is stale gas packets. Drop one so terminate,
                # restart, and close still get through.
                with contextlib.suppress(Empty):
                    command_queue.get_nowait()
                with contextlib.suppress(Full):
                    command_queue.put_nowait(payload)

            async def receive_commands() -> None:
                async for message in ws:
                    if message.type != WSMsgType.TEXT:
                        break
                    with contextlib.suppress(json.JSONDecodeError):
                        payload = json.loads(message.data)
                        if isinstance(payload, dict):
                            push_command(payload)

            receiver = asyncio.create_task(receive_commands())
            boot_deadline = time.monotonic() + 120
            next_boot_ping = time.monotonic() + 3
            while not ws.closed and not receiver.done():
                if worker_read is None or worker_read.done():
                    worker_read = asyncio.create_task(
                        asyncio.to_thread(parent_connection.recv)
                    )
                if frames_started:
                    done, _ = await asyncio.wait(
                        (worker_read, receiver),
                        timeout=2,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if not done:
                        # The phone treats 25s of silence as a dead simulator
                        # and closes the drive, even while the next frame is
                        # still being drawn.
                        publish({"type": "tick"})
                        continue
                else:
                    done, _ = await asyncio.wait(
                        (worker_read, receiver),
                        timeout=max(0.1, next_boot_ping - time.monotonic()),
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if not done:
                        now = time.monotonic()
                        if now >= boot_deadline:
                            publish(
                                {
                                    "type": "error",
                                    "code": "boot_timeout",
                                    "message": (
                                        "Симулятор слишком долго запускается. "
                                        "Подождите минуту и попробуйте снова."
                                    ),
                                }
                            )
                            await asyncio.sleep(0.2)
                            await ws.close()
                            break
                        publish({"type": "booting"})
                        next_boot_ping = now + 3
                        continue
                if receiver in done:
                    break
                try:
                    packet_type, payload = worker_read.result()
                except (BrokenPipeError, ConnectionResetError, EOFError, OSError):
                    if not ws.closed:
                        publish(
                            {
                                "type": "error",
                                "code": "worker_stopped",
                                "message": "Симулятор неожиданно остановился.",
                            }
                        )
                    break
                worker_read = None
                frames_started = True

                if packet_type == "frame":
                    pending_frame = payload
                    wake.set()
                    continue
                if payload.get("type") == "telemetry":
                    pending_telemetry = payload
                    wake.set()
                else:
                    publish(payload)
                episode = payload.get("episode")
                if (
                    payload.get("type") == "telemetry"
                    and payload.get("finished")
                    and episode not in recorded_episodes
                ):
                    recorded_episodes.add(episode)
                    record = self._record(name, scenario, payload)
                    print(f"[challenge] result {json.dumps(record, ensure_ascii=False)}")
                    info = SIGN_INFO[scenario_id]
                    publish(
                        {
                            "type": "result",
                            "record": record,
                            "outcome": outcome_consequence(
                                scenario_id, score_episode(payload), payload
                            ),
                            "sign": {
                                "code": info["code"],
                                "title": info["title"],
                                "meaning": info["meaning"],
                            },
                        }
                    )
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        finally:
            if command_queue is not None:
                with contextlib.suppress(Full, Exception):
                    command_queue.put_nowait({"type": "close"})
            pending = [task for task in (writer, receiver, worker_read) if task is not None]
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.wait(pending, timeout=1.0)
            if process is not None:
                await asyncio.to_thread(process.join, 2.0)
                if process.is_alive():
                    process.terminate()
                    await asyncio.to_thread(process.join, 2.0)
                process.close()
            if parent_connection is not None:
                parent_connection.close()
            if command_queue is not None:
                command_queue.close()
                command_queue.cancel_join_thread()
            self.active_sessions -= 1
            if not ws.closed:
                await ws.close()
        return ws


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--fps", type=float, default=10.0)
    parser.add_argument("--max-sessions", type=int, default=8)
    parser.add_argument("--idle-timeout", type=float, default=120.0)
    parser.add_argument("--frame-px", type=int, default=720)
    parser.add_argument("--jpeg-quality", type=int, default=80)
    parser.add_argument("--site-root", type=Path, default=DEFAULT_SITE_ROOT)
    parser.add_argument("--results", type=Path, default=DEFAULT_RESULTS_PATH)
    parser.add_argument("--allowed-origin", action="append", default=[])
    parser.add_argument("--allow-any-origin", action="store_true")
    parser.add_argument(
        "--smoke-test",
        action="store_true",
        help="Drive one episode with full throttle and print the scored result.",
    )
    return parser.parse_args()


def load_scenarios() -> dict[str, ChallengeScenario]:
    scenarios = {}
    for scenario_id in CHALLENGE_SCENARIOS:
        spec = SCENARIOS_BY_ID[scenario_id]
        row = spec.prepare_row(load_manifest_row(spec.manifest, spec.scene_index or 0))
        if scenario_id == "yield":
            row["aux_spawn_velocity_ms"] = CHALLENGE_AUX_SPAWN_VELOCITY_MS
        scenarios[scenario_id] = ChallengeScenario(spec, row, spec.scenes_root)
    return scenarios


def main() -> None:
    args = parse_args()
    scenarios = load_scenarios()

    if args.smoke_test:
        scenario = scenarios[CHALLENGE_SCENARIOS[0]]
        session = ChallengeSession(
            scenario.spec,
            scenario.row,
            scenario.scenes_root,
            screen_size=(args.frame_px, args.frame_px),
            jpeg_quality=args.jpeg_quality,
        )
        try:
            frame = session.render_jpeg()
            while not session.finished:
                session.set_controls({"up": True})
                session.step()
            telemetry = {**session.telemetry(), **episode_flags(session)}
            print(
                json.dumps(
                    {
                        "jpeg_bytes": len(frame),
                        "steps": session.steps,
                        "score": score_episode(telemetry),
                        "message": telemetry["message"],
                    },
                    ensure_ascii=False,
                )
            )
        finally:
            session.close()
        return

    server = ChallengeServer(
        scenarios=scenarios,
        site_root=args.site_root,
        store=ResultStore(args.results),
        fps=args.fps,
        max_sessions=args.max_sessions,
        idle_timeout=args.idle_timeout,
        frame_px=args.frame_px,
        jpeg_quality=args.jpeg_quality,
        allowed_origins=set(DEFAULT_ALLOWED_ORIGINS) | set(args.allowed_origin),
        allow_any_origin=args.allow_any_origin,
    )
    web.run_app(server.make_app(), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
