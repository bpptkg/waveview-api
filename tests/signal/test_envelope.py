import struct
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest
import zstandard as zstd
from django.core.cache.backends.locmem import LocMemCache
from obspy import Stream, Trace, UTCDateTime

from waveview.inventory.datastream import build_contiguous_traces
from waveview.signal import envelope as envelope_module
from waveview.signal.encoder import StreamData, StreamEncoder
from waveview.signal.envelope import (
    CACHE_RECENT_TTL,
    CACHE_SETTLED_TTL,
    Envelope,
    compute_envelope,
    get_cache_ttl,
    get_cached_envelope,
)
from waveview.signal.fetcher import FetcherRequestData, TimescaleStreamFetcher
from waveview.signal.filtering import FilterRequestData, TimescaleFilterAdapter

T0 = datetime(2024, 6, 1, tzinfo=timezone.utc)
START = T0.timestamp()


def make_row(offset: float, data: np.ndarray, sr: float = 100.0) -> tuple:
    st = T0 + timedelta(seconds=offset)
    et = st + timedelta(seconds=(len(data) - 1) / sr)
    buf = zstd.ZstdCompressor().compress(data.tobytes())
    return st, et, sr, data.dtype.str, buf


def make_trace(offset: float, data: np.ndarray, sr: float = 100.0) -> Trace:
    header = {"starttime": UTCDateTime(START + offset), "sampling_rate": sr}
    return Trace(data=data, header=header)


def test_joins_adjacent_packets() -> None:
    data = np.arange(1000, dtype=np.int32)
    rows = [make_row(i / 100, data[i : i + 200]) for i in range(0, 1000, 200)]
    st = build_contiguous_traces(rows)
    assert len(st) == 1
    np.testing.assert_array_equal(st[0].data, data)
    assert st[0].stats.starttime == UTCDateTime(T0)


def test_drops_overlapping_samples() -> None:
    data = np.arange(500, dtype=np.int32)
    rows = [
        make_row(0, data[:201]),
        make_row(0.5, data[50:100]),
        make_row(2, data[200:]),
    ]
    st = build_contiguous_traces(rows)
    assert len(st) == 1
    np.testing.assert_array_equal(st[0].data, data)


def test_splits_on_gap_and_format_change() -> None:
    ints = np.ones(100, dtype=np.int32)
    rows = [
        make_row(0, ints),
        make_row(2, ints),
        make_row(3, ints.astype(np.float32)),
        make_row(4, np.ones(50, dtype=np.float32), sr=50.0),
    ]
    st = build_contiguous_traces(rows)
    assert [tr.stats.npts for tr in st] == [100, 100, 100, 50]
    assert st[1].stats.starttime == UTCDateTime(T0) + 2


def test_no_rows() -> None:
    assert len(build_contiguous_traces([])) == 0


def test_envelope_keeps_every_peak() -> None:
    data = np.random.default_rng(1).normal(size=180_000)
    data[12_345] = 500
    data[99_999] = -700
    env = compute_envelope(Stream([make_trace(0, data)]), START, START + 1800, 4000)
    values = env.trace.data
    assert len(values) == 4000
    assert not np.ma.getmaskarray(values).any()
    expected = data.reshape(2000, 90)
    np.testing.assert_allclose(values[0::2], expected.min(axis=1), rtol=1e-6)
    np.testing.assert_allclose(values[1::2], expected.max(axis=1), rtol=1e-6)
    np.testing.assert_allclose(env.quantiles, np.percentile(data, (5, 95)))
    assert env.trace.stats.sampling_rate == pytest.approx(4000 / 1800)


def test_envelope_masks_gap_and_trims_ends() -> None:
    ones = np.ones(1000)
    st = Stream([make_trace(10, ones), make_trace(40, ones)])
    env = compute_envelope(st, START, START + 100, 200)
    mask = np.ma.getmaskarray(env.trace.data)
    assert env.trace.stats.starttime == UTCDateTime(START + 10)
    np.testing.assert_array_equal(mask, np.repeat([False, True, False], [20, 40, 20]))


@pytest.mark.parametrize("sr", [1.0, 20.0, 100 / 3])
def test_low_sampling_rate_has_no_false_gaps(sr: float) -> None:
    data = np.ones(int(600 * sr))
    env = compute_envelope(
        Stream([make_trace(0, data, sr)]), START, START + 600, 100_000
    )
    assert not np.ma.getmaskarray(env.trace.data).any()


def test_envelope_without_data() -> None:
    assert compute_envelope(Stream(), START, START + 10, 100) is None
    nan = Stream([make_trace(0, np.full(100, np.nan))])
    assert compute_envelope(nan, START, START + 1, 100) is None


