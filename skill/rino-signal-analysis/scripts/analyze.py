"""Measures an export of RINO's Signal Analysis page again, and compares all transmissions.

    python3 analyze.py EXPORT.tar [MORE.tar ...] --out FOLDER

Writes report.md, details.json and RINO_DATE_results.json into the folder.
"""

import argparse
import hashlib
import json
import os
import re
import sys
import tarfile
import tempfile
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fingerprint
import match

NAME = re.compile(r"rino-export/([0-9a-f-]{36}(?:-keyup)?\.sigmf-(?:data|meta)|manifest\.json)")


def unpack(paths, folder):
    """Takes the expected files out of the archives, and nothing else.

    Args:
        paths: The .tar files.
        folder: Where to.

    Returns:
        The table of contents.
    """
    manifest, seen = None, set()
    for path in paths:
        with tarfile.open(path) as tar:
            for m in tar:
                name = NAME.fullmatch(m.name)
                if not m.isfile() or not name:
                    print(f"left out: {m.name[:100]}")
                    continue
                source = tar.extractfile(m)
                if name[1] == "manifest.json":
                    d = json.load(source)
                    if d.get("format") != "rino-export" or d.get("version") != 1:
                        sys.exit(f"{path} is not an export of this version")
                    if manifest and d["export"] != manifest["export"]:
                        sys.exit(
                            "These files are from different exports. Analyze them one by one."
                        )
                    manifest = d
                    continue
                with open(os.path.join(folder, name[1]), "wb") as fh:
                    while chunk := source.read(1 << 20):
                        fh.write(chunk)
                seen.add(name[1])
    if not manifest:
        sys.exit("There is no RINO export in these files.")
    manifest["seen"] = seen
    return manifest


def digest(path):
    """Returns the SHA-256 of a file.

    Args:
        path: Its path.
    """
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def measure(manifest, folder):
    """Measures again what is there. What is not there keeps the values of the receiver.

    Args:
        manifest: The table of contents.
        folder: Where the files are.

    Returns:
        {"iq": n, "keyup": n, "damaged": [names], "missing": n}
    """
    count = {"iq": 0, "keyup": 0, "damaged": [], "missing": 0}
    for r in manifest["recordings"]:
        good = {}
        for x in r["files"]:
            path = os.path.join(folder, x["name"])
            if x["name"] not in manifest["seen"]:
                count["missing"] += 1
            elif x["sha256"] and digest(path) != x["sha256"]:
                count["damaged"].append(x["name"])
            else:
                good[x["name"]] = path
        iq, up = good.get(r["guid"] + ".sigmf-data"), good.get(r["guid"] + "-keyup.sigmf-data")
        tone, start = r.get("ctcss_expected") or 162.2, None
        if up and r["keyup"]:
            raw = np.fromfile(up, np.int8).astype(np.float32)
            start = raw[: len(raw) // 2 * 2].view(np.complex64), r["keyup"]["rate"]
        if not iq and not start:
            continue
        new = fingerprint.measure(iq, r["iq_rate"], tone, 0.5, start)
        count["iq"] += bool(iq)
        count["keyup"] += bool(start)
        old = r["print"] or {}
        # Without the IQ, only the key-up was measured again.
        r["print"] = {**old, **new}
    return count


def clock(t):
    """Writes a time in UTC.

    Args:
        t: Unix seconds.
    """
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(t))


def f(v, n):
    """Writes a number for the report.

    Args:
        v: The number, or None.
        n: Digits after the point.
    """
    return "-" if v is None else f"{v:.{n}f}"


def score_groups(lists, truth):
    """Counts right, wrong and missed pairs.

    Args:
        lists: Groups of item numbers.
        truth: Name of the radio of each item, or None.

    Returns:
        A dictionary with the numbers.
    """
    where = {i: k for k, g in enumerate(lists) for i in g}
    known = [i for i, t in enumerate(truth) if t]
    right = wrong = missed = 0
    for a, i in enumerate(known):
        for j in known[a + 1 :]:
            same, together = truth[i] == truth[j], where[i] == where[j]
            right += same and together
            wrong += together and not same
            missed += same and not together
    return {"right": right, "wrong": wrong, "missed": missed, "transmissions": len(known)}


