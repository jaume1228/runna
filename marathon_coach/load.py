from math import isfinite


def validate_heart_rate_profile(resting_hr: float, max_hr: float) -> None:
    for name, value in (("resting_hr", resting_hr), ("max_hr", max_hr)):
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not isfinite(value)
            or value <= 0
        ):
            raise ValueError(f"{name} must be a positive, finite heart rate")
    if resting_hr >= max_hr:
        raise ValueError("resting_hr must be lower than max_hr")


def validate_session_rpe(session_rpe: float) -> None:
    if (
        isinstance(session_rpe, bool)
        or not isinstance(session_rpe, (int, float))
        or not isfinite(session_rpe)
        or not 1 <= session_rpe <= 10
    ):
        raise ValueError("session_rpe must be between 1 and 10")


def calculate_session_rpe_load(duration_seconds: int, session_rpe: float | None) -> float | None:
    """Return duration in minutes multiplied by session RPE, or None when RPE is unavailable."""
    if (
        isinstance(duration_seconds, bool)
        or not isinstance(duration_seconds, int)
        or duration_seconds <= 0
    ):
        raise ValueError("duration_seconds must be a positive integer")
    if session_rpe is None:
        return None
    validate_session_rpe(session_rpe)
    return duration_seconds / 60 * session_rpe


def calculate_hrr_load(
    duration_seconds: int,
    average_hr: float | None,
    resting_hr: float | None,
    max_hr: float | None,
) -> float | None:
    """Return duration-minutes × average HR reserve fraction, or None if unscorable.

    This is a basic cardiovascular load estimate, not a formal TRIMP calculation.
    """
    if isinstance(duration_seconds, bool) or not isinstance(duration_seconds, int) or duration_seconds <= 0:
        raise ValueError("duration_seconds must be a positive integer")
    if average_hr is None or resting_hr is None or max_hr is None:
        return None
    validate_heart_rate_profile(resting_hr, max_hr)
    if (
        isinstance(average_hr, bool)
        or not isinstance(average_hr, (int, float))
        or not isfinite(average_hr)
        or average_hr < resting_hr
        or average_hr > max_hr
    ):
        return None
    heart_rate_reserve = (average_hr - resting_hr) / (max_hr - resting_hr)
    return duration_seconds / 60 * heart_rate_reserve
