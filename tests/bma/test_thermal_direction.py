import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

from waveview.contrib.bma.thermal_direction.bulletin import (
    ThermalBulletinError,
    push_bulletin_direction,
)
from waveview.contrib.bma.thermal_direction.classifier import (
    ThermalSample,
    classify,
    is_rf_or_apg,
    upsert_thermal_note,
)
from waveview.contrib.bma.thermal_direction.client import ThermalAxisClient


EVENT = datetime(2026, 9, 23, 10, 0, tzinfo=timezone.utc)


def sample(river: str, minutes: float, temperature: float) -> ThermalSample:
    return ThermalSample(
        river=river,
        time=EVENT + timedelta(minutes=minutes),
        temperature=temperature,
    )


class ClassifyThermalDirectionTest(unittest.TestCase):
    def test_largest_spike_wins_over_earliest(self) -> None:
        samples = [
            sample("Krasak", -5, 20),
            sample("Krasak", -1, 22),
            sample("Krasak", 1, 27),
            sample("Bebeng", -5, 18),
            sample("Bebeng", -1, 18),
            sample("Bebeng", 2, 40),
        ]
        result = classify(EVENT, samples)
        self.assertEqual(result.hasil_akhir, "Bebeng")
        self.assertEqual(result.arah, "Barat")
        self.assertEqual(result.winner, "Bebeng")
        self.assertEqual(result.spike_time, EVENT + timedelta(minutes=2))

    def test_sat_1_and_sat_2_are_separate_series(self) -> None:
        # Merged, the median would be 20 and Sat_2 at 20 would not spike.
        samples = [
            sample("Sat_1", -4, 30),
            sample("Sat_1", 1, 30),
            sample("Sat_2", -4, 10),
            sample("sat_2", 1, 20),
        ]
        result = classify(EVENT, samples)
        self.assertEqual(result.hasil_akhir, "Sat_2")
        self.assertEqual(result.arah, "Barat")

    def test_equal_rise_goes_to_first_river_in_autoclass_order(self) -> None:
        samples = [
            sample("Boyong", -1, 10),
            sample("Boyong", 1, 20),
            sample("Sat_2", -1, 10),
            sample("Sat_2", 2, 20),
        ]
        result = classify(EVENT, samples)
        self.assertEqual(result.hasil_akhir, "Sat_2")

    def test_direction_split_matches_autoclass(self) -> None:
        from waveview.contrib.bma.thermal_direction.classifier import arah_for

        for river in ("Sat_1", "Sat_2", "Bebeng"):
            self.assertEqual(arah_for(river), "Barat")
        for river in ("Krasak", "Boyong"):
            self.assertEqual(arah_for(river), "Selatan")
        for river in ("Sat", "Putih", "Lamat", "Senowo"):
            self.assertEqual(arah_for(river), "Tidak terdeteksi")

    def test_no_samples_is_tidak_terdeteksi(self) -> None:
        result = classify(EVENT, [])
        self.assertEqual(result.hasil_akhir, "Tidak terdeteksi")
        self.assertEqual(result.arah, "Tidak terdeteksi")
        self.assertIsNone(result.winner)

    def test_samples_below_threshold_are_tidak_terdeteksi(self) -> None:
        samples = [
            sample("Boyong", -3, 20),
            sample("Boyong", -1, 22),
            sample("Boyong", 1, 25),
        ]
        result = classify(EVENT, samples)
        self.assertEqual(result.hasil_akhir, "Tidak terdeteksi")
        self.assertEqual(result.arah, "Tidak terdeteksi")
        self.assertIsNone(result.winner)

    def test_unmapped_river_keeps_name_and_unknown_direction(self) -> None:
        samples = [
            sample("Gendol", -2, 15),
            sample("Gendol", 1, 21),
            sample("Kuning", -2, 15),
            sample("Kuning", 2, 30),
        ]
        result = classify(EVENT, samples)
        self.assertEqual(result.hasil_akhir, "Kuning")
        self.assertEqual(result.arah, "Tidak terdeteksi")
        self.assertEqual(result.winner, "Kuning")

    def test_spike_time_is_earliest_peak(self) -> None:
        samples = [
            sample("Boyong", -6, 10),
            sample("Boyong", -2, 14),
            sample("Boyong", 1, 16),
            sample("Boyong", 2, 30),
            sample("Boyong", 3, 30),
        ]
        result = classify(EVENT, samples)
        self.assertEqual(result.hasil_akhir, "Boyong")
        self.assertEqual(result.arah, "Selatan")
        self.assertEqual(result.spike_time, EVENT + timedelta(minutes=2))

    def test_note_block_replaces_previous_thermal_direction_block(self) -> None:
        classified_at = datetime(2026, 9, 23, 10, 2, tzinfo=timezone.utc)
        existing = (
            "catatan operator\n\n"
            "[thermal-direction]\n"
            "hasil_akhir: Putih\n"
            "arah: Barat\n"
            "winner: Putih\n"
            "classified_at: 2020-01-01T00:00:00+00:00\n"
            "[/thermal-direction]\n"
        )
        result = classify(
            EVENT,
            [sample("Krasak", -1, 10), sample("Krasak", 1, 20)],
        )
        updated = upsert_thermal_note(existing, result, classified_at)
        self.assertIn("catatan operator", updated)
        self.assertIn("hasil_akhir: Krasak", updated)
        self.assertIn("arah: Selatan", updated)
        self.assertNotIn("Putih", updated)
        self.assertEqual(updated.count("[thermal-direction]"), 1)
        self.assertEqual(updated.count("[/thermal-direction]"), 1)

    def test_is_rf_or_apg_matches_code_or_name_case_insensitively(self) -> None:
        self.assertTrue(is_rf_or_apg("RF", "Rockfall"))
        self.assertTrue(is_rf_or_apg("apg", None))
        self.assertTrue(is_rf_or_apg(None, " APG "))
        self.assertTrue(is_rf_or_apg("ROCKFALL", "Rockfall"))
        self.assertTrue(is_rf_or_apg("AWANPANAS", "Awan Panas"))
        self.assertFalse(is_rf_or_apg("VTA", None))
        self.assertFalse(is_rf_or_apg(None, None))


