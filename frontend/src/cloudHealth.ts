/** Pixel evidence, independent of RTC connection/decoder FPS. */
export class CloudFrameGuard {
  hasVisibleFrame = false;
  private began = 0;
  private lastFrame = 0;
  private blackSince: number | null = null;
  private sampledAt = -Infinity;
  private sample = document.createElement("canvas");
  constructor(now: number) {
    this.began = this.lastFrame = now;
    this.sample.width = this.sample.height = 16;
  }
  check(now: number, acceptedFrames: number): string | undefined {
    if (acceptedFrames === 0 && now - this.began > 15000)
      return "15 秒未收到可显示画面，已停止并回收云会话。云端准备期间可能已经扣费。";
    if (now - this.lastFrame > 15000)
      return "15 秒未收到新的有效画面，已停止并回收云会话。";
    return undefined;
  }
  observe(
    now: number,
    generated: CanvasImageSource,
    original: CanvasImageSource,
  ): string | undefined {
    this.lastFrame = now;
    if (now - this.sampledAt < 500) return undefined;
    this.sampledAt = now;
    const context = this.sample.getContext("2d", { willReadFrequently: true })!;
    const maxLight = (source: CanvasImageSource) => {
      context.drawImage(source, 0, 0, 16, 16);
      const pixels = context.getImageData(0, 0, 16, 16).data;
      let maximum = 0;
      for (let i = 0; i < pixels.length; i += 4)
        maximum = Math.max(maximum, pixels[i], pixels[i + 1], pixels[i + 2]);
      return maximum;
    };
    // A truly dark input is allowed; protect against a decoded but all-black result.
    const black = maxLight(generated) <= 6 && maxLight(original) > 24;
    if (!black) {
      this.hasVisibleFrame = true;
      this.blackSince = null;
      return undefined;
    }
    this.blackSince ??= now;
    if (now - this.blackSince >= 8000)
      return "云端连续返回黑画面超过 8 秒，已停止并回收会话。请勿连续重试，先检查输入和生成条件。";
    return undefined;
  }
}
