"""Real local inference. No passthrough or simulated output is used as an AI result."""

import gc
import io
import json
import logging
import threading
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from .config import ROOT, Settings
from .schemas import RenderConfig

log = logging.getLogger(__name__)
MODEL_LOCK = json.loads((ROOT / "models.lock.json").read_text(encoding="utf-8"))


def revision(repo: str) -> str:
    return MODEL_LOCK[repo]["revision"]


def model_source(repo: str, settings: Settings) -> str:
    local = settings.model_cache / "pinned" / repo.replace("/", "--")
    stamp = local / ".studio-revision"
    if stamp.is_file() and stamp.read_text().strip() == revision(repo):
        return str(local)
    return repo


class FrameRejected(Exception):
    """A recoverable input problem: keep output held/black, never expose raw input."""


def decode_frame(data: bytes, size: tuple[int, int]) -> Image.Image:
    with Image.open(io.BytesIO(data)) as image:
        if image.width * image.height > 2_100_000:
            raise FrameRejected("输入画面过大，请将采集分辨率降到 1080p 以下")
        image.load()
        return ImageOps.fit(image.convert("RGB"), size, method=Image.Resampling.LANCZOS)


class PoseGuide:
    # OpenPose COCO-18 mapping from MediaPipe's 33 landmarks.
    MAPPING = [0, None, 12, 14, 16, 11, 13, 15, 24, 26, 28, 23, 25, 27, 5, 2, 8, 7]
    LIMBS = [
        (1, 2),
        (1, 5),
        (2, 3),
        (3, 4),
        (5, 6),
        (6, 7),
        (1, 8),
        (8, 9),
        (9, 10),
        (1, 11),
        (11, 12),
        (12, 13),
        (1, 0),
        (0, 14),
        (14, 16),
        (0, 15),
        (15, 17),
    ]
    COLORS = [
        (255, 0, 0),
        (255, 85, 0),
        (255, 170, 0),
        (255, 255, 0),
        (170, 255, 0),
        (85, 255, 0),
        (0, 255, 0),
        (0, 255, 85),
        (0, 255, 170),
        (0, 255, 255),
        (0, 170, 255),
        (0, 85, 255),
        (0, 0, 255),
        (85, 0, 255),
        (170, 0, 255),
        (255, 0, 255),
        (255, 0, 170),
        (255, 0, 85),
    ]

    def __init__(self):
        import mediapipe as mp

        self.pose = mp.solutions.pose.Pose(
            static_image_mode=False,
            model_complexity=1,
            enable_segmentation=True,
            min_detection_confidence=0.5,
            min_tracking_confidence=0.5,
        )

    def process(self, rgb: np.ndarray) -> tuple[Image.Image | None, np.ndarray | None]:
        import cv2

        result = self.pose.process(rgb)
        if not result.pose_landmarks:
            return None, None
        landmarks = result.pose_landmarks.landmark
        h, w = rgb.shape[:2]
        points = []
        for index in self.MAPPING:
            if index is None:
                a, b = landmarks[11], landmarks[12]
                points.append(
                    ((a.x + b.x) * w / 2, (a.y + b.y) * h / 2, min(a.visibility, b.visibility))
                )
            else:
                p = landmarks[index]
                points.append((p.x * w, p.y * h, p.visibility))
        canvas = np.zeros_like(rgb)
        for i, (a, b) in enumerate(self.LIMBS):
            if points[a][2] > 0.45 and points[b][2] > 0.45:
                cv2.line(
                    canvas,
                    tuple(map(int, points[a][:2])),
                    tuple(map(int, points[b][:2])),
                    self.COLORS[i],
                    4,
                    cv2.LINE_AA,
                )
        for i, p in enumerate(points):
            if p[2] > 0.45:
                cv2.circle(canvas, (int(p[0]), int(p[1])), 4, self.COLORS[i], -1, cv2.LINE_AA)
        mask = result.segmentation_mask
        if mask is not None:
            mask = cv2.GaussianBlur(mask, (15, 15), 0)
            mask = np.clip((mask - 0.15) / 0.7, 0, 1)[..., None]
        return Image.fromarray(canvas), mask

    def close(self):
        self.pose.close()