def spreads(items, truth):
    """Says how much each value varies within one radio, and between radios.

    Args:
        items: Results of match.combine().
        truth: Name of the radio of each item, or None.

    Returns:
        {value: {"within": x, "between": y, "radios": n}}
    """
    out = {}
    for key in ("carrier", "tone", "deviation", "rise"):
        by = {}
        for x, t in zip(items, truth):
            if t and x[key] is not None:
                v = x[key] if key in ("carrier", "tone") else float(np.log(max(x[key], 0.05)))
                by.setdefault((t, x["frequency"]), []).append(v)
        many = [v for v in by.values() if len(v) > 1]
        if many and len(by) > 1:
            within = float(np.sqrt(np.mean([np.var(v, ddof=1) for v in many])))
            between = float(np.std([np.mean(v) for v in by.values()], ddof=1))
            out[key] = {
                "within": round(within, 4),
                "between": round(between, 4),
                "radios": len(by),
            }
    return out


def main():
    """Runs the whole analysis."""
    ap = argparse.ArgumentParser()
    ap.add_argument("export", nargs="+")
    ap.add_argument("--out", default="results")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    with tempfile.TemporaryDirectory() as folder:
        m = unpack(a.export, folder)
        count = measure(m, folder)
    recs = [r for r in m["recordings"] if r["print"]]
    by_tx = {}
    for r in recs:
        r["key"] = f"{r['site_id']}/{r['sdr']}"
        by_tx.setdefault(r["tx_id"], []).append(r)
    errors = match.sdr_errors(
        [
            (r["tx_id"], r["key"], r["print"]["offset_hz"] / r["frequency"] * 1e6)
            for r in recs
            if r["print"].get("offset_hz") is not None
        ]
    )
    items, txs = [], []
    for tx, rows in by_tx.items():
        c = match.combine(
            [
                {
                    "sdr": r["key"],
                    "frequency": r["frequency"],
                    "snr": r["snr_avg_db"],
                    "print": r["print"],
                }
                for r in rows
            ],
            errors,
        )
        if c:
            items.append(c)
            txs.append(tx)
    if not items:
        sys.exit("No recording in this export has a fingerprint.")
    score, parts = match.compare(items)
    # What people have already decided is the starting point of the suggestions, not of the accuracy.
    known = []
    for tx in txs:
        codes = {r["transmitter"] for r in by_tx[tx] if r["transmitter"]}
        known.append(codes.pop() if len(codes) == 1 else None)
    found = match.groups(score, known)
    free = match.groups(score)
    truth = [next((r["test_radio"] for r in by_tx[tx] if r["test_radio"]), None) for tx in txs]

    day = time.strftime("%Y-%m-%d")
    groups, details, lines = [], [], []
    for g in sorted(found, key=len, reverse=True):
        rows = [r for i in g for r in by_tx[txs[i]]]
        code = next((known[i] for i in g if known[i]), "")
        pairs = [float(score[i, j]) for i in g for j in g if i < j]
        why = {}
        for i in g[:20]:
            for x in match.reasons(parts, i, [j for j in g if j != i][:20]):
                why.setdefault(x["name"], []).append(x["weight"])
        why = sorted(((k, float(np.mean(v))) for k, v in why.items()), key=lambda x: -abs(x[1]))
        entry = {
            "transmitter": code,
            "score": round(float(np.mean(pairs)), 3) if pairs else None,
            "lowest": round(min(pairs), 3) if pairs else None,
            "weights": {k: round(v, 2) for k, v in why},
            "transmissions": [
                {
                    "tx_id": txs[i],
                    "start": clock(min(r["start"] for r in by_tx[txs[i]])),
                    "sites": sorted({r["site_id"] for r in by_tx[txs[i]]}),
                    "test_radio": truth[i],
                    "values": {
                        k: (v.tolist() if isinstance(v, np.ndarray) else v)
                        for k, v in items[i].items()
                    },
                }
                for i in g
            ],
        }
        details.append(entry)
        if len(g) < 2 or all(known[i] for i in g):
            continue
        name = f"Group {len(groups) + 1}"
        text = ", ".join(f"{k} {'fits' if v > 0 else 'differs'} ({v:+.1f})" for k, v in why)
        groups.append(
            {
                "name": name,
                "transmitter": code,
                "score": entry["score"],
                "why": text,
                "members": [r["guid"] for r in rows],
            }
        )
        lines += [
            f"### {name}" + (f", for {code}" if code else ", a new possible transmitter"),
            "",
            f"Score {entry['score'] * 100:.0f} of 100, weakest pair {entry['lowest'] * 100:.0f}. {text}.",
            "",
            "| Time (UTC) | MHz | Sites | Carrier, ppm | Tone, Hz | Tone deviation, Hz | Rise, ms |",
            "|---|---|---|---|---|---|---|",
        ]
        for t in entry["transmissions"]:
            v = t["values"]
            lines.append(
                f"| {t['start']} | {v['frequency'] / 1e6:.4f} | {', '.join(t['sites'])} | {f(v['carrier'], 2)} "
                f"| {f(v['tone'], 3)} | {f(v['deviation'], 0)} | {f(v['rise'], 1)} |"
            )
        lines.append("")

    head = [
        f"# RINO signal analysis, {day}",
        "",
        "**A match is not proof.** "
        + (
            "How often this comparison is right was measured with test radios: see Accuracy."
            if any(truth)
            else "How often this comparison is right has not been measured with known radios yet."
        ),
        "",
        "| | |",
        "|---|---|",
        f"| Recordings | {len(m['recordings'])}, with fingerprint {len(recs)} |",
        f"| Transmissions compared | {len(items)} |",
        f"| Measured again | {count['iq']} with the whole IQ, {count['keyup']} key-ups |",
        f"| Files missing / damaged | {count['missing']} / {len(count['damaged'])} |",
        f"| Proposed groups | {len(groups)} |",
        f"| Transmissions that fit no other | {sum(len(g) == 1 for g in found)} |",
        "",
        "## Frequency error of the SDRs",
        "",
        "Relative to the other SDRs of the same group, and allowed for in the comparison.",
        "",
        "| SDR | Error, ppm | Uncertainty, ppm | Group |",
        "|---|---|---|---|",
        *(f"| {s} | {e:+.2f} | {sd:.2f} | {g} |" for s, (e, sd, g) in sorted(errors.items())),
        "",
    ]
    accuracy = None
    if any(truth):
        accuracy = {**score_groups(free, truth), "spreads": spreads(items, truth)}
        together, same = (
            accuracy["right"] + accuracy["wrong"],
            accuracy["right"] + accuracy["missed"],
        )
        head += [
            "## Accuracy, from the test radios",
            "",
            f"{accuracy['transmissions']} transmissions of {len({t for t in truth if t})} known radios, without using "
            "what people had put together.",
            "",
            f"- **Wrong:** {accuracy['wrong']} of {together} pairs that were put together"
            + (f" ({100 * accuracy['wrong'] / together:.0f} %)" if together else ""),
            f"- **Missed:** {accuracy['missed']} of {same} pairs of the same radio"
            + (f" ({100 * accuracy['missed'] / same:.0f} %)" if same else ""),
            "",
            "| Value | Within one radio | Between radios | Assumed in match.py |",
            "|---|---|---|---|",
            *(
                f"| {k} | {v['within']} | {v['between']} | {match.FEATURES[k][0]} / {match.FEATURES[k][1]} |"
                for k, v in accuracy["spreads"].items()
            ),
            "",
        ]
    with open(os.path.join(a.out, "report.md"), "w") as fh:
        fh.write("\n".join([*head, "## Proposed groups", "", *(lines or ["None."])]) + "\n")
    with open(os.path.join(a.out, "details.json"), "w") as fh:
        json.dump({"count": count, "accuracy": accuracy, "groups": details}, fh, indent=1)
    if groups:
        with open(os.path.join(a.out, f"RINO_{day}_results.json"), "w") as fh:
            json.dump(
                {
                    "format": "rino-results",
                    "version": 1,
                    "name": f"Analysis of {day}",
                    "note": f"{len(items)} transmissions compared, {count['iq']} measured again with the whole IQ.",
                    "groups": groups[:500],
                },
                fh,
                indent=1,
            )
    print("\n".join(head))
    print(f"{len(groups)} groups proposed. Written to {a.out}/")


if __name__ == "__main__":
    main()
