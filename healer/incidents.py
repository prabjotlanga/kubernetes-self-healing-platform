"""Build an offline incident review from the verified Kubernetes replay JSON."""
import argparse
import json
from datetime import datetime, timezone
from math import isfinite
from pathlib import Path

from .policy import FAULTS, LIMIT_MS, STABLE, TRIP
from .report import recording


def trigger_rows(fault, rows):
    """Use the final uninterrupted streak, excluding transient earlier failures."""
    end = next(i for i, r in enumerate(rows) if r["phase"] == "Repairing")
    start = end
    while start and rows[start - 1]["phase"] in ("Suspect", "Cooldown"):
        start -= 1
    streak = rows[start:end + 1]
    if len(streak) < TRIP or any(r["release"] != fault for r in streak):
        raise ValueError("Incomplete trigger sequence")
    for i, row in enumerate(streak[:-1]):
        if row["phase"] != ("Suspect" if i < TRIP - 1 else "Cooldown"):
            raise ValueError("Unexpected controller decision sequence")
    return streak


def finding(fault, streak, pod):
    signal = FAULTS[fault]
    if signal == "stalled":
        # Older recordings only identified the deadline in the policy decision.
        if not all(r.get("stalled", r.get("detail", "").startswith("stalled failure"))
                   for r in streak[:TRIP - 1]) or any(r.get("stalled") is False for r in streak):
            raise ValueError("Missing rollout deadline signal")
        if not pod:
            return ("Rollout stalled", "The rollout exceeded its progress deadline. "
                    "This recording lacks pod evidence to distinguish the cause.",
                    "Inspect the new replica's readiness events and previous container logs.")
        if (fault == "v2-crash" and pod["kind"] == "CrashLoopBackOff"
                and type(pod.get("restarts")) is int and pod["restarts"] > 0):
            return ("Startup crash loop",
                    "Kubernetes reported `CrashLoopBackOff` on the new replica "
                    f"(restart count {pod['restarts']}). The rollout exceeded its progress deadline.",
                    "Check previous container logs and test model initialization before redeploying.")
        if fault == "v2-unready" and pod == {"kind": "ReadinessProbeFailed", "code": 503}:
            return ("Readiness failure", "The new pod's readiness probe returned HTTP 503. "
                    "The rollout exceeded its progress deadline.",
                    "Check the new pod's /ready dependencies before promoting this release.")
        raise ValueError("Pod evidence contradicts the experiment")

    if pod or any(r["served"] != fault or r.get("stalled") for r in streak):
        raise ValueError("Probe attribution does not match the target")
    if signal == "http" and all(r["code"] == 503 for r in streak):
        return ("Prediction errors", "The target returned HTTP 503 on /predict.",
                "Test /predict during canary rollout, including cases where /ready succeeds.")
    if signal == "latency" and all(r["code"] == 200 and r["ms"] > LIMIT_MS for r in streak):
        peak = max(r["ms"] for r in streak)
        return ("Slow predictions", f"The target returned HTTP 200 but exceeded {LIMIT_MS} ms. "
                f"Peak latency in the trigger sequence was {peak} ms.",
                "Profile prediction latency and enforce a latency threshold during canary rollout.")
    raise ValueError("Probe evidence contradicts the experiment")


def review(fault, data):
    rows = data["rows"]
    elapsed = data["elapsed"]
    baseline = datetime.fromisoformat(data["baseline"].replace("Z", "+00:00"))
    if (baseline.tzinfo is None or data["mode"] != "Recorded" or data["limit"] != LIMIT_MS
            or not isfinite(elapsed) or elapsed <= 0 or len(rows) < 5 or rows[0]["t"] != 0
            or rows[0]["repairs"] != 0):
        raise ValueError("Expected a normalized Kubernetes recording")
    # Recheck the single patch, chronology and final two probes on imported files.
    recording(fault, rows, elapsed)
    streak = trigger_rows(fault, rows)
    title, evidence, follow_up = finding(fault, streak, data.get("pod"))
    first, repair, last = streak[0], streak[-1], rows[-1]
    probes = [r for r in rows[1:] if r["code"] is not None]
    misses = sum(r["code"] != 200 or r["ms"] > LIMIT_MS for r in probes)
    old = sum(r["served"] == STABLE and r["code"] == 200 for r in streak)
    lines = [
        f"### {title} · `{fault}`",
        "",
        f"**Evidence** — {evidence}",
        "",
        f"**Sampled impact** — {misses} of {len(probes)} probes after baseline missed "
        f"the target of HTTP 200 within {LIMIT_MS} ms.",
    ]
    if old:
        lines[-1] += (f" During the trigger sequence, {old} of {len(streak)} probes "
                      f"returned HTTP 200 from the old `{STABLE}` pods.")
    cooldown = next((r for r in streak if r["phase"] == "Cooldown"), None)
    lines += [
        "",
        f"**Timeline** — {baseline.astimezone(timezone.utc):%Y-%m-%d %H:%M:%S} UTC baseline",
        "",
        f"- +{first['t']} s · First qualifying signal in the repair sequence.",
    ]
    if cooldown:
        lines.append(f"- +{cooldown['t']} s · Cooldown held the rollback for another "
                     f"{repair['t'] - cooldown['t']} s until the patch.")
    lines += [
        f"- +{repair['t']} s · Controller restored `MODEL_RELEASE={STABLE}` with one patch.",
        f"- +{last['t']} s · Verified {last['ready']}/{last['desired']} ready replicas and "
        f"two consecutive HTTP 200 responses from `{STABLE}` "
        f"({rows[-2]['ms']} ms and {last['ms']} ms).",
        "",
        f"**Recovery time** — {elapsed:.1f} s from injection and "
        f"{last['t'] - first['t']} s from the first qualifying signal to verification.",
        "",
        f"**Follow-up** — {follow_up}",
        "",
    ]
    return lines


def incident_report(scenarios):
    if not scenarios or not set(scenarios).issubset(FAULTS):
        raise ValueError("Expected known release experiments")
    lines = [
        "## Incident review",
        "",
        "Timeline offsets start at the last healthy sample before injection. "
        "Probes sample the lab Service and cannot establish continuous availability.",
        "",
    ]
    for fault, data in scenarios.items():
        lines.extend(review(fault, data))
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recording", type=Path, nargs="?", default=Path("kubernetes-recovery.json"))
    parser.add_argument("--output", type=Path, default=Path("incidents.md"))
    args = parser.parse_args()
    try:
        if args.recording.resolve() == args.output.resolve():
            parser.error("Choose a separate output file")
        report = incident_report(json.loads(args.recording.read_text(encoding="utf-8")))
        args.output.write_text(report, encoding="utf-8")
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
        parser.error(f"Cannot build incident review: {exc}")
    print(f"Wrote {args.output}")


if __name__ == "__main__":
    main()