def decode(blob: bytes) -> SimpleNamespace:
    raw = zstd.ZstdDecompressor().decompress(blob)
    offset = 4 + 3 * 64 + 16 + 8 + 4
    n, low, high = struct.unpack_from("<iff", raw, offset)
    offset += 12
    values = np.frombuffer(raw, "<f4", n, offset)
    offset += 4 * n
    mask = [bool(raw[offset + i // 8] & (1 << i % 8)) for i in range(n)]
    offset += -(-n // 8)
    return SimpleNamespace(
        values=values, mask=mask, min=low, max=high, trailer=raw[offset:]
    )


def encode(trace: Trace, quantiles: tuple[float, float] | None = None) -> bytes:
    return StreamEncoder().encode_stream(
        StreamData(
            request_id="r",
            channel_id="c",
            command="stream.fetch",
            start=0,
            end=1,
            trace=trace,
            quantiles=quantiles,
        )
    )


def test_encoder_mask_order_range_and_trailer() -> None:
    mask = np.zeros(11, dtype=bool)
    mask[[1, 9]] = True
    values = np.arange(11, dtype=np.float32)
    values[1] = 999
    trace = make_trace(0, np.ma.masked_array(values, mask=mask))

    packet = decode(encode(trace, (2.5, 7.5)))
    assert packet.mask == mask.tolist()
    assert (packet.min, packet.max) == (0, 10)
    assert struct.unpack("<ff", packet.trailer) == (2.5, 7.5)

    assert decode(encode(trace)).trailer == b""


def test_encoder_fully_masked() -> None:
    packet = decode(encode(make_trace(0, np.ma.masked_all(4, dtype=np.float32))))
    assert (packet.min, packet.max) == (0, 0)


def test_cache_ttl() -> None:
    now = 1_000_000.0
    assert get_cache_ttl(now + 60, now) == 0
    assert get_cache_ttl(now - 60, now) == 0
    assert get_cache_ttl(now - 3600, now) == CACHE_RECENT_TTL
    assert get_cache_ttl(now - 7 * 86400, now) == CACHE_SETTLED_TTL


@pytest.fixture
def local_cache():
    cache = LocMemCache("envelope-tests", {})
    cache.clear()
    with patch.object(envelope_module, "cache", cache):
        yield cache


def test_cache_hit_bypass_and_recent(local_cache) -> None:
    calls = []

    def compute() -> Envelope:
        calls.append(1)
        return Envelope(make_trace(0, np.arange(4)), (float(len(calls)), 0.0))

    old = time.time() - 7200
    assert get_cached_envelope({"a": 1}, old, compute).quantiles[0] == 1
    assert get_cached_envelope({"a": 1}, old, compute).quantiles[0] == 1
    assert get_cached_envelope({"a": 2}, old, compute).quantiles[0] == 2
    assert get_cached_envelope({"a": 1}, old, compute, True).quantiles[0] == 3
    assert get_cached_envelope({"a": 1}, old, compute).quantiles[0] == 3

    recent = time.time() - 60
    get_cached_envelope({"a": 1}, recent, compute)
    get_cached_envelope({"a": 1}, recent, compute)
    assert len(calls) == 5


def test_cache_failure_still_computes() -> None:
    with patch.object(envelope_module, "cache") as cache:
        cache.get.side_effect = ConnectionRefusedError
        cache.set.side_effect = ConnectionRefusedError
        result = get_cached_envelope({}, 0, lambda: None)
    assert result is None
    cache.set.assert_called_once()


FILTER = {
    "filterType": "bandpass",
    "filterOptions": {"freqmin": 1.0, "freqmax": 10.0, "order": 4, "zerophase": True},
    "taperType": "none",
    "taperWidth": 0.0,
}


@pytest.mark.parametrize(
    "adapter, request_type, extra",
    [
        (TimescaleStreamFetcher, FetcherRequestData, {}),
        (TimescaleFilterAdapter, FilterRequestData, FILTER),
    ],
)
def test_adapters_return_envelope(local_cache, adapter, request_type, extra) -> None:
    t = np.arange(60_000) / 100
    data = (1000 + 100 * np.sin(2 * np.pi * 5 * t)).astype(np.int32)
    rows = [make_row(i / 100, data[i : i + 200]) for i in range(0, 60_000, 200)]
    payload = request_type.from_raw_data(
        {
            "requestId": "r",
            "channelId": "c",
            "start": START * 1000,
            "end": (START + 600) * 1000,
            "maxPoints": 400,
            **extra,
        }
    )
    channel = SimpleNamespace(id="c", get_datastream_id=lambda: "datastream_c")
    module = adapter.__module__
    with patch(f"{module}.Channel.objects.get", return_value=channel):
        instance = adapter()
        with patch.object(instance.datastream.db, "query", return_value=rows) as query:
            run = getattr(instance, "fetch", None) or instance.filter
            packet = decode(run(payload))
            assert decode(run(payload)).trailer == packet.trailer
    assert query.call_count == 1
    assert len(packet.values) == 400
    assert not any(packet.mask)
    np.testing.assert_allclose(packet.values[20:-20:2], -100, atol=3)
    np.testing.assert_allclose(packet.values[21:-20:2], 100, atol=3)
    assert len(packet.trailer) == 8