class ThermalAxisClientTest(unittest.TestCase):
    def test_fetch_sends_wib_window_and_parses_river_areas(self) -> None:
        session = MagicMock()
        response = MagicMock()
        response.ok = True
        response.json.return_value = {
            "fields": [
                {
                    "field_type": "max_temp",
                    "results": [
                        {
                            "area": "Krasak",
                            "data": [{"timestamp": "2026-09-23T16:55:00+07:00", "temp": 21.5}],
                        },
                        {
                            "area": "Sat_2",
                            "data": [{"timestamp": "2026-09-23T17:01:00+07:00", "temp": 30.0}],
                        },
                        {
                            "area": "Putih",
                            "data": [{"timestamp": "2026-09-23T17:01:00+07:00", "temp": 50.0}],
                        },
                        {
                            "area": "Asap",
                            "data": [{"timestamp": "2026-09-23T17:01:00+07:00", "temp": 99.0}],
                        },
                        {"area": "Bebeng", "data": [{"timestamp": "2026-09-23T17:01:00+07:00", "temp": None}]},
                    ],
                }
            ]
        }
        session.get.return_value = response
        client = ThermalAxisClient(
            "https://bma.example/base",
            "test-key",
            session=session,
        )

        samples = client.fetch(EVENT)

        session.get.assert_called_once()
        url = session.get.call_args.args[0]
        kwargs = session.get.call_args.kwargs
        self.assertEqual(
            url, "https://bma.example/base/api/v1/thermal-axis-jrg/"
        )
        self.assertEqual(kwargs["headers"]["Authorization"], "Api-Key test-key")
        self.assertNotIn("test-key", url)
        self.assertEqual(
            kwargs["params"],
            {
                "start": "2026-09-23 16:50:00",
                "end": "2026-09-23 17:02:00",
                "field_types": "max_temp",
            },
        )
        self.assertEqual(
            [(s.river, s.temperature) for s in samples],
            [("Krasak", 21.5), ("Sat_2", 30.0)],
        )
        self.assertEqual(samples[1].time, datetime(2026, 9, 23, 10, 1, tzinfo=timezone.utc))

    def test_http_error_does_not_include_api_key(self) -> None:
        session = MagicMock()
        response = MagicMock()
        response.ok = False
        response.status_code = 403
        response.text = "nope secret-key"
        session.get.return_value = response
        client = ThermalAxisClient("https://bma.example", "secret-key", session=session)
        with self.assertRaises(Exception) as raised:
            client.fetch(EVENT)
        self.assertNotIn("secret-key", str(raised.exception))


