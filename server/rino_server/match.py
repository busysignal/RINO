"""2.6: compares fingerprints, and says how likely two transmissions came from the same transmitter.

The same file is part of the analysis skill. It needs only NumPy.

Each measured value is weighed in the same way: how likely is this difference if it is one radio, and
how likely if these are two radios picked by chance? The logarithms of these ratios are added up. A
value that all radios share, such as the usual tone deviation, therefore says little even if it is
equal, and one that differs too much counts against a match.

How much radios differ from each other is so far an ASSUMPTION, see FEATURES. It must be corrected with
transmissions of known radios. Until then, a score orders the matches, but it is not a probability
that anybody has checked. A match is never proof.
"""

import numpy as np

VERSION = 1
CHANCE = 0.05  # before anything is measured: how often two transmissions have the same source
SUGGEST = 0.8  # scores from here on are suggested
# For each value: how much it varies for one radio, and how much between two radios.
# Unit, and where the numbers come from:
#   carrier   ppm. Handheld radios are allowed 2.5 ppm. One radio moves with its temperature
#   tone      Hz. Made by a divider or a table, so models differ, and one radio hardly changes
#   deviation share of the value. Set by hand or in the factory, about 500 to 800 Hz
#   rise      share of the value. The power of the transmitter coming up
#   curve     share of the larger curve. How the frequency settles after the key-up
FEATURES = {
    "carrier": (0.25, 1.8),
    "tone": (0.015, 0.12),
    "deviation": (0.03, 0.18),
    "rise": (0.25, 0.9),
    "curve": (0.12, 0.8),
}
# These say above all which MODEL it is: all radios of one model have the same tone table and the same
# synthesizer. However well they fit, together they count only as much as "the same model" is worth,
# if about every fifth radio is of the same model.
MODEL = ("tone", "rise", "curve")
MODEL_MOST = 1.6
WORST = -8.0  # one value alone cannot count more against a match than this
SDR_PPM = 0.5  # uncertainty of an SDR's own error, if it could not be compared with other sites
NAMES = {
    "carrier": "Carrier frequency",
    "tone": "CTCSS frequency",
    "deviation": "CTCSS deviation",
    "rise": "Rise of the power",
    "curve": "Key-up curve",
    "lines": "Steady oscillations",
}


def sdr_errors(readings):
    """Works out the frequency error of each SDR from transmissions that several of them heard.

    All sites hear the same carrier, so what they disagree about is their own error.

    Args:
        readings: [(transmission, SDR, measured carrier error in ppm), ...].

    Returns:
        {SDR: (error in ppm, uncertainty in ppm, group)}. Within a group the errors are relative to
        each other. SDRs of different groups never heard the same transmission.
    """
    by_tx = {}
    for tx, sdr, ppm in readings:
        by_tx.setdefault(tx, {}).setdefault(sdr, []).append(ppm)
    by_tx = {t: {s: float(np.median(v)) for s, v in d.items()} for t, d in by_tx.items()}
    group = {s: s for d in by_tx.values() for s in d}

    def root(s):
        """Finds the name of an SDR's group.

        Args:
            s: The SDR.
        """
        while group[s] != s:
            s = group[s]
        return s

    shared = {t: d for t, d in by_tx.items() if len(d) > 1}
    for d in shared.values():
        first, *others = (root(s) for s in d)
        for o in others:
            group[root(o)] = root(first)
    error = dict.fromkeys(group, 0.0)
    left = {s: [] for s in group}
    for _ in range(60 if shared else 0):
        left = {s: [] for s in group}
        for d in shared.values():
            radio = float(np.median([v - error[s] for s, v in d.items()]))
            for s, v in d.items():
                left[s].append(v - radio)
        error = {s: float(np.median(v)) if v else 0.0 for s, v in left.items()}
        # Only differences are known, so the middle of each group is set to 0.
        for g in {root(s) for s in group}:
            members = [s for s in group if root(s) == g]
            middle = float(np.mean([error[s] for s in members]))
            for s in members:
                error[s] -= middle
    out = {}
    for s in group:
        spread = (
            float(np.std([v - error[s] for v in left[s]])) if len(left[s]) > 2 else SDR_PPM / 2
        )
        out[s] = (error[s], max(spread, 0.05) if left[s] else SDR_PPM / 2, root(s))
    return out


