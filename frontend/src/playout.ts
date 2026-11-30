/** Small jitter buffer; every delivered image is an actual generated frame. */
export class PlayoutQueue<T extends { captured: number }> {
  private queue: { frame: T; due: number }[] = [];
  private transit: number[] = [];
  private lastCaptured = -Infinity;
  dropped = 0;
  constructor(
    private dispose: (frame: T) => void,
    private delayMs = 60,
  ) {}
  push(frame: T, arrival: number) {
    if (frame.captured <= this.lastCaptured) {
      this.dispose(frame);
      this.dropped++;
      return;
    }
    this.lastCaptured = frame.captured;
    this.transit.push(arrival - frame.captured);
    if (this.transit.length > 45) this.transit.shift();
    const baseline = Math.min(...this.transit);
    const due = Math.min(
      arrival + 100,
      frame.captured + baseline + this.delayMs,
    );
    this.queue.push({ frame, due });
    while (this.queue.length > 3) {
      this.dispose(this.queue.shift()!.frame);
      this.dropped++;
    }
  }
  take(now: number): T | null {
    let item: { frame: T; due: number } | undefined;
    while (this.queue.length && this.queue[0].due <= now) {
      if (item) {
        this.dispose(item.frame);
        this.dropped++;
      }
      item = this.queue.shift();
    }
    return item?.frame ?? null;
  }
  clear() {
    for (const item of this.queue) this.dispose(item.frame);
    this.queue = [];
    this.transit = [];
    this.lastCaptured = -Infinity;
  }
}
