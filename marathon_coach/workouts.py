from dataclasses import dataclass

# Pace ratio between two race distances under Riegel's formula: pace ~ distance ** (exponent - 1).
TEN_K_TO_MARATHON_PACE_RATIO = (10 / 42.195) ** 0.06
EASY_OFFSET_SECONDS = (40, 70)  # slower than goal marathon pace
TEMPO_OFFSET_SECONDS = 12  # slower than 10K pace
MARATHON_PACE_LONG_RUN_FRACTION = {"marathon_specific": 0.3, "peak": 0.4}

STEP_LABELS = {
    "warmup": "Warm-up",
    "easy": "Easy",
    "tempo": "Tempo",
    "marathon_pace": "Marathon pace",
    "interval": "Interval",
    "recovery": "Recovery jog",
    "cooldown": "Cool-down",
}


@dataclass(frozen=True)
class TrainingPaces:
    easy: str
    marathon: str
    tempo: str
    interval: str


def pace_label(seconds_per_km: float) -> str:
    minutes, seconds = divmod(round(seconds_per_km), 60)
    return f"{minutes}:{seconds:02d}/km"


def training_paces(goal_pace_seconds: float, fitness_10k_pace_seconds: float | None = None) -> TrainingPaces:
    """Derive training paces from the goal pace, using current 10K fitness when it is faster."""
    ten_k = goal_pace_seconds * TEN_K_TO_MARATHON_PACE_RATIO
    if fitness_10k_pace_seconds is not None:
        ten_k = min(ten_k, fitness_10k_pace_seconds)
    easy_fast, easy_slow = (goal_pace_seconds + offset for offset in EASY_OFFSET_SECONDS)
    return TrainingPaces(
        easy=f"{pace_label(easy_fast)[:-3]}-{pace_label(easy_slow)}",
        marathon=pace_label(goal_pace_seconds),
        tempo=pace_label(ten_k + TEMPO_OFFSET_SECONDS),
        interval=pace_label(ten_k),
    )


def _step(kind: str, distance_km: float, pace: str | None) -> dict:
    return {"kind": kind, "distance_km": distance_km, "pace": pace}


def _warm_up_distance(distance_km: float) -> float:
    return round(min(3.0, max(1.5, distance_km * 0.2)) * 2) / 2


def _block_session(kind: str, distance_km: float, paces: TrainingPaces, pace: str) -> list[dict]:
    warm_up = _warm_up_distance(distance_km)
    work = distance_km - 2 * warm_up
    if work < 2:
        return [_step("easy", distance_km, paces.easy)]
    return [
        _step("warmup", warm_up, paces.easy),
        _step(kind, work, pace),
        _step("cooldown", warm_up, paces.easy),
    ]


def _interval_session(distance_km: float, paces: TrainingPaces) -> list[dict]:
    warm_up = _warm_up_distance(distance_km)
    available = distance_km - 2 * warm_up
    rep_km = 0.4 if available < 4 else 0.8 if available < 6 else 1.0 if available < 8.5 else 1.6
    recovery_km = rep_km / 2
    reps = int(available // (rep_km + recovery_km))
    if reps < 3:
        return [_step("easy", distance_km, paces.easy)]
    leftover = (available - reps * (rep_km + recovery_km)) / 2
    return [
        _step("warmup", warm_up + leftover, paces.easy),
        {
            "kind": "repeat",
            "count": reps,
            "steps": [_step("interval", rep_km, paces.interval), _step("recovery", recovery_km, None)],
        },
        _step("cooldown", warm_up + leftover, paces.easy),
    ]


def _long_run(distance_km: float, paces: TrainingPaces, phase: str, cutback: bool) -> list[dict]:
    goal_pace_km = round(distance_km * MARATHON_PACE_LONG_RUN_FRACTION.get(phase, 0) * 2) / 2
    if cutback or distance_km < 18 or goal_pace_km < 4:
        return [_step("easy", distance_km, paces.easy)]
    return [
        _step("easy", distance_km - goal_pace_km - 2, paces.easy),
        _step("marathon_pace", goal_pace_km, paces.marathon),
        _step("cooldown", 2, paces.easy),
    ]


def build_run_steps(
    workout_type: str, distance_km: float, paces: TrainingPaces, phase: str, cutback: bool
) -> list[dict]:
    """Return structured steps whose distances add up to distance_km."""
    if workout_type == "long_run":
        return _long_run(distance_km, paces, phase, cutback)
    if workout_type == "tempo":
        return _block_session("tempo", distance_km, paces, paces.tempo)
    if workout_type == "marathon_pace":
        return _block_session("marathon_pace", distance_km, paces, paces.marathon)
    if workout_type == "intervals":
        return _interval_session(distance_km, paces)
    if workout_type == "progression":
        return [
            _step("easy", distance_km * 2 / 3, paces.easy),
            _step("marathon_pace", distance_km / 3, paces.marathon),
        ]
    return [_step("easy", distance_km, paces.easy)]


def main_pace(workout_type: str, paces: TrainingPaces) -> str:
    return {
        "tempo": paces.tempo,
        "intervals": paces.interval,
        "marathon_pace": paces.marathon,
    }.get(workout_type, paces.easy)


def _distance_label(distance_km: float) -> str:
    return f"{round(distance_km * 1000)} m" if distance_km < 1 else f"{distance_km:.1f} km"


def format_steps(steps: list[dict], indent: str = "") -> list[str]:
    lines: list[str] = []
    for step in steps:
        if step["kind"] == "repeat":
            lines.append(f"{indent}{step['count']} x")
            lines.extend(format_steps(step["steps"], indent + "  "))
            continue
        line = f"{indent}{STEP_LABELS[step['kind']]}: {_distance_label(step['distance_km'])}"
        if step["pace"]:
            line += f" @ {step['pace']}"
        lines.append(line)
    return lines
