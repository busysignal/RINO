"""Estimates the area a transmission came from, using only how strongly each site heard it.

Radio signals fade with distance, but hills, buildings and antennas change every reading by
several dB. One position would be false precision, so this works out how probable every
square of a grid is, and reports the areas that hold 50% and 90% of the probability.

For each square it asks: with a transmitter here, how likely are these readings, AND how
likely is it that the listening sites which heard nothing would hear nothing? The
transmitter's power is unknown, so all plausible powers are tried and averaged.
"""

import math

import numpy as np

EARTH_KM = 6371.0
LEVEL_1KM = 45.0  # typical dB above noise at 1 km, for a mobile or handheld radio...
LEVEL_SPREAD = 12.0  # ...and how much that varies with power, antenna and band
MARGIN_KM = 30.0  # how far outside the sites to look
CELLS = 160  # squares along the longer side of the grid


def _merc(lat):
    """Converts latitude to the vertical axis of a Web Mercator map.

    Args:
        lat: Degrees.
    """
    return np.degrees(np.log(np.tan(np.pi / 4 + np.radians(lat) / 2)))


def _unmerc(y):
    """Converts the vertical axis of a Web Mercator map to latitude.

    Args:
        y: Position on the axis.
    """
    return np.degrees(2 * np.arctan(np.exp(np.radians(y))) - np.pi / 2)


def _distance_km(lat, lon, lat0, lon0):
    """Returns distances in km. Exact enough for the few miles that matter here.

    Args:
        lat: Latitudes of the first points.
        lon: Longitudes of the first points.
        lat0: Latitude of the other point.
        lon0: Longitude of the other point.
    """
    kx = np.cos(np.radians((lat + lat0) / 2))
    return np.radians(1) * EARTH_KM * np.hypot((lon - lon0) * kx, lat - lat0)


def _log_cdf(z):
    """Log of the normal distribution function (a close approximation, without SciPy)."""
    z = np.maximum(z, -12.0)
    t = 1 / (1 + 0.2316419 * np.abs(z))
    tail = (
        np.exp(-z * z / 2)
        / math.sqrt(2 * math.pi)
        * t
        * (
            0.319381530
            + t * (-0.356563782 + t * (1.781477937 + t * (-1.821255978 + t * 1.330274429)))
        )
    )
    return np.log(np.where(z >= 0, 1 - tail, tail) + 1e-300)


def posterior(heard, silent, exponent, spread, reach_km, cells=None):
    """heard: [(lat, lon, level_db)], silent: [(lat, lon, threshold_db)].

    Returns (latitudes, longitudes, probability of each square).
    """
    cells = cells or CELLS
    lats = np.array([s[0] for s in heard + silent], float)
    lons = np.array([s[1] for s in heard + silent], float)
    mid = float(np.mean(lats[: len(heard)]))
    dlat = MARGIN_KM / (EARTH_KM * math.radians(1))
    dlon = dlat / math.cos(math.radians(mid))
    # Only sites that heard it set the area: a silent site far away must not stretch it.
    h = len(heard)
    y0, y1 = _merc(lats[:h].min() - dlat), _merc(lats[:h].max() + dlat)
    x0, x1 = lons[:h].min() - dlon, lons[:h].max() + dlon
    step = max(y1 - y0, x1 - x0) / cells
    x = np.arange(x0 + step / 2, x1, step)
    lat = _unmerc(np.arange(y1 - step / 2, y0, -step))  # north first, as in an image
    gx, gy = np.meshgrid(x, lat)
    # Within about half a kilometre of a site, distance stops being the main effect.
    loss = [
        10 * exponent * np.log10(np.maximum(_distance_km(gy, gx, a, b), 0.5))
        for a, b in zip(lats, lons)
    ]
    total = None
    for level in np.arange(LEVEL_1KM - 45, LEVEL_1KM + 46, 3.0):
        logp = np.full(gx.shape, -0.5 * ((level - LEVEL_1KM) / LEVEL_SPREAD) ** 2)
        for (_, _, db), l in zip(heard, loss):
            logp -= 0.5 * ((db - (level - l)) / spread) ** 2
        for (_, _, threshold), l in zip(silent, loss[h:]):
            logp += _log_cdf((threshold - (level - l)) / spread)
        total = logp if total is None else np.logaddexp(total, logp)
    # A station working the repeater is more likely near the network than far outside it.
    total -= 0.5 * (_distance_km(gy, gx, lats.mean(), lons.mean()) / reach_km) ** 2
    # Mercator squares cover less ground further north.
    p = np.exp(total - total.max()) * np.cos(np.radians(gy)) ** 2
    return lat, x, p / p.sum()


def regions(p):
    """2 = the smallest area holding 50% of the probability, 1 = 90%, 0 = the rest."""
    order = np.sort(p.ravel())[::-1]
    total = np.cumsum(order)
    out = np.zeros(p.shape, np.uint8)
    out[p >= order[min(np.searchsorted(total, 0.9), len(order) - 1)]] = 1
    out[p >= order[min(np.searchsorted(total, 0.5), len(order) - 1)]] = 2
    return out


def estimate(heard, silent, exponent, spread, reach_miles):
    """The estimated areas, ready for the web page: a small picture and its position."""
    lat, lon, p = posterior(heard, silent, exponent, spread, reach_miles * 1.609)
    marks = regions(p)
    side = (lon[1] - lon[0]) * math.radians(1) * EARTH_KM / 1.609
    square_miles = (side * np.cos(np.radians(lat))) ** 2
    rows, cols = np.flatnonzero(marks.any(1)), np.flatnonzero(marks.any(0))
    cut = marks[rows[0] : rows[-1] + 1, cols[0] : cols[-1] + 1]
    half = (lon[1] - lon[0]) / 2
    return {
        "rows": ["".join(map(str, r)) for r in cut.tolist()],
        "south": float(_unmerc(_merc(lat[rows[-1]]) - half)),
        "north": float(_unmerc(_merc(lat[rows[0]]) + half)),
        "west": float(lon[cols[0]] - half),
        "east": float(lon[cols[-1]] + half),
        "area50": round(float(((marks == 2).sum(1) * square_miles).sum()), 1),
        "area90": round(float(((marks >= 1).sum(1) * square_miles).sum()), 1),
        "heard": len(heard),
        "silent": len(silent),
    }
