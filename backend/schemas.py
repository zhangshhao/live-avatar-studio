from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class RenderConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profile: Literal["turbo", "character", "motion", "xmax"] = "turbo"
    prompt: str = Field(
        default="A cinematic portrait of a person wearing a silver futuristic outfit, detailed face, realistic photography",
        min_length=1,
        max_length=1800,
    )
    negative_prompt: str = Field(
        default="deformed, extra limbs, extra fingers, blurry, watermark, text", max_length=1000
    )
    reference_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    width: int = Field(default=384, ge=256, le=1920, multiple_of=4)
    height: int = Field(default=512, ge=256, le=1920, multiple_of=4)
    steps: int = Field(default=2, ge=1, le=8)
    strength: float = Field(default=0.65, ge=0.2, le=1.0)
    reference_scale: float = Field(default=0.65, ge=0.0, le=1.0)
    seed: int = Field(default=42, ge=0, le=2147483647)
    input_fps: int = Field(default=30, ge=1, le=30)
    motion_mode: Literal["avd", "relative"] = "avd"
    pose_control: bool = False
    preserve_background: bool = False
    temporal_attention: bool = False
    temporal_blend: float = Field(default=0.12, ge=0, le=0.35)

    @model_validator(mode="after")
    def check_profile(self):
        if self.profile == "xmax":
            if self.width * self.height > 1920 * 1080 or len(self.prompt) > 1024:
                raise ValueError("XMAX 输出最高 1080p，提示词不能超过 1024 字符")
            return self
        if self.width > 768 or self.height > 768 or self.width % 64 or self.height % 64:
            raise ValueError("本地引擎尺寸必须为 64 的倍数且不超过 768")
        if self.width * self.height > 512 * 768:
            raise ValueError("8GB 显存配置下分辨率最高为 512×768 或等面积尺寸")
        if self.profile == "turbo" and (self.reference_id or self.pose_control):
            raise ValueError("极速模式只支持提示词重绘；参考人物和姿态控制请选择人物模式")
        if self.profile == "turbo" and int(self.steps * self.strength) < 1:
            raise ValueError("步数 × 重绘强度必须至少为 1；请增大步数或强度")
        if self.profile == "motion":
            if not self.reference_id:
                raise ValueError("动作驱动模式需要先上传参考人物图")
            if self.pose_control or self.preserve_background:
                raise ValueError("动作驱动模式使用参考图背景，请关闭姿态控制和原背景合成")
        return self


class PresetInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=60)
    color: str = Field(default="#c7e8c6", pattern=r"^#[a-fA-F0-9]{6}$")
    config: RenderConfig


class LoadRequest(BaseModel):
    profile: Literal["turbo", "character", "motion"] = "turbo"
    pose_control: bool = False


    @model_validator(mode="after")
    def check_load_profile(self):
        if self.profile in ("turbo", "motion") and self.pose_control:
            raise ValueError("当前引擎不支持外部姿态控制，请关闭此选项")
        return self


class LoginRequest(BaseModel):
    token: str = Field(max_length=256)


class StopRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: str = Field(pattern=r"^[a-f0-9]{32}$")
