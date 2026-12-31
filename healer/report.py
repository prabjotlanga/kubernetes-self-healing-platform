"""Create a standalone browser replay from verified controller observations."""
import json
from datetime import datetime, timezone
from pathlib import Path

from .controller import DASHBOARD
from .policy import FAULTS, LIMIT_MS, STABLE


def recording(fault, rows, elapsed):
    """Check attribution and recovery before publishing one Kubernetes incident."""
    if fault not in FAULTS or len(rows) < 5:
        raise ValueError("Unknown fault or insufficient observations")
    first, last = rows[0], rows[-1]
    if first["phase"] != "Healthy" or first["release"] != STABLE:
        raise ValueError("Missing healthy baseline")
    repairs = [r for r in rows if r["phase"] == "Repairing"]
    if len(repairs) != 1 or repairs[0]["release"] != fault:
        raise ValueError("Expected exactly one repair of the injected release")
    if last["repairs"] != first["repairs"] + 1:
        raise ValueError("Repair count changed unexpectedly")
    if any(r["release"] != STABLE or r["code"] != 200 or r["ms"] > LIMIT_MS
           or r["desired"] <= 0 or r["ready"] < r["desired"] or r.get("served") != STABLE
           for r in rows[-2:]) or last["phase"] != "Healthy":
        raise ValueError("Missing two successful baseline probes")
    if rows.index(repairs[0]) >= len(rows) - 2:
        raise ValueError("Missing verification after the repair")
    if any(a["t"] >= b["t"] for a, b in zip(rows, rows[1:])):
        raise ValueError("Controller observations are out of order")
    # Timestamps and counts in the replay are relative to the initial healthy sample.
    samples = [dict(row, t=row["t"] - first["t"], repairs=row["repairs"] - first["repairs"])
               for row in rows]
    return {
        "rows": samples, "limit": LIMIT_MS, "mode": "Recorded",
        "baseline": datetime.fromtimestamp(first["t"], timezone.utc).isoformat(),
        "elapsed": round(elapsed, 1),
    }


def render(scenarios, output):
    if set(scenarios) != set(FAULTS):
        raise ValueError("Expected a complete set of scenarios")
    payload = json.dumps(scenarios, allow_nan=False).replace("<", "\\u003c")
    html = DASHBOARD.read_text(encoding="utf-8").replace("/*REPLAY*/null", payload)
    Path(output).write_text(html, encoding="utf-8")


def summary(scenarios):
    lines = ["## Verified Kubernetes recoveries", "",
             "| Injected release | Recovery time | Peak latency | Repairs | Cooldown observed |",
             "| --- | ---: | ---: | ---: | --- |"]
    for name, data in scenarios.items():
        rows = data["rows"]
        latency = max((r["ms"] or 0) for r in rows)
        cooldown = "Yes" if any(r["phase"] == "Cooldown" for r in rows) else "No"
        lines.append(f"| {name} | {data['elapsed']:.1f} s | {latency} ms | "
                     f"{rows[-1]['repairs']} | {cooldown} |")
    lines += ["", "Times include rollout, cooldown and verification. Download the "
              "**kubernetes-recovery** artifact to replay the recorded probes in a browser.", ""]
    return "\n".join(lines)
