# Third-party model and software notices

This project uses independently licensed third-party software and model weights. `uv.lock`, `frontend/package-lock.json` and `models.lock.json` record the selected versions. Application source does not change ownership or licenses of the upstream materials.

## Stability AI SD-Turbo

**Powered by Stability AI.**

This Stability AI Model is licensed under the Stability AI Community License, Copyright © Stability AI Ltd. All Rights Reserved.

Source: https://huggingface.co/stabilityai/sd-turbo

License copy: `licenses/SD-Turbo-LICENSE.md`, and `models/pinned/stabilityai--sd-turbo/LICENSE.md`. Read commercial registration, revenue thresholds, attribution, distribution and use terms before commercial deployment. The application replaces the decoder at inference time with TAESD; pretrained SD-Turbo weights are not edited on disk.

## Other models

| Model | Source | Reported upstream license |
|---|---|---|
| DreamShaper 8 | https://huggingface.co/Lykon/dreamshaper-8 | CreativeML OpenRAIL-M; derived from Stable Diffusion |
| LCM-LoRA SD1.5 | https://huggingface.co/latent-consistency/lcm-lora-sdv1-5 | OpenRAIL++ |
| IP-Adapter | https://huggingface.co/h94/IP-Adapter | Apache-2.0; bundled image encoder has its own upstream model provenance |
| OpenPose ControlNet v1.1 | https://huggingface.co/lllyasviel/control_v11p_sd15_openpose | OpenRAIL |
| TAESD | https://huggingface.co/madebyollin/taesd | MIT |
| MediaPipe Pose | https://github.com/google-ai-edge/mediapipe | See MediaPipe package and model notices |

Cached model cards accompany downloaded weights. A license tag is a locator, not a replacement for the full upstream conditions and any base-model terms.

Python and front-end dependencies retain their own license files in the installed packages. This project does not include or derive code from Scope or StreamV2V; those were research references, not bundled dependencies.

## TPS 人物动作驱动

源代码：yoyo-nb/Thin-Plate-Spline-Motion-Model，commit `c616878812c9870ed81ac72561be2676fd7180e2`，MIT。使用的五个原始模块和 MIT 许可位于 `backend/vendor/tps/`，仅调整相对导入及 torchvision API。推理端的固定参考图编码缓存位于 `backend/motion.py`。TED 权重来自作者 README 提供的下载目录，SHA256 `b067b374bf9bd11dcc1a00261c323264ccefaded449690aa4c3f6f16ac0ea0ed`。不包含训练数据。模型处理不了的新视角、手部细节可能失真。
