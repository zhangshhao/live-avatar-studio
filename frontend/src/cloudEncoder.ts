type Encoded = { generated: ArrayBuffer; original: ArrayBuffer };
export class CloudEncoder {
  private worker = new Worker(
    new URL("./cloudEncoder.worker.ts", import.meta.url),
    { type: "module" },
  );
  private pending?: {
    resolve: (value: Encoded) => void;
    reject: (error: Error) => void;
  };
  private closed = false;
  constructor() {
    this.worker.onmessage = (
      event: MessageEvent<Encoded & { error?: string }>,
    ) => {
      const pending = this.pending;
      this.pending = undefined;
      if (event.data.error) pending?.reject(new Error(event.data.error));
      else pending?.resolve(event.data);
    };
    this.worker.onerror = () => {
      this.pending?.reject(new Error("后台画面编码器不可用"));
      this.pending = undefined;
    };
  }
  async encode(
    generated: HTMLCanvasElement,
    original: HTMLCanvasElement,
  ): Promise<Encoded> {
    if (this.closed || this.pending) throw new Error("画面编码器不可用");
    const images = await Promise.allSettled([
      createImageBitmap(generated),
      createImageBitmap(original),
    ]);
    if (this.closed || images.some((image) => image.status === "rejected")) {
      images.forEach((image) => {
        if (image.status === "fulfilled") image.value.close();
      });
      throw new Error("画面编码已取消");
    }
    const values = images.map(
      (image) => (image as PromiseFulfilledResult<ImageBitmap>).value,
    );
    return new Promise<Encoded>((resolve, reject) => {
      this.pending = { resolve, reject };
      this.worker.postMessage(
        { generated: values[0], original: values[1] },
        values,
      );
    });
  }
  close() {
    this.closed = true;
    this.worker.terminate();
    this.pending?.reject(new Error("画面编码已取消"));
    this.pending = undefined;
  }
}
