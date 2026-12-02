from __future__ import annotations

import re
import statistics
from dataclasses import dataclass
from datetime import datetime, timezone

# Sama dengan autoclass [profil] Merapi (RF_1/APG_1 = barat, RF_2/APG_2 = selatan).
WEST_RIVERS = frozenset({"sat_1", "sat_2", "bebeng"})
SOUTH_RIVERS = frozenset({"krasak", "boyong"})
SPIKE_DELTA_C = 5.0
TIDAK_TERDETEKSI = "Tidak terdeteksi"
ARAH_BARAT = "Barat"
ARAH_SELATAN = "Selatan"
# VEPS stores RF/APG as ROCKFALL/AWANPANAS; APG is awan panas guguran.
RF_APG_TYPES = frozenset({"rf", "apg", "rockfall", "awanpanas"})

# Order matters: on equal rises the first river wins, as in autoclass.
DISPLAY_NAMES = {
    "sat_1": "Sat_1",
    "sat_2": "Sat_2",
    "bebeng": "Bebeng",
    "krasak": "Krasak",
    "boyong": "Boyong",
}
_RIVER_ORDER = {key: index for index, key in enumerate(DISPLAY_NAMES)}

NOTE_START = "[thermal-direction]"
NOTE_END = "[/thermal-direction]"
_NOTE_BLOCK = re.compile(
    re.escape(NOTE_START) + r".*?" + re.escape(NOTE_END),
    re.DOTALL,
)


@dataclass(frozen=True)
class ThermalSample:
    river: str
    time: datetime
    temperature: float


@dataclass(frozen=True)
class DirectionResult:
    hasil_akhir: str
    arah: str
    winner: str | None = None
    spike_time: datetime | None = None


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def river_key(name: str) -> str:
    return name.strip().casefold()


def display_river(name: str) -> str:
    cleaned = name.strip()
    return DISPLAY_NAMES.get(river_key(cleaned), cleaned)


def arah_for(name: str) -> str:
    key = river_key(name)
    if key in WEST_RIVERS:
        return ARAH_BARAT
    if key in SOUTH_RIVERS:
        return ARAH_SELATAN
    return TIDAK_TERDETEKSI


def is_rf_or_apg(code: str | None, name: str | None) -> bool:
    """True when event type code or name is RF or APG, ignoring case."""
    for value in (code, name):
        if value and value.strip().casefold() in RF_APG_TYPES:
            return True
    return False


def classify(event_time: datetime, samples: list[ThermalSample]) -> DirectionResult:
    """
    Same rule as autoclass: a river spikes when its peak at/after the event is
    at least 5°C above its pre-event median. The largest spike wins.
    """
    event_time = _as_utc(event_time)
    grouped: dict[str, list[ThermalSample]] = {}
    labels: dict[str, str] = {}
    for sample in samples:
        if not sample.river or not sample.river.strip():
            continue
        key = river_key(sample.river)
        grouped.setdefault(key, []).append(sample)
        labels.setdefault(key, display_river(sample.river))

    spikes: list[tuple[float, int, str, datetime]] = []
    for key, rows in grouped.items():
        before = [row.temperature for row in rows if _as_utc(row.time) < event_time]
        after = [row for row in rows if _as_utc(row.time) >= event_time]
        if not before or not after:
            continue
        # Earliest sample wins among equal peaks.
        peak = min(after, key=lambda row: (-row.temperature, _as_utc(row.time)))
        delta = peak.temperature - statistics.median(before)
        if delta >= SPIKE_DELTA_C:
            order = _RIVER_ORDER.get(key, len(_RIVER_ORDER))
            # Rounded so float noise cannot break a tie (same as cek_arah_termal.py).
            spikes.append((round(delta, 2), order, labels[key], _as_utc(peak.time)))

    if not spikes:
        return DirectionResult(
            hasil_akhir=TIDAK_TERDETEKSI,
            arah=TIDAK_TERDETEKSI,
        )

    _delta, _order, winner, spike_time = min(
        spikes, key=lambda item: (-item[0], item[1], item[2])
    )
    return DirectionResult(
        hasil_akhir=winner,
        arah=arah_for(winner),
        winner=winner,
        spike_time=spike_time,
    )


def render_thermal_note(result: DirectionResult, classified_at: datetime) -> str:
    winner = result.winner or "-"
    return (
        f"{NOTE_START}\n"
        f"hasil_akhir: {result.hasil_akhir}\n"
        f"arah: {result.arah}\n"
        f"winner: {winner}\n"
        f"classified_at: {classified_at.isoformat()}\n"
        f"{NOTE_END}"
    )


def upsert_thermal_note(
    note: str | None, result: DirectionResult, classified_at: datetime
) -> str:
    block = render_thermal_note(result, classified_at)
    text = note or ""
    if _NOTE_BLOCK.search(text):
        return _NOTE_BLOCK.sub(block, text).strip()
    text = text.rstrip()
    if not text:
        return block
    return f"{text}\n\n{block}"