class PushArahKubahTermalTest(unittest.TestCase):
    def test_patch_sends_hasil_akhir_not_direction(self) -> None:
        session = MagicMock()
        response = MagicMock()
        response.ok = True
        session.patch.return_value = response
        result = classify(
            EVENT,
            [sample("Krasak", -1, 10), sample("Krasak", 1, 20)],
        )
        self.assertEqual(result.arah, "Selatan")

        push_bulletin_direction(
            base_url="https://bma.example/base/",
            api_key="test-key",
            bulletin_id="evt-1",
            result=result,
            session=session,
        )

        session.get.assert_not_called()
        session.put.assert_not_called()
        session.patch.assert_called_once()
        url = session.patch.call_args.args[0]
        kwargs = session.patch.call_args.kwargs
        self.assertEqual(
            url,
            "https://bma.example/base/api/v1/crud/bulletin/evt-1/arah_kubah_termal/",
        )
        self.assertEqual(kwargs["json"], {"arah_kubah_termal": "Krasak"})
        self.assertEqual(kwargs["headers"]["Authorization"], "Api-Key test-key")
        self.assertNotIn("Selatan", str(kwargs["json"]))

    def test_patch_sends_tidak_terdeteksi_river_name(self) -> None:
        session = MagicMock()
        response = MagicMock()
        response.ok = True
        session.patch.return_value = response
        result = classify(EVENT, [])
        self.assertEqual(result.hasil_akhir, "Tidak terdeteksi")

        push_bulletin_direction(
            base_url="https://bma.example",
            api_key="test-key",
            bulletin_id="evt-2",
            result=result,
            session=session,
        )

        self.assertEqual(
            session.patch.call_args.kwargs["json"],
            {"arah_kubah_termal": "Tidak terdeteksi"},
        )

    def test_patch_failure_raises_without_detail_put(self) -> None:
        session = MagicMock()
        response = MagicMock()
        response.ok = False
        response.status_code = 404
        session.patch.return_value = response
        result = classify(
            EVENT,
            [sample("Boyong", -1, 10), sample("Boyong", 1, 20)],
        )

        with self.assertRaises(ThermalBulletinError):
            push_bulletin_direction(
                base_url="https://bma.example",
                api_key="test-key",
                bulletin_id="evt-3",
                result=result,
                session=session,
            )

        self.assertEqual(
            session.patch.call_args.args[0],
            "https://bma.example/api/v1/crud/bulletin/evt-3/arah_kubah_termal/",
        )
        session.put.assert_not_called()


class ThermalDirectionObserverTest(unittest.TestCase):
    @patch(
        "waveview.contrib.bma.thermal_direction.task.classify_thermal_direction.apply_async"
    )
    def test_create_schedules_task_after_120_seconds(self, apply_async: MagicMock) -> None:
        from waveview.contrib.bma.thermal_direction.observer import (
            ThermalDirectionObserver,
        )

        ThermalDirectionObserver().create("event-1", {})
        apply_async.assert_called_once_with(args=["event-1"], countdown=120)

    @patch(
        "waveview.contrib.bma.thermal_direction.task.classify_thermal_direction.apply_async"
    )
    def test_update_schedules_task(self, apply_async: MagicMock) -> None:
        from waveview.contrib.bma.thermal_direction.observer import (
            ThermalDirectionObserver,
        )

        ThermalDirectionObserver().update("event-1", {"delay": 30})
        apply_async.assert_called_once_with(args=["event-1"], countdown=30)

    @patch(
        "waveview.contrib.bma.thermal_direction.task.classify_thermal_direction.apply_async"
    )
    def test_delete_does_not_schedule(self, apply_async: MagicMock) -> None:
        from waveview.contrib.bma.thermal_direction.observer import (
            ThermalDirectionObserver,
        )

        ThermalDirectionObserver().delete("event-1", {})
        apply_async.assert_not_called()