def combine(receptions, errors):
    """Makes one set of values from all sites that heard a transmission.

    Args:
        receptions: Dictionaries with sdr (site and SDR), frequency, snr and print.
        errors: The result of sdr_errors().

    Returns:
        A dictionary with the values, or None if nothing was measured.
    """
    good = [r for r in receptions if (r["print"] or {}).get("offset_hz") is not None]
    if not good and not any((r["print"] or {}).get("keyup") for r in receptions):
        return None
    good.sort(key=lambda r: -(r["snr"] or 0))
    out = {
        "frequency": receptions[0]["frequency"],
        "carrier": None,
        "carrier_sd": None,
        "group": None,
        "tone": None,
        "tone_sd": None,
        "deviation": None,
        "rise": None,
        "curve": None,
        "lines": [],
    }
    if good:
        # The largest group of SDRs whose errors are known relative to each other.
        groups = {}
        for r in good:
            ppm = r["print"]["offset_hz"] / r["frequency"] * 1e6
            e, sd, g = errors.get(r["sdr"], (0.0, SDR_PPM / 2, r["sdr"]))
            groups.setdefault(g, []).append((ppm - e, sd))
        g, values = max(groups.items(), key=lambda x: len(x[1]))
        out["group"] = g
        out["carrier"] = float(np.median([v for v, _ in values]))
        out["carrier_sd"] = float(np.mean([s for _, s in values]) / np.sqrt(len(values)))
        tones = [
            (r["print"]["tone_hz"], r["print"].get("tone_error_hz") or 0.02)
            for r in good
            if r["print"].get("tone_hz")
        ]
        if tones:
            best = min(tones, key=lambda x: x[1])
            out["tone"], out["tone_sd"] = best
            devs = [r["print"]["tone_dev_hz"] for r in good if r["print"].get("tone_dev_hz")]
            out["deviation"] = float(np.median(devs))
        # A whine must be heard by most sites, otherwise it belongs to a receiver.
        seen = [r["print"].get("lines") or [] for r in good]
        out["lines"] = [
            f
            for f, _ in seen[0]
            if 2 * sum(any(abs(f - g) <= 4 for g, _ in s) for s in seen) > len(seen)
        ]
    ups = [r["print"]["keyup"] for r in receptions if (r["print"] or {}).get("keyup")]
    ups = sorted((k for k in ups if k["snr_db"] >= 12), key=lambda k: -k["snr_db"])[:3]
    if ups:
        out["curve"] = np.median([k["curve"] for k in ups], axis=0)
        rises = [k["rise_ms"] for k in ups if k.get("rise_ms")]
        out["rise"] = float(np.median(rises)) if rises else None
    return out


def weigh(d, same, other):
    """Compares how likely a difference is for one radio and for two.

    Args:
        d: The difference.
        same: How much one radio varies.
        other: How much two radios differ.

    Returns:
        The logarithm of the ratio. Above 0 it speaks for one radio.
    """
    other = np.hypot(same, other)
    return np.maximum(np.log(other / same) - d**2 / 2 * (1 / same**2 - 1 / other**2), WORST)


