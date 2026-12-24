"""Read morph-performance/1 with plain Python. Apply evaluate(doc, seconds) to each part by name."""
from bisect import bisect_right
import json
import math

SCHEMA = "morph-performance/1"
QUANTUM = 1e-8
MAX_SPARSE = 1e-5
MAX_FOLLOW = 1e-4


def require(ok, msg):
    if not ok:
        raise ValueError("Invalid morph sidecar: " + msg)


def number(x):
    return type(x) in (int, float) and math.isfinite(x)


def unique(items):
    fields = {}
    for key, value in items:
        require(key not in fields, f"duplicate field {key!r}")
        fields[key] = value
    return fields


def load(path):
    with open(path, encoding="utf-8") as stream:
        doc = json.load(stream, object_pairs_hook=unique, parse_constant=lambda x: require(False, x))
    return validate(doc)


def _sample(points, t):
    i = bisect_right(points, [t, math.inf])
    if not i or i == len(points):
        return points[i-1 if i else 0][1]
    (a, u), (b, v) = points[i-1], points[i]
    return u + (v-u) * ((t-a)/(b-a))


def evaluate(doc, t, layout="sparse"):
    """After load(), evaluate a clamped one-shot or a periodic loop without mutating the document."""
    require(number(t), "non-finite time")
    duration = doc["duration_s"]
    t = t % duration if doc["loop"] else max(0., min(t, duration))
    values = dict(doc["constants"])
    if layout == "sparse":
        values.update((n, _sample(c["keys"], t)) for n, c in doc["channels"].items())
    elif layout == "dense":
        times = doc["dense"]["times"]
        j = min(len(times)-1, max(1, bisect_right(times, t)))
        u = (t-times[j-1])/(times[j]-times[j-1])
        for n, v in doc["dense"]["values"].items():
            values[n] = v[j-1] + u * (v[j]-v[j-1])
    else:
        raise ValueError("Use dense or sparse")
    return values


def _validate(doc):
    require(doc.get("schema") == SCHEMA and "_split" not in doc, "schema or reserved field")
    require(doc["time_unit"] == "s" and number(doc["start_s"]) and doc["start_s"] == 0 and doc["interpolation"] == "linear"
            and doc["apply"] == "by_morph_name_to_every_part", "playback convention")
    duration, src, grid, precision = (doc[k] for k in ("duration_s", "source", "dense", "precision"))
    require(number(duration) and duration > 0 and type(doc["loop"]) is bool, "duration or loop")
    tol = precision["sparse_tolerance"]
    require(number(tol) and 0 < tol <= MAX_SPARSE and precision["decimals"] == 8, "precision")
    start, end, fps = [src[k] for k in ("frame_start", "frame_end", "fps")]
    hz, times, dense = grid["rate_hz"], grid["times"], grid["values"]
    require(all(number(x) for x in (start, end, fps, hz)) and fps > 0 and end > start and
            hz/fps in (1, 2, 4, 8) and abs((end-start)/fps-duration) <= QUANTUM, "frame span or rate")
    require(isinstance(times, list) and len(times) > 1 and times[0] == 0 and times[-1] == duration
            and all(number(t) and abs(i/hz-t) <= QUANTUM for i, t in enumerate(times))
            and all(x < y for x, y in zip(times, times[1:])), "dense time grid")
    require(src["action"] == doc["name"] and src["slot"].startswith("KE") and len(src["sha256"]) == 64,
            "source identity")
    body = doc["body"]
    if body is not None:
        require(body["action"] and body["object"] and body["slot"].startswith("OB")
                and type(body["loop"]) is bool and all(number(body[k]) for k in
                    ("frame_start", "frame_end", "offset_s", "duration_s"))
                and body["frame_end"] > body["frame_start"] and body["duration_s"] > 0
                and (body["frames"] is None or type(body["frames"]) is int and body["frames"] > 0)
                and abs(body["offset_s"]-(body["frame_start"]-start)/fps) <= QUANTUM
                and abs(body["duration_s"]-(body["frames"] or body["frame_end"]-body["frame_start"])/fps)
                    <= QUANTUM, "body timing")
    channels, constants = doc["channels"], doc["constants"]
    names = set(channels) | set(constants)
    order = doc["channel_order"]
    require(channels and isinstance(order,list) and len(channels)==len(order) and set(channels)==set(order)==set(dense)
            and names.isdisjoint({src["basis"]}) and not set(channels) & set(constants)
            and len(names) == src["morph_count"] and all(isinstance(n, str) and n for n in names), "morph names")
    require(all(number(v) for v in constants.values()), "non-finite constant")
    for part, info in doc["parts"].items():
        follows, error = info["follows"], info["max_follow_error"]
        require(part != src["object"] and isinstance(follows, list) and follows and len(set(follows)) == len(follows)
                and set(follows) <= names and not info["unmatched"] and number(error) and 0 <= error <= MAX_FOLLOW,
                "dependency " + part)
    index = {t: i for i, t in enumerate(times)}
    for name, ch in channels.items():
        data, keys = dense[name], ch["keys"]
        low, high = ch["range"]
        require(number(low) and number(high) and len(data) == len(times)
                and all(number(x) and low-QUANTUM <= x <= high+QUANTUM for x in data)
                and min(data) == ch["min"] < ch["max"] == max(data), "dense values " + name)
        require(isinstance(keys, list) and len(keys) >= 2 and keys[0][0] == 0 and keys[-1][0] == duration
                and all(isinstance(p, list) and len(p) == 2 and all(map(number, p)) and p[0] in index
                        and p[1] == data[index[p[0]]] for p in keys)
                and all(a[0] < b[0] for a, b in zip(keys, keys[1:])), "sparse keys " + name)
        require(all(abs(_sample(keys, t)-x) <= tol + 2 * QUANTUM for t, x in zip(times, data)),
                "sparse error " + name)
        require(not doc["loop"] or abs(data[0]-data[-1]) <= 2*QUANTUM, "loop seam " + name)


def validate(doc):
    try:
        _validate(doc)
    except (KeyError, TypeError, IndexError, AttributeError, OverflowError) as exc:
        raise ValueError(f"Malformed morph sidecar near {exc}") from exc
    return doc


def self_test(path):
    doc = load(path)
    times, values = doc["dense"]["times"], doc["dense"]["values"]
    worst = 0.
    for i, t in enumerate(times):
        sparse = evaluate(doc, t)
        worst = max(worst, max(abs(sparse[n] - v[i]) for n, v in values.items()))
    d = doc["duration_s"]
    for t, control in ((-d*.25, .75*d if doc["loop"] else 0.), (1.25*d, d*.25 if doc["loop"] else d)):
        for layout in ("dense", "sparse"):
            v, ref = evaluate(doc, t, layout), evaluate(doc, control, layout)
            require(all(abs(x-ref[n]) <= 2*QUANTUM for n,x in v.items()), "wrap or hold")
    return dict(file=str(path), status="PASS", channels=len(values), constants=len(doc["constants"]),
                dense_samples=len(times), sparse_keys=sum(len(c["keys"]) for c in doc["channels"].values()),
                max_sparse_vs_dense=worst, loop=doc["loop"])


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("sidecars", nargs="+")
    print(json.dumps([self_test(f) for f in p.parse_args().sidecars], indent=1))
