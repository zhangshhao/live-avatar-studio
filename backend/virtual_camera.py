import io
import threading

import numpy as np
from PIL import Image


class VirtualCamera:
    def __init__(self):
        self.lock = threading.Lock()
        self.frame = None
        self.thread = None
        self.stop_event = threading.Event()
        self.status = "stopped"
        self.error = None

    def report(self):
        return {"status": self.status, "error": self.error}

    def submit(self, jpeg: bytes):
        # Decoding lives in the camera thread, not the asyncio event loop.
        with self.lock:
            self.frame = jpeg

    def clear(self):
        with self.lock:
            self.frame = None

    def start(self, width: int, height: int):
        if self.thread and self.thread.is_alive():
            raise ValueError("虚拟摄像头已经运行")
        self.stop_event.clear()
        self.status, self.error = "starting", None

        def run():
            try:
                import pyvirtualcam

                with pyvirtualcam.Camera(
                    width=width,
                    height=height,
                    fps=30,
                    fmt=pyvirtualcam.PixelFormat.RGB,
                    backend="obs",
                ) as camera:
                    self.status = "running"
                    black = np.zeros((height, width, 3), dtype=np.uint8)
                    previous = None
                    decoded = black
                    while not self.stop_event.is_set():
                        with self.lock:
                            jpeg = self.frame
                        if jpeg is None:
                            decoded, previous = black, None
                        elif jpeg is not previous:
                            with Image.open(io.BytesIO(jpeg)) as image:
                                decoded = np.asarray(image.convert("RGB").resize((width, height)))
                            previous = jpeg
                        camera.send(decoded)
                        camera.sleep_until_next_frame()
            except Exception as exc:
                self.status = "error"
                self.error = (
                    "OBS 虚拟摄像头不可用。请先安装 OBS Studio，关闭占用虚拟摄像头的程序。详情："
                    + str(exc)[:250]
                )
            finally:
                if self.status != "error":
                    self.status = "stopped"

        self.thread = threading.Thread(target=run, name="virtual-camera", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=3)
        self.clear()