class LocalEngine:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.lock = threading.RLock()
        self.pipe = None
        self.profile: str | None = None
        self.pose_control = False
        self.status = "unloaded"
        self.stage = "选择引擎后加载本地模型"
        self.error: str | None = None
        self.pose: PoseGuide | None = None
        self.reference_key = None
        self.reference_embeds = None
        self.previous_input = None
        self.previous_output = None
        self.device_info: dict = {}
        self.prompt_key = None
        self.prompt_embeds = None
        self.attention_bank = None

    def report(self) -> dict:
        with self.lock:
            return {
                "status": self.status,
                "stage": self.stage,
                "error": self.error,
                "profile": self.profile,
                "pose_control": self.pose_control,
                **self.device_info,
            }

    def _stage(self, message: str):
        with self.lock:
            self.stage = message
        log.info(message)

    def load(self, profile: str, pose_control: bool = False):
        import torch

        if not torch.cuda.is_available():
            raise RuntimeError(
                "未检测到可用 CUDA；需要 NVIDIA 显卡与兼容驱动。本应用不会退回假生成模式。"
            )
        if self.pipe is not None and self.profile == profile and self.pose_control == pose_control:
            return
        self.unload()
        with self.lock:
            self.status = "loading"
            self.error = None
            props = torch.cuda.get_device_properties(0)
            self.device_info = {
                "gpu": props.name,
                "vram_total_mb": round(props.total_memory / 1024**2),
                "torch_version": torch.__version__,
                "cuda_version": torch.version.cuda,
            }
        torch.set_grad_enabled(False)
        torch.backends.cuda.matmul.allow_tf32 = True
        torch.backends.cudnn.allow_tf32 = True
        torch.backends.cudnn.benchmark = True
        torch.set_num_threads(4)
        common = {
            "torch_dtype": torch.float16,
            "cache_dir": str(self.settings.model_cache / "huggingface" / "hub"),
            "local_files_only": self.settings.local_files_only,
            "use_safetensors": True,
        }
        try:
            if profile == "motion":
                from .motion import BodyMotionEngine

                self._stage("加载本地人物动作模型并校验权重")
                self.pipe = BodyMotionEngine(self.settings)
                self.profile = profile
                self.pose_control = False
                with self.lock:
                    self.status = "ready"
                    self.stage = "动作引擎已就绪 · 需要参考人物图"
                    self.device_info["vram_allocated_mb"] = round(
                        torch.cuda.memory_allocated() / 1024**2
                    )
                return
            if profile == "turbo":
                from diffusers import AutoPipelineForImage2Image

                self._stage("下载 / 加载 SD-Turbo（首次需要下载模型）")
                self.pipe = AutoPipelineForImage2Image.from_pretrained(
                    model_source("stabilityai/sd-turbo", self.settings),
                    revision=revision("stabilityai/sd-turbo"),
                    variant="fp16",
                    **common,
                )
            else:
                from diffusers import (
                    LCMScheduler,
                    StableDiffusionControlNetPipeline,
                    StableDiffusionImg2ImgPipeline,
                )

                if pose_control:
                    from diffusers import ControlNetModel

                    self._stage("下载 / 加载 OpenPose ControlNet")
                    control = ControlNetModel.from_pretrained(
                        model_source("lllyasviel/control_v11p_sd15_openpose", self.settings),
                        revision=revision("lllyasviel/control_v11p_sd15_openpose"),
                        **common,
                    )
                    self._stage("下载 / 加载 DreamShaper 人物生成模型")
                    self.pipe = StableDiffusionControlNetPipeline.from_pretrained(
                        model_source("Lykon/dreamshaper-8", self.settings),
                        revision=revision("Lykon/dreamshaper-8"),
                        controlnet=control,
                        variant="fp16",
                        **common,
                    )
                else:
                    self._stage("下载 / 加载 DreamShaper 人物生成模型")
                    self.pipe = StableDiffusionImg2ImgPipeline.from_pretrained(
                        model_source("Lykon/dreamshaper-8", self.settings),
                        revision=revision("Lykon/dreamshaper-8"),
                        variant="fp16",
                        **common,
                    )
                self._stage("加载 LCM 少步加速适配器")
                self.pipe.scheduler = LCMScheduler.from_config(self.pipe.scheduler.config)
                self.pipe.load_lora_weights(
                    model_source("latent-consistency/lcm-lora-sdv1-5", self.settings),
                    weight_name="pytorch_lora_weights.safetensors",
                    revision=revision("latent-consistency/lcm-lora-sdv1-5"),
                    cache_dir=common["cache_dir"],
                    local_files_only=self.settings.local_files_only,
                )
                self.pipe.fuse_lora()
                self.pipe.unload_lora_weights()
                self._stage("加载 IP-Adapter 参考人物适配器")
                self.pipe.load_ip_adapter(
                    model_source("h94/IP-Adapter", self.settings),
                    revision=revision("h94/IP-Adapter"),
                    subfolder="models",
                    weight_name="ip-adapter_sd15.bin",
                    cache_dir=common["cache_dir"],
                    local_files_only=self.settings.local_files_only,
                )
            self._stage("加载轻量 VAE，准备连续推理")
            from diffusers import AutoencoderTiny

            self.pipe.vae = AutoencoderTiny.from_pretrained(
                model_source("madebyollin/taesd", self.settings),
                revision=revision("madebyollin/taesd"),
                **common,
            )
            self.pipe.to("cuda")
            self.pipe.unet.to(memory_format=torch.channels_last)
            self.pipe.enable_vae_slicing()
            self.pipe.set_progress_bar_config(disable=True)
            from .temporal import TemporalAttentionBank

            self.attention_bank = TemporalAttentionBank()
            self.attention_bank.install(self.pipe.unet)
            if profile == "character":
                # Adapter always expects image embeddings, including prompt-only mode.
                self.reference_key = None
                self.reference_embeds = None
            self.profile = profile
            self.pose_control = pose_control
            self.reset_history()
            with self.lock:
                self.status = "ready"
                self.stage = "模型已就绪 · 全部在本地运行"
                self.device_info["vram_allocated_mb"] = round(
                    torch.cuda.memory_allocated() / 1024**2
                )
        except Exception as exc:
            log.exception("Model loading failed")
            self.unload()
            with self.lock:
                self.status = "error"
                self.error = str(exc)[:800]
                self.stage = "加载失败，可修复网络或显存问题后重试"
            raise

    def reset_history(self):
        if self.profile == "motion" and self.pipe is not None:
            self.pipe.reset()
        self.previous_input = self.previous_output = None
        self.prompt_key = self.prompt_embeds = None
        if self.attention_bank is not None:
            self.attention_bank.reset()
        if self.pose is not None:
            self.pose.close()
            self.pose = None

    def unload(self):
        self.reset_history()
        if self.profile == "motion" and self.pipe is not None:
            self.pipe.close()
        self.pipe = None
        self.attention_bank = None
        self.reference_embeds = None
        self.reference_key = None
        self.profile = None
        gc.collect()
        try:
            import torch

            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except ImportError:
            pass
        with self.lock:
            self.status = "unloaded"
            self.device_info["vram_allocated_mb"] = 0

    def render(self, jpeg: bytes, config: RenderConfig) -> tuple[bytes, bytes, dict]:
        import cv2
        import torch

        if (
            self.pipe is None
            or self.profile != config.profile
            or self.pose_control != config.pose_control
        ):
            raise RuntimeError("模型配置发生变化，请停止生成并重新加载引擎")
        if config.profile == "motion":
            try:
                return self.pipe.render(jpeg, config)
            except torch.OutOfMemoryError as exc:
                torch.cuda.empty_cache()
                raise RuntimeError("动作模型显存不足，请关闭其他占用显卡的程序后重试") from exc
        started = time.perf_counter()
        image = decode_frame(jpeg, (config.width, config.height))
        source = np.asarray(image)
        pose_image = mask = None
        if config.pose_control or config.preserve_background:
            if self.pose is None:
                self.pose = PoseGuide()
            pose_image, mask = self.pose.process(source)
            if pose_image is None:
                raise FrameRejected("未检测到人体，请让肩部和身体进入画面")
        if self.prompt_key != (config.profile, config.prompt):
            with torch.inference_mode():
                self.prompt_embeds = self.pipe.encode_prompt(
                    config.prompt,
                    "cuda",
                    1,
                    False,
                )[0]
            self.prompt_key = (config.profile, config.prompt)
        self.attention_bank.begin(config.temporal_attention)
        kwargs = dict(
            prompt_embeds=self.prompt_embeds,
            generator=torch.Generator(device="cuda").manual_seed(config.seed),
            guidance_scale=0.0 if config.profile == "turbo" else 1.0,
            num_inference_steps=config.steps,
            output_type="pil",
        )
        if config.profile == "character":
            key = config.reference_id or "__neutral__"
            if key != self.reference_key:
                if config.reference_id:
                    path = self.settings.data_dir / "references" / f"{config.reference_id}.jpg"
                    if not path.is_file():
                        raise FrameRejected("参考图片不存在，请重新上传")
                    with Image.open(path) as ref:
                        ref = ref.convert("RGB")
                        embeds = self.pipe.prepare_ip_adapter_image_embeds(
                            ref, None, "cuda", 1, False
                        )
                else:
                    embeds = self.pipe.prepare_ip_adapter_image_embeds(
                        Image.new("RGB", (224, 224), "gray"), None, "cuda", 1, False
                    )
                self.reference_embeds, self.reference_key = embeds, key
            self.pipe.set_ip_adapter_scale(config.reference_scale if config.reference_id else 0.0)
            kwargs["ip_adapter_image_embeds"] = self.reference_embeds
        if config.pose_control:
            kwargs.update(
                image=pose_image,
                width=config.width,
                height=config.height,
                controlnet_conditioning_scale=0.85,
            )
        else:
            kwargs.update(image=image, strength=config.strength)
            # LCM img2img needs at least one effective timestep as well.
            kwargs["num_inference_steps"] = max(config.steps, int(np.ceil(1 / config.strength)))
        try:
            with torch.inference_mode():
                result = self.pipe(**kwargs)
            if getattr(result, "nsfw_content_detected", None) and any(result.nsfw_content_detected):
                raise FrameRejected("当前生成帧被模型过滤，请调整人物描述")
            output = np.asarray(result.images[0].convert("RGB")).copy()
            if config.preserve_background and mask is not None:
                output = (output * mask + source * (1 - mask)).astype(np.uint8)
            if (
                self.previous_input is not None
                and self.previous_output is not None
                and self.previous_output.shape == output.shape
                and config.temporal_blend
            ):
                gray = cv2.cvtColor(source, cv2.COLOR_RGB2GRAY)
                prev_gray = cv2.cvtColor(self.previous_input, cv2.COLOR_RGB2GRAY)
                flow = cv2.calcOpticalFlowFarneback(gray, prev_gray, None, 0.5, 3, 15, 2, 5, 1.2, 0)
                grid = np.stack(
                    np.meshgrid(np.arange(config.width), np.arange(config.height)), axis=-1
                ).astype(np.float32)
                warped = cv2.remap(
                    self.previous_output,
                    grid + flow,
                    None,
                    cv2.INTER_LINEAR,
                    borderMode=cv2.BORDER_REPLICATE,
                )
                output = cv2.addWeighted(
                    output, 1 - config.temporal_blend, warped, config.temporal_blend, 0
                )
            self.attention_bank.commit()
            self.previous_input, self.previous_output = source, output
            buffer = io.BytesIO()
            Image.fromarray(output).save(buffer, format="JPEG", quality=88)
            input_buffer = io.BytesIO()
            image.save(input_buffer, format="JPEG", quality=85)
            elapsed = (time.perf_counter() - started) * 1000
            return (
                buffer.getvalue(),
                input_buffer.getvalue(),
                {
                    "inference_ms": round(elapsed, 1),
                    "vram_allocated_mb": round(torch.cuda.memory_allocated() / 1024**2),
                    "vram_reserved_mb": round(torch.cuda.memory_reserved() / 1024**2),
                    "width": config.width,
                    "height": config.height,
                },
            )
        except torch.OutOfMemoryError as exc:
            torch.cuda.empty_cache()
            raise RuntimeError(
                "显存不足。请停止生成，关闭占用显卡的应用，降低分辨率后重试。"
            ) from exc


def reference_path(data_dir: Path, reference_id: str) -> Path:
    # IDs are also validated by Pydantic; retain containment at the filesystem boundary.
    path = (data_dir / "references" / f"{reference_id}.jpg").resolve()
    if path.parent != (data_dir / "references").resolve():
        raise ValueError("无效图片 ID")
    return path
