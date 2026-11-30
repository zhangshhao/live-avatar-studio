import asyncio
import struct
import threading
import time

import pytest

from backend.engine import FrameRejected
from backend.schemas import RenderConfig
from backend.storage import Storage
from backend.streaming import StudioHub
from tests.test_api import TestEngine, jpeg


async def test_slow_inference_keeps_only_latest_pending_frame(tmp_path):
    class SlowEngine(TestEngine):
        def __init__(self):
            super().__init__()
            self.started = threading.Event()
            self.release = threading.Event()

        def render(self, data, config):
            self.started.set()
            self.release.wait(3)
            return super().render(data, config)

    engine = SlowEngine()
    storage = Storage(tmp_path / "test.sqlite3")
    hub = StudioHub(engine, storage, 60)
    hub.task = asyncio.create_task(hub.run())
    session = hub.start(RenderConfig())
    hub.publisher_connected = True
    queue = hub.subscribe()
    queue.get_nowait()
    frame = jpeg()
    hub.submit(session, struct.pack("<Id", 1, time.time() * 1000) + frame)
    assert await asyncio.to_thread(engine.started.wait, 2)
    for sequence in range(2, 31):
        hub.submit(session, struct.pack("<Id", sequence, time.time() * 1000) + frame)
    engine.release.set()
    packets = []
    while len(packets) < 2:
        message = await asyncio.wait_for(queue.get(), 3)
        if isinstance(message, bytes):
            packets.append(struct.unpack_from("<I", message)[0])
    assert packets == [1, 30]
    assert hub.metrics["dropped"] == 28
    await hub.close()
    storage.close()


async def test_switching_character_discards_in_flight_old_character(tmp_path):
    class SlowEngine(TestEngine):
        def __init__(self):
            super().__init__()
            self.started = threading.Event()
            self.release = threading.Event()

        def render(self, data, config):
            self.started.set()
            self.release.wait(3)
            return super().render(data, config)

    engine = SlowEngine()
    storage = Storage(tmp_path / "test.sqlite3")
    hub = StudioHub(engine, storage, 60)
    hub.task = asyncio.create_task(hub.run())
    session = hub.start(RenderConfig())
    hub.publisher_connected = True
    hub.submit(session, struct.pack("<Id", 1, time.time() * 1000) + jpeg())
    assert await asyncio.to_thread(engine.started.wait, 2)
    hub.update(RenderConfig(prompt="a completely different character"))
    engine.release.set()
    await asyncio.sleep(0.1)
    assert hub.last_output is None
    assert hub.metrics["frames"] == 0
    await hub.close()
    storage.close()


@pytest.mark.parametrize("error", [FrameRejected("stale rejection"), RuntimeError("stale failure")])
async def test_old_config_failure_does_not_pollute_current_character(tmp_path, error):
    class RejectingEngine(TestEngine):
        def __init__(self):
            super().__init__()
            self.started = threading.Event()
            self.release = threading.Event()

        def render(self, data, config):
            self.started.set()
            self.release.wait(3)
            raise error

    engine = RejectingEngine()
    storage = Storage(tmp_path / "test.sqlite3")
    hub = StudioHub(engine, storage, 60)
    hub.task = asyncio.create_task(hub.run())
    session = hub.start(RenderConfig())
    hub.publisher_connected = True
    hub.submit(session, struct.pack("<Id", 1, time.time() * 1000) + jpeg())
    assert await asyncio.to_thread(engine.started.wait, 2)
    hub.update(RenderConfig(prompt="new character"))
    engine.release.set()
    await asyncio.sleep(0.1)
    assert hub.session_id == session
    assert hub.last_error is None
    assert hub.metrics["rejected"] == 0
    assert hub.metrics["warning"] is None
    await hub.close()
    storage.close()


async def test_fps_decays_when_generated_output_stalls(tmp_path):
    storage = Storage(tmp_path / "test.sqlite3")
    hub = StudioHub(TestEngine(), storage, 60)
    hub.frame_times = [10, 10.05, 10.1]
    assert hub.effective_fps(10.1) == 20
    assert hub.effective_fps(15) == 0
    await hub.close()
    storage.close()
