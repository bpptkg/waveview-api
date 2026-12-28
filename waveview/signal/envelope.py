import hashlib
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np
from django.core.cache import cache
from obspy import Stream, Trace, UTCDateTime

logger = logging.getLogger(__name__)

MAX_POINTS_LIMIT = 20_000

# Late packets can still change a finished window, so recent windows aren't cached.
CACHE_MIN_AGE = 10 * 60
CACHE_SETTLED_AGE = 24 * 60 * 60
CACHE_RECENT_TTL = 5 * 60
CACHE_SETTLED_TTL = 60 * 60


@dataclass(frozen=True)
class Envelope:
    trace: Trace
    quantiles: tuple[float, float]


def compute_envelope(
    stream: Stream, start: float, end: float, max_points: int
) -> Envelope | None:
    duration = end - start
    traces = [trace for trace in stream if trace.stats.npts > 0]
    if not traces or duration <= 0:
        return None

    # Buckets narrower than two samples could be empty and look like gaps.
    sampling_rate = min(trace.stats.sampling_rate for trace in traces)
    max_points = min(max_points, MAX_POINTS_LIMIT)
    n_buckets = max(min(max_points // 2, int(duration * sampling_rate / 2)), 1)

    low = np.full(n_buckets, np.inf)
    high = np.full(n_buckets, -np.inf)
    samples = []

    for trace in traces:
        data = np.asarray(trace.data, dtype=np.float64)
        offset = trace.stats.starttime.timestamp - start
        times = offset + np.arange(len(data)) / trace.stats.sampling_rate
        valid = np.isfinite(data) & (times >= 0) & (times <= duration)
        data = data[valid]
        if len(data) == 0:
            continue
        # The offset keeps float error from moving samples on a bucket edge.
        index = (times[valid] * n_buckets / duration + 1e-6).astype(np.int64)
        index = np.minimum(index, n_buckets - 1)

        buckets, first = np.unique(index, return_index=True)
        low[buckets] = np.minimum(low[buckets], np.minimum.reduceat(data, first))
        high[buckets] = np.maximum(high[buckets], np.maximum.reduceat(data, first))
        samples.append(data)

    if not samples:
        return None

    filled = np.isfinite(low)
    occupied = np.flatnonzero(filled)
    window = slice(occupied[0], occupied[-1] + 1)
    empty = ~filled[window]

    values = np.empty(2 * len(empty), dtype=np.float32)
    values[0::2] = np.where(empty, 0, low[window])
    values[1::2] = np.where(empty, 0, high[window])

    bucket_width = duration / n_buckets
    header = {
        "starttime": UTCDateTime(start + occupied[0] * bucket_width),
        "sampling_rate": 2 / bucket_width,
    }
    q5, q95 = np.percentile(np.concatenate(samples), (5, 95))
    return Envelope(
        trace=Trace(np.ma.masked_array(values, mask=np.repeat(empty, 2)), header),
        quantiles=(float(q5), float(q95)),
    )


def get_cache_ttl(end: float, now: float) -> int:
    age = now - end
    if age < CACHE_MIN_AGE:
        return 0
    return CACHE_RECENT_TTL if age < CACHE_SETTLED_AGE else CACHE_SETTLED_TTL


def get_cached_envelope(
    params: dict[str, Any],
    end: float,
    compute: Callable[[], Envelope | None],
    bypass_cache: bool = False,
) -> Envelope | None:
    ttl = get_cache_ttl(end, time.time())
    if ttl == 0:
        return compute()

    digest = hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()
    key = f"envelope:v1:{digest}"

    if not bypass_cache:
        try:
            cached = cache.get(key)
        except Exception as e:
            logger.warning(f"Failed to read envelope from cache: {e}")
            cached = None
        if cached is not None:
            return cached[0]

    envelope = compute()
    try:
        cache.set(key, (envelope,), ttl)
    except Exception as e:
        logger.warning(f"Failed to write envelope to cache: {e}")
    return envelope