def compare(items):
    """Compares all transmissions with each other.

    Args:
        items: Results of combine().

    Returns:
        (scores from 0 to 1, {feature: weights}), each a square table. Transmissions on different
        frequencies get a score of 0: many radios have a transmitter of its own for each band.
    """
    n = len(items)

    def column(key):
        """Collects one value of all items.

        Args:
            key: Its name.
        """
        return np.array([np.nan if x[key] is None else x[key] for x in items], float)

    parts = {}
    # Carrier: only between SDRs whose errors are known relative to each other.
    v, sd = column("carrier"), column("carrier_sd")
    one, two = FEATURES["carrier"]
    names = np.array([str(x["group"]) for x in items])
    w = weigh(v[:, None] - v[None], np.sqrt(one**2 + sd[:, None] ** 2 + sd[None] ** 2), two)
    parts["carrier"] = np.where(names[:, None] == names[None], w, 0.0)
    v, sd = column("tone"), column("tone_sd")
    one, two = FEATURES["tone"]
    parts["tone"] = weigh(
        v[:, None] - v[None], np.sqrt(one**2 + sd[:, None] ** 2 + sd[None] ** 2), two
    )
    for key in ("deviation", "rise"):
        v = np.log(np.clip(column(key), 0.05, None))
        parts[key] = weigh(v[:, None] - v[None], *FEATURES[key])
    # The curves: the size of their difference, against the size of the larger one.
    have = np.array([x["curve"] is not None for x in items])
    length = max((len(x["curve"]) for x in items if x["curve"] is not None), default=1)
    c = np.zeros((n, length))
    for i, x in enumerate(items):
        if have[i]:
            c[i, : len(x["curve"])] = x["curve"]
    c = c[:, :40]  # later on there is only the voice
    size = np.sqrt((c**2).sum(axis=1))
    apart = np.sqrt(np.maximum(size[:, None] ** 2 + size[None] ** 2 - 2 * c @ c.T, 0))
    # Small curves are mostly noise: 150 Hz of it are allowed for.
    noise = 150 * np.sqrt(c.shape[1])
    ratio = apart / np.maximum(np.maximum(size[:, None], size[None]), 3 * noise)
    parts["curve"] = np.where(have[:, None] & have[None], weigh(ratio, *FEATURES["curve"]), 0.0)
    # Steady oscillations: rare, so the same one in both says much. A missing one can be noise.
    lines = np.zeros((n, n))
    with_lines = [i for i, x in enumerate(items) if x["lines"]]
    for i in with_lines:
        for j in with_lines:
            both = sum(any(abs(a - b) <= 4 for b in items[j]["lines"]) for a in items[i]["lines"])
            lines[i, j] = min(1.5 * both, 3.0) if both else -0.5
    parts["lines"] = np.minimum(lines, lines.T)
    parts = {k: np.nan_to_num(w, nan=0.0) for k, w in parts.items()}
    model = sum(parts[k] for k in MODEL)
    # Shared out, so that the parts still add up to the total.
    share = np.where(model > MODEL_MOST, MODEL_MOST / np.maximum(model, 1e-9), 1.0)
    for k in MODEL:
        parts[k] = parts[k] * share
    total = sum(parts.values()) + np.log(CHANCE / (1 - CHANCE))
    # With fewer than two values nothing can be said.
    used = sum((np.abs(w) > 1e-9).astype(int) for w in parts.values())
    f = column("frequency")
    score = 1 / (1 + np.exp(-np.clip(total, -40, 40)))
    score = np.where((used >= 2) & (np.abs(f[:, None] - f[None]) < 5000), score, 0.0)
    np.fill_diagonal(score, 1.0)
    return score, parts


def groups(score, start=None, apart=()):
    """Puts transmissions together that all fit each other, not only one after the other.

    Args:
        score: The table from compare().
        start: Number of the known transmitter of each item, or None for free ones. Those with the
            same number stay together, and those with different ones apart.
        apart: Pairs that people have separated.

    Returns:
        A list of lists of item numbers.
    """
    n = len(score)
    start = start or [None] * n
    logit = np.log(np.clip(score, 1e-6, 1 - 1e-6) / np.clip(1 - score, 1e-6, 1))
    for i, j in apart:
        logit[i, j] = logit[j, i] = -1e6
    clusters, where = {}, {}
    for i, s in enumerate(start):
        key = ("known", s) if s is not None else ("free", i)
        clusters.setdefault(key, []).append(i)
        where[i] = key
    a, b = np.nonzero(np.triu(score >= SUGGEST, 1))
    for k in np.argsort(-logit[a, b], kind="stable"):
        x, y = where[a[k]], where[b[k]]
        if x == y or x[0] == y[0] == "known":
            continue
        # The mean over all pairs decides, so that a chain of small steps does not join strangers.
        if logit[np.ix_(clusters[x], clusters[y])].mean() < np.log(SUGGEST / (1 - SUGGEST)):
            continue
        if y[0] == "known":
            x, y = y, x
        for i in clusters.pop(y):
            clusters[x].append(i)
            where[i] = x
    return [sorted(c) for c in clusters.values()]


def reasons(parts, i, others):
    """Says in words what speaks for and against a match.

    Args:
        parts: The second result of compare().
        i: One item.
        others: Numbers of the items that it is compared with.

    Returns:
        [{"name", "weight", "word"}, ...], the weightiest first.
    """
    out = []
    for key, w in parts.items():
        v = float(np.mean([w[i, j] for j in others])) if others else 0.0
        if abs(v) < 0.05:
            continue
        word = (
            "fits well"
            if v > 1
            else "fits"
            if v > 0
            else "differs a little"
            if v > -2
            else "differs"
        )
        out.append({"name": NAMES[key], "weight": round(v, 1), "word": word})
    return sorted(out, key=lambda x: -abs(x["weight"]))
