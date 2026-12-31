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
