import numpy as np
from obspy import Trace, UTCDateTime

from waveview.contrib.bpptkg.multi_detect_pick import make_multi_class


class _Base:
    def __init__(self, *args, **kwargs):
        self.i = 100
        self.debug = False
        self.received = []

    def _log(self, message):
        pass

    def on_data(self, trace):
        self.received.append(trace)


def _trace(npts):
    return Trace(
        data=np.random.default_rng(0).normal(size=npts).astype("float32"),
        header={"station": "MEPAC", "sampling_rate": 100.0, "starttime": UTCDateTime(2026, 12, 30)},
    )


def test_empty_trace_is_skipped_not_raised():
    det = make_multi_class(_Base, None)(vote_stations=("MEPAC",))
    det.on_data(_trace(0))  # sebelumnya: AttributeError 'NoneType' has no attribute 'taper'
    assert det.received == []


def test_normal_trace_still_processed():
    det = make_multi_class(_Base, None)(vote_stations=("MEPAC",))
    det.on_data(_trace(200))
    assert len(det.received) == 1


# --- on_event_early -------------------------------------------------------

from types import SimpleNamespace  # noqa: E402

T0 = UTCDateTime(2026, 12, 31, 2, 0, 0)


class _EarlyBase(_Base):
    def on_event_confirmed(self, result):
        pass


def _detector(**kw):
    cls = make_multi_class(_EarlyBase, SimpleNamespace(DetectionResult=lambda **k: k))

    class D(cls):
        def on_event_early(self, info):
            self.early.append(info)

    det = D(vote_stations=("MEPAC", "MELAB"), min_sta=2, **kw)
    det.early = []
    return det


def _feed(det, seconds, active_from, active_until):
    """Satu paket 1 s per stasiun; amplitudo 20x di [active_from, active_until)."""
    rng = np.random.default_rng(1)
    for k in range(seconds):
        amp = 20.0 if active_from <= k < active_until else 1.0
        for sta in ("MEPAC", "MELAB"):
            tr = Trace(
                data=(rng.normal(size=100) * amp).astype("float32"),
                header={"station": sta, "sampling_rate": 100.0, "starttime": T0 + k},
            )
            det.on_data(tr)


def test_early_fires_once_for_a_long_event():
    det = _detector()
    _feed(det, seconds=80, active_from=20, active_until=80)
    assert len(det.early) == 1
    assert 18 <= det.early[0]["t_on"] - T0 <= 22  # onset detektor


def test_early_not_fired_for_a_short_event():
    det = _detector()
    _feed(det, seconds=60, active_from=20, active_until=40)  # 20 s < early_after
    assert det.early == []


def test_early_can_be_turned_off():
    det = _detector(early_after=0)
    _feed(det, seconds=80, active_from=20, active_until=80)
    assert det.early == []
