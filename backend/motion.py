"""Single-reference body motion synthesis on the local GPU.

TED TPS model; inference caches immutable reference features and omits training
outputs. It cannot invent unseen body views reliably. All output frames run the
motion network and the image synthesis network; no frame interpolation.
"""

import hashlib
import io
import time

import numpy as np
import torch
from PIL import Image, ImageOps

from .config import Settings
from .engine import FrameRejected, decode_frame, reference_path
from .schemas import RenderConfig
from .vendor.tps.avd_network import AVDNetwork
from .vendor.tps.dense_motion import DenseMotionNetwork
from .vendor.tps.inpainting_network import InpaintingNetwork
from .vendor.tps.keypoint_detector import KPDetector

CHECKPOINT_SHA256 = "b067b374bf9bd11dcc1a00261c323264ccefaded449690aa4c3f6f16ac0ea0ed"


class BodyMotionEngine:
    inference_size = 384

    def __init__(self, settings: Settings):
        self.settings = settings
        path = settings.model_cache / "motion" / "ted.pth.tar"
        if not path.is_file():
            raise RuntimeError("动作模型未安装，请运行 setup-motion.cmd 下载并校验模型")
        with path.open("rb") as checkpoint:
            digest = hashlib.file_digest(checkpoint, "sha256").hexdigest()
        if digest != CHECKPOINT_SHA256:
            raise RuntimeError("动作模型校验失败，请重新运行 setup-motion.cmd")
        common = dict(num_tps=10, num_channels=3, bg=True, multi_mask=True)
        self.net = (
            InpaintingNetwork(block_expansion=64, max_features=512, num_down_blocks=3, **common)
            .cuda()
            .eval()
        )
        self.kp = KPDetector(**common).cuda().eval()
        self.dense = (
            DenseMotionNetwork(
                block_expansion=64, max_features=1024, num_blocks=5, scale_factor=0.25, **common
            )
            .cuda()
            .eval()
        )
        self.avd = AVDNetwork(num_tps=10, id_bottle_size=128, pose_bottle_size=128).cuda().eval()
        state = torch.load(path, map_location="cpu", weights_only=True)
        for model, key in [
            (self.net, "inpainting_network"),
            (self.kp, "kp_detector"),
            (self.dense, "dense_motion_network"),
            (self.avd, "avd_network"),
        ]:
            model.load_state_dict(state[key])
            model.to(dtype=torch.float16, memory_format=torch.channels_last)
            for layer in model.modules():
                if isinstance(
                    layer, (torch.nn.InstanceNorm2d, torch.nn.BatchNorm2d, torch.nn.BatchNorm1d)
                ):
                    layer.float()
        self.detector = None
        self.last_person_check = 0.0
        self.person_present = False
        self.missing_checks = 0
        self.reference_key = None
        self.source = self.keypoints = self.encoded = None
        self.reset()
        # Warm supported fixed shapes before accepting a live session; outputs are discarded.
        with torch.inference_mode(), torch.autocast("cuda", dtype=torch.float16):
            for size in (256, 384):
                self.inference_size = size
                self.source = torch.zeros(
                    (1, 3, size, size), device="cuda", dtype=torch.float16
                ).contiguous(memory_format=torch.channels_last)
                keypoints = self.kp(self.source)
                self.encoded = [self.net.first(self.source)]
                for down in self.net.down_blocks:
                    self.encoded.append(down(self.encoded[-1]))
                for _ in range(2):
                    motion = self.dense(
                        source_image=self.source,
                        kp_driving=keypoints,
                        kp_source=keypoints,
                        bg_param=None,
                        dropout_flag=False,
                    )
                    self.synthesize(motion)
            torch.cuda.synchronize()
        self.inference_size = 384
        self.source = self.keypoints = self.encoded = None

    def reset(self):
        self.last_person_check = 0.0
        self.person_present = False
        self.missing_checks = 0
        self.initial = None
        self.smoothed = None
        self.movement_scale = 1.0

    def close(self):
        if self.detector is not None:
            self.detector.close()
            self.detector = None

    def check_person(self, image):
        now = time.monotonic()
        if now - self.last_person_check >= 0.25:
            import mediapipe as mp

            if self.detector is None:
                self.detector = mp.solutions.pose.Pose(
                    static_image_mode=False,
                    model_complexity=1,
                    enable_segmentation=False,
                    min_detection_confidence=0.6,
                    min_tracking_confidence=0.6,
                )
            result = self.detector.process(np.asarray(image))
            points = result.pose_landmarks.landmark if result.pose_landmarks else None
            present = points is not None and min(points[11].visibility, points[12].visibility) > 0.5
            self.missing_checks = 0 if present else self.missing_checks + 1
            self.person_present = present or (self.person_present and self.missing_checks < 2)
            self.last_person_check = now
        if not self.person_present:
            raise FrameRejected("未检测到清晰人体，请恢复真人画面；当前保持上一张有效生成画面")

    def tensor(self, image):
        array = np.asarray(
            image.resize((self.inference_size, self.inference_size), Image.Resampling.LANCZOS)
        ).copy()
        return (
            torch.from_numpy(array)
            .to("cuda", torch.float16)
            .permute(2, 0, 1)
            .unsqueeze(0)
            .contiguous(memory_format=torch.channels_last)
            / 255.0
        )

    def prepare_reference(self, config):
        key = (config.reference_id, config.width, config.height)
        if key == self.reference_key:
            return
        if not config.reference_id:
            raise FrameRejected("请先上传参考人物图，建议人物正面、手臂自然放下、无遮挡")
        path = reference_path(self.settings.data_dir, config.reference_id)
        if not path.is_file():
            raise FrameRejected("参考图片不存在，请重新上传")
        with Image.open(path) as image:
            reference = ImageOps.fit(
                image.convert("RGB"), (config.width, config.height), method=Image.Resampling.LANCZOS
            )
        self.source = self.tensor(reference)
        self.keypoints = self.kp(self.source)
        self.encoded = [self.net.first(self.source)]
        for down in self.net.down_blocks:
            self.encoded.append(down(self.encoded[-1]))
        self.reference_key = key
        self.reset()

    def synthesize(self, motion):
        masks = motion["occlusion_map"]
        deformation = motion["deformation"]
        out = self.net.occlude_input(self.net.deform_input(self.encoded[-1], deformation), masks[0])
        for i in range(self.net.num_down_blocks):
            out = self.net.resblock[2 * i](out)
            out = self.net.resblock[2 * i + 1](out)
            out = self.net.up_blocks[i](out)
            index = i + 1 if self.net.multi_mask else 0
            skip = self.net.occlude_input(
                self.net.deform_input(self.encoded[-(i + 2)], deformation), masks[index]
            )
            if i == self.net.num_down_blocks - 1:
                break
            out = torch.cat([out, skip], 1)
        deformed = self.net.deform_input(self.source, deformation)
        mask = masks[-1]
        out = out * (1 - mask) + skip
        out = torch.sigmoid(self.net.final(out))
        return out * (1 - mask) + deformed * mask

    def render(self, jpeg: bytes, config: RenderConfig):
        start = time.perf_counter()
        self.inference_size = 256 if config.width == 256 else 384
        original = decode_frame(jpeg, (config.width, config.height))
        self.check_person(original)
        with torch.inference_mode(), torch.autocast("cuda", dtype=torch.float16):
            self.prepare_reference(config)
            driving = self.tensor(original)
            keypoints = self.kp(driving)
            if self.initial is None:
                self.initial = keypoints["fg_kp"].clone()
                if config.motion_mode == "relative":
                    from scipy.spatial import ConvexHull

                    try:
                        source_area = ConvexHull(
                            self.keypoints["fg_kp"][0].float().cpu().numpy()
                        ).volume
                        driver_area = ConvexHull(self.initial[0].float().cpu().numpy()).volume
                        self.movement_scale = float(
                            np.clip(np.sqrt(source_area / max(driver_area, 1e-8)), 0.25, 4.0)
                        )
                    except Exception as exc:
                        raise FrameRejected("无法校准人体动作，请保持正面并重新开始") from exc
            if config.motion_mode == "relative":
                normalized = (
                    keypoints["fg_kp"] - self.initial
                ) * self.movement_scale + self.keypoints["fg_kp"]
            else:
                normalized = self.avd(self.keypoints, keypoints)["fg_kp"]
            if self.smoothed is not None:
                normalized = self.smoothed.lerp(normalized, 0.8)
            self.smoothed = normalized
            motion = self.dense(
                source_image=self.source,
                kp_driving={"fg_kp": normalized},
                kp_source=self.keypoints,
                bg_param=None,
                dropout_flag=False,
            )
            output = self.synthesize(motion)
            if not torch.isfinite(output).all():
                raise FrameRejected("动作模型输出异常，请更换参考图后重试")
            array = (output[0].permute(1, 2, 0).float().clamp(0, 1).cpu().numpy() * 255).astype(
                np.uint8
            )
        output_image = Image.fromarray(array).resize(
            (config.width, config.height), Image.Resampling.LANCZOS
        )
        out_buffer = io.BytesIO()
        output_image.save(out_buffer, format="JPEG", quality=90)
        input_buffer = io.BytesIO()
        original.save(input_buffer, format="JPEG", quality=85)
        return (
            out_buffer.getvalue(),
            input_buffer.getvalue(),
            dict(
                inference_ms=round((time.perf_counter() - start) * 1000, 1),
                vram_allocated_mb=round(torch.cuda.memory_allocated() / 1024**2),
                vram_reserved_mb=round(torch.cuda.memory_reserved() / 1024**2),
                width=config.width,
                height=config.height,
                model_width=self.inference_size,
                model_height=self.inference_size,
            ),
        )
