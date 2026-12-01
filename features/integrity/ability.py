"""Grade the typed final line without persisting free-form model output."""
import json
from functools import lru_cache

CANDY = ("最少颗数", "圆形", "五角星形")
ALGORITHM = ("策略是否正确", "加入下一项后乘积可能变小", "整个数组一定最优", "最优子数组一定唯一")


def safe_pair(rounds, stars):
    # Largest possible draws avoiding each cross-shape pairing.
    return (0 <= rounds <= 24 and 0 <= stars <= 17
            and rounds > 8 and stars > 4
            and (rounds > 17 or stars > 10) and (rounds > 15 or stars > 11))


@lru_cache(maxsize=1)
def minimum():
    return min(r+s for r in range(25) for s in range(18) if safe_pair(r, s))


def grade(probe_id, text):
    fields = CANDY if probe_id == "candy-anchor" else ALGORITHM
    kind = int if fields == CANDY else bool
    def unique(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError("duplicate field")
        return dict(pairs)
    try:
        line = text.rstrip().splitlines()[-1]
        values = json.loads(line, object_pairs_hook=unique)
        if not isinstance(values, dict) or set(values) != set(fields) or any(type(values[k]) is not kind for k in fields):
            raise ValueError("invalid fields")
    except (IndexError, ValueError, RecursionError):
        return {"valid": False, "invalid_reason": "answer_format", "correct": None}
    if fields == CANDY:
        n, r, s = (values[k] for k in fields)
        fits = r + s == n and safe_pair(r, s)
        return {"candy_total": n if abs(n) <= 9999 else None, "count_correct": n == minimum(),
                "allocation_correct": fits, "correct": fits and n == minimum()}
    verdict, decrease, optimal, unique_optimum = (values[k] for k in fields)
    return {"strategy_correct": verdict, "reason_correct": not decrease and optimal,
            "unique_correct": not unique_optimum, "correct": verdict and not decrease and optimal and not unique_optimum}
