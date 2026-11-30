/// <reference lib="webworker" />
const scope = self as unknown as DedicatedWorkerGlobalScope;
scope.onmessage = async (
  event: MessageEvent<{ generated: ImageBitmap; original: ImageBitmap }>,
) => {
  const images = [event.data.generated, event.data.original];
  try {
    const blobs = await Promise.all(
      images.map(async (image) => {
        const canvas = new OffscreenCanvas(image.width, image.height);
        canvas.getContext("2d")!.drawImage(image, 0, 0);
        image.close();
        return canvas.convertToBlob({ type: "image/jpeg", quality: 0.85 });
      }),
    );
    const [generated, original] = await Promise.all(
      blobs.map((blob) => blob.arrayBuffer()),
    );
    scope.postMessage({ generated, original }, [generated, original]);
  } catch {
    images.forEach((image) => image.close());
    scope.postMessage({ error: "云画面编码失败" });
  }
};
export {};
