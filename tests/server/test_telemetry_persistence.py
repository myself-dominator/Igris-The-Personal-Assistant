"Tests verifying right-panel telemetry, energy, and savings persist across restarts."

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from igris.core.config import load_config
from igris.core.types import TelemetryRecord
from igris.server.app import create_app
from igris.telemetry.store import TelemetryStore


class TestTelemetryPersistenceAcrossRestarts(unittest.TestCase):
    def test_stats_energy_and_savings_persist_after_new_session_start(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            db_path = tmp_dir / "telemetry.db"
            store = TelemetryStore(db_path)
            past_ts = time.time() - 3600.0
            try:
                store.record(
                    TelemetryRecord(
                        timestamp=past_ts,
                        model_id="qwen3.5:9b",
                        engine="ollama",
                        prompt_tokens=800,
                        prompt_tokens_evaluated=800,
                        completion_tokens=200,
                        total_tokens=1000,
                        latency_seconds=10.0,
                        energy_joules=250.0,
                        gpu_energy_joules=250.0,
                        power_watts=25.0,
                        gpu_temperature_c=54.5,
                        token_counting_version=2,
                    )
                )
            finally:
                store.close()

            engine = MagicMock()
            engine.list_models.return_value = ["qwen3.5:9b"]
            with patch.dict("os.environ", {"IGRIS_HOME": str(tmp_dir)}):
                load_config.cache_clear()
                try:
                    app = create_app(engine, "qwen3.5:9b")
                    app.state.session_start = time.time()
                    with TestClient(app) as client:
                        stats_resp = client.get("/v1/telemetry/stats")
                        self.assertEqual(stats_resp.status_code, 200)
                        self.assertEqual(stats_resp.json()["total_tokens"], 1000)

                        energy_resp = client.get("/v1/telemetry/energy")
                        self.assertEqual(energy_resp.status_code, 200)
                        energy_data = energy_resp.json()
                        self.assertAlmostEqual(
                            energy_data["total_energy_j"], 250.0, places=2
                        )
                        self.assertAlmostEqual(
                            energy_data["avg_power_w"], 25.0, places=2
                        )
                        self.assertAlmostEqual(
                            energy_data["gpu_temp_c"], 54.5, places=1
                        )

                        savings_resp = client.get("/v1/savings")
                        self.assertEqual(savings_resp.status_code, 200)
                        self.assertEqual(savings_resp.json()["total_tokens"], 1000)
                finally:
                    load_config.cache_clear()


if __name__ == "__main__":
    unittest.main()
