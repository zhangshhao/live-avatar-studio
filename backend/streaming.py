import asyncio
import io
import logging
import math
import struct
import time
from concurrent.futures import ThreadPoolExecutor

from PIL import Image

from .engine import FrameRejected, LocalEngine
from .schemas import RenderConfig
from .storage import Storage

log = logging.getLogger(__name__)
INPUT_HEADER = struct.Struct("<Id")
OUTPUT_HEADER = struct.Struct("<IdI")
MAX_FRAME_BYTES = 2 * 1024 * 1024


class StudioHub:
    """One publisher, one GPU job, one pending frame. Slow viewers never back up inference."""

    def __init__(self, engine: LocalEngine, storage: Storage, max_seconds: int):
        self.engine, self.storage, self.max_seconds = engine, storage, max_seconds
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="gpu")
        self.task = None
        self.load_task = None
        self.session_id: str | None = None
        self.publisher_connected = False
        self.started_at = 0.0
        self.config = RenderConfig()
        self.epoch = 0
        self.pending = None
        self.event = asyncio.Event()
        self.viewers: set[asyncio.Queue] = set()
        self.last_packet: bytes | None = None
        self.last_output: bytes | None = None
        self.last_input: bytes | None = None
        self.metrics = {
            "frames": 0,
            "attempted": 0,
            "rejected": 0,
            "rejected_streak": 0,
            "dropped": 0,
            "inference_ms": 0.0,
            "fps": 0.0,
            "queue_ms": 0.0,
            "warning": None,
        }
        self.frame_times: list[float] = []
        self.last_error = None
        self.virtual_camera = None

    def status(self) -> dict:
        return {
            "session_id": self.session_id,
            "active": self.session_id is not None,
            "publisher_connected": self.publisher_connected,
            "started_at": self.started_at or None,
            "config": self.config.model_dump(),
            "metrics": self.metrics.copy(),
            "error": self.last_error,
            "engine": self.engine.report(),
            "viewers": len(self.viewers),
        }

    def broadcast(self, item: bytes | dict):
        for queue in tuple(self.viewers):
            while queue.full():
                queue.get_nowait()
            queue.put_nowait(item)

    def subscribe(self) -> asyncio.Queue:
        queue = asyncio.Queue(maxsize=4)
        self.viewers.add(queue)
        queue.put_nowait({"type": "status", "data": self.status()})
        if self.last_packet:
            queue.put_nowait(self.last_packet)
        return queue

    async def load(self, profile: str, pose_control: bool):
        if self.session_id:
            raise ValueError("请先停止当前生成，再切换引擎")
        if self.load_task and not self.load_task.done():
            raise ValueError("模型正在加载，请等待")
        if (
            self.engine.report()["status"] == "ready"
            and self.engine.profile == profile
            and self.engine.pose_control == pose_control
        ):
            return
        self.engine.status = "loading"
        self.engine.stage = "准备加载本地模型"
        loop = asyncio.get_running_loop()

        async def run():
            try:
                await loop.run_in_executor(self.executor, self.engine.load, profile, pose_control)
            except Exception as exc:
                self.engine.status = "error"
                self.engine.error = str(exc)[:800]
                log.error("Engine not available: %s", exc)
            finally:
                self.broadcast({"type": "status", "data": self.status()})

        self.load_task = asyncio.create_task(run())

    def start(self, config: RenderConfig) -> str:
        if self.session_id:
            raise ValueError("已有采集会话正在运行，请先停止")
        if config.profile != "xmax" and (
            self.engine.report()["status"] != "ready"
            or self.engine.profile != config.profile
            or self.engine.pose_control != config.pose_control
        ):
            raise ValueError("请先加载与当前设置一致的本地引擎")
        self.config = config
        self.epoch += 1
        self.started_at = time.time()
        self.session_id = self.storage.begin(config.profile)
        self.publisher_connected = False
        self.last_error = None
        self.pending = None
        self.last_packet = self.last_output = self.last_input = None
        self.metrics = {
            "frames": 0,
            "attempted": 0,
            "rejected": 0,
            "rejected_streak": 0,
            "dropped": 0,
            "inference_ms": 0.0,
            "fps": 0.0,
            "queue_ms": 0.0,
            "warning": None,
        }
        self.frame_times.clear()
        self.broadcast({"type": "clear"})
        self.broadcast({"type": "status", "data": self.status()})
        return self.session_id

    def update(self, config: RenderConfig):
        if not self.session_id:
            raise ValueError("当前没有生成会话")
        if config.profile != self.config.profile or config.pose_control != self.config.pose_control:
            raise ValueError("切换引擎或姿态模型需要先停止并重新加载")
        self.config = config
        self.epoch += 1
        self.pending = None
        self.last_packet = self.last_output = self.last_input = None
        if self.virtual_camera:
            self.virtual_camera.clear()
        self.broadcast({"type": "clear"})

    def submit(self, session_id: str, packet: bytes):
        if self.config.profile == "xmax":
            raise ValueError("云会话不能提交本地推理任务")
        if session_id != self.session_id:
            raise ValueError("会话已结束")
        if len(packet) <= INPUT_HEADER.size or len(packet) > MAX_FRAME_BYTES:
            raise ValueError("无效帧或帧数据超过 2MB")
        sequence, captured_ms = INPUT_HEADER.unpack_from(packet)
        if not (0 < captured_ms < 1e15):
            raise ValueError("无效采集时间")
        jpeg = packet[INPUT_HEADER.size :]
        if not jpeg.startswith(b"\xff\xd8"):
            raise ValueError("输入必须是 JPEG 帧")
        if self.pending is not None:
            self.metrics["dropped"] += 1
        self.pending = (session_id, self.epoch, sequence, captured_ms, jpeg, time.perf_counter())
        self.event.set()

    def submit_cloud(self, session_id: str, packet: bytes):
        if session_id != self.session_id or self.config.profile != "xmax":
            raise ValueError("云会话不存在")
        if not OUTPUT_HEADER.size < len(packet) <= MAX_FRAME_BYTES:
            raise ValueError("云画面大小无效")
        sequence, captured, size = OUTPUT_HEADER.unpack_from(packet)
        if not math.isfinite(captured) or not 0 < size < len(packet) - OUTPUT_HEADER.size:
            raise ValueError("云画面数据无效")
        output = packet[OUTPUT_HEADER.size:OUTPUT_HEADER.size + size]
        original = packet[OUTPUT_HEADER.size + size:]
        for jpeg in (output, original):
            try:
                with Image.open(io.BytesIO(jpeg)) as image:
                    if image.format != "JPEG" or image.size != (self.config.width, self.config.height):
                        raise ValueError("云画面尺寸无效")
                    image.verify()
            except (OSError, SyntaxError) as exc:
                raise ValueError("云画面无效") from exc
        self.last_output, self.last_input, self.last_packet = output, original, packet
        now = time.perf_counter()
        self.frame_times.append(now)
        self.frame_times = [t for t in self.frame_times[-90:] if now - t <= 3]
        self.metrics.update(frames=self.metrics["frames"] + 1,
                            attempted=self.metrics["attempted"] + 1,
                            fps=self.effective_fps(now), inference_ms=0.0,
                            warning=None, metric_source="cloud_output_bridge")
        if self.virtual_camera:
            self.virtual_camera.submit(output)
        self.broadcast(self.last_packet)
        if sequence % 8 == 0:
            self.broadcast({"type": "metrics", "data": self.metrics.copy()})

    async def run(self):
        current_epoch = -1
        loop = asyncio.get_running_loop()
        while True:
            try:
                await asyncio.wait_for(self.event.wait(), timeout=5)
            except TimeoutError:
                if self.session_id and time.time() - self.started_at >= self.max_seconds:
                    self.stop("已达到会话最长运行时间")
                elif (
                    self.session_id
                    and not self.publisher_connected
                    and time.time() - self.started_at > 30
                ):
                    self.stop("采集端未连接，已释放会话")
                continue
            self.event.clear()
            frame, self.pending = self.pending, None
            if not frame:
                continue
            session, epoch, sequence, captured, jpeg, queued_at = frame
            if session != self.session_id or epoch != self.epoch:
                continue
            if time.time() - self.started_at >= self.max_seconds:
                self.stop("已达到会话最长运行时间")
                continue
            config = self.config.model_copy(deep=True)
            queue_ms = (time.perf_counter() - queued_at) * 1000
            try:
                if current_epoch != epoch:
                    await loop.run_in_executor(self.executor, self.engine.reset_history)
                    current_epoch = epoch
                output, original, stats = await loop.run_in_executor(
                    self.executor, self.engine.render, jpeg, config
                )
                if session != self.session_id or epoch != self.epoch:
                    continue
                self.last_output, self.last_input = output, original
                self.last_packet = (
                    OUTPUT_HEADER.pack(sequence, captured, len(output)) + output + original
                )
                now = time.perf_counter()
                self.frame_times.append(now)
                self.frame_times = [t for t in self.frame_times[-90:] if now - t <= 3]
                fps = self.effective_fps(now)
                self.metrics.update(
                    stats,
                    frames=self.metrics["frames"] + 1,
                    attempted=self.metrics["attempted"] + 1,
                    rejected_streak=0,
                    queue_ms=round(queue_ms, 1),
                    fps=round(fps, 2),
                    warning=None,
                )
                if self.virtual_camera:
                    self.virtual_camera.submit(output)
                self.broadcast({"type": "metrics", "data": self.metrics.copy()})
                self.broadcast(self.last_packet)
            except FrameRejected as exc:
                if session != self.session_id or epoch != self.epoch:
                    continue
                self.metrics["attempted"] += 1
                self.metrics["rejected"] += 1
                self.metrics["rejected_streak"] += 1
                self.metrics["fps"] = self.effective_fps(time.perf_counter())
                self.metrics["warning"] = str(exc)
                self.broadcast({"type": "metrics", "data": self.metrics.copy()})
                self.broadcast({"type": "warning", "message": str(exc)})
                if self.metrics["rejected_streak"] >= 30:
                    self.stop(
                        "连续 30 帧无法生成有效画面，已停止。请调整参考图、人物描述或让身体完整进入画面。"
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.exception("Frame inference failed")
                if session == self.session_id and epoch == self.epoch:
                    self.stop(str(exc)[:500])

    def effective_fps(self, now: float) -> float:
        times = [t for t in self.frame_times if now - t <= 3]
        return round((len(times) - 1) / (now - times[0]), 2) if len(times) > 1 else 0.0

    def stop(self, error: str | None = None):
        if self.session_id:
            self.storage.end(
                self.session_id, self.metrics["frames"], self.metrics["dropped"], error
            )
        self.session_id = None
        self.publisher_connected = False
        self.started_at = 0
        self.epoch += 1
        self.pending = None
        self.last_packet = self.last_output = self.last_input = None
        self.last_error = error
        if self.virtual_camera:
            self.virtual_camera.clear()
        self.broadcast({"type": "clear"})
        self.broadcast({"type": "status", "data": self.status()})

    async def close(self):
        self.stop()
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        if self.load_task:
            await self.load_task
        await asyncio.get_running_loop().run_in_executor(self.executor, self.engine.unload)
        self.executor.shutdown(wait=True, cancel_futures=True)
