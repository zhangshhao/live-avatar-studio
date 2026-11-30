export type Profile = "turbo" | "character" | "motion";
export type Layout = "generated" | "split";
export interface RenderConfig {
  profile: Profile;
  prompt: string;
  negative_prompt: string;
  reference_id: string | null;
  width: number;
  height: number;
  steps: number;
  strength: number;
  reference_scale: number;
  seed: number;
  input_fps: number;
  motion_mode?: "avd" | "relative";
  pose_control: boolean;
  preserve_background: boolean;
  temporal_attention: boolean;
  temporal_blend: number;
}
export interface Preset {
  id: string;
  name: string;
  color: string;
  config: RenderConfig;
}
export interface Metrics {
  frames: number;
  dropped: number;
  attempted?: number;
  rejected?: number;
  inference_ms: number;
  fps: number;
  queue_ms: number;
  warning: string | null;
  vram_allocated_mb?: number;
  width?: number;
  height?: number;
}
export interface EngineReport {
  status: string;
  stage: string;
  error: string | null;
  profile: Profile | null;
  pose_control: boolean;
  gpu?: string;
  vram_total_mb?: number;
  vram_allocated_mb?: number;
}
export interface StudioStatus {
  session_id: string | null;
  active: boolean;
  publisher_connected: boolean;
  started_at: number | null;
  config: RenderConfig;
  metrics: Metrics;
  error: string | null;
  engine: EngineReport;
  virtual_camera?: { status: string; error: string | null };
  viewers: number;
}
export interface Frame {
  generated: ImageBitmap;
  original: ImageBitmap;
  captured: number;
  sequence: number;
}
export const defaultConfig: RenderConfig = {
  profile: "turbo",
  prompt:
    "A photorealistic person wearing a silver futuristic tailored jacket, detailed face, cinematic soft lighting, preserve the person's pose and room",
  negative_prompt:
    "deformed, extra limbs, extra fingers, blurry, watermark, text",
  reference_id: null,
  width: 384,
  height: 512,
  steps: 2,
  strength: 0.65,
  reference_scale: 0.65,
  seed: 42,
  input_fps: 30,
  pose_control: false,
  preserve_background: false,
  temporal_attention: false,
  temporal_blend: 0.12,
};
