import type { Frame, Layout } from "./types";

export async function decodePacket(buffer: ArrayBuffer): Promise<Frame> {
  if (buffer.byteLength < 18) throw new Error("无效视频数据");
  const view = new DataView(buffer);
  const length = view.getUint32(12, true);
  if (length < 2 || 16 + length >= buffer.byteLength)
    throw new Error("无效视频帧长度");
  const generatedBlob = new Blob([buffer.slice(16, 16 + length)], {
    type: "image/jpeg",
  });
  const originalBlob = new Blob([buffer.slice(16 + length)], {
    type: "image/jpeg",
  });
  const generated = await createImageBitmap(generatedBlob);
  try {
    const original = await createImageBitmap(originalBlob);
    return {
      generated,
      original,
      sequence: view.getUint32(0, true),
      captured: view.getFloat64(4, true),
    };
  } catch (error) {
    generated.close();
    throw error;
  }
}

export function closeFrame(frame: Frame | null) {
  frame?.generated.close();
  frame?.original.close();
}
export function drawFrame(
  canvas: HTMLCanvasElement,
  frame: Frame,
  layout: Layout,
) {
  canvas.dataset.sequence = String(frame.sequence);
  canvas.dataset.captured = String(frame.captured);
  canvas.dataset.presented = String(Date.now());
  const { width, height } = frame.generated;
  const targetHeight = height * (layout === "split" ? 2 : 1);
  if (canvas.width !== width || canvas.height !== targetHeight) {
    canvas.width = width;
    canvas.height = targetHeight;
  }
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.drawImage(frame.generated, 0, 0, width, height);
  if (layout === "split") {
    ctx.drawImage(frame.original, 0, height, width, height);
    ctx.fillStyle = "rgba(0,0,0,.5)";
    ctx.fillRect(0, height - 1, width, 2);
  }
}
export function clearCanvas(canvas: HTMLCanvasElement | null) {
  if (!canvas) return;
  delete canvas.dataset.sequence;
  delete canvas.dataset.captured;
  delete canvas.dataset.presented;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.fillStyle = "#101313";
  ctx.fillRect(0, 0, canvas.width, canvas.height);
}
export async function encodeInput(
  video: HTMLVideoElement,
  canvas: HTMLCanvasElement,
  sequence: number,
  width: number,
  height: number,
  region: "full" | "reference" = "full",
): Promise<ArrayBuffer | null> {
  if (video.readyState < 2 || !video.videoWidth) return null;
  if (canvas.width !== width) canvas.width = width;
  if (canvas.height !== height) canvas.height = height;
  const ctx = canvas.getContext("2d");
  if (!ctx) return null;
  const sourceWidth = video.videoWidth;
  const sourceY = region === "reference" ? video.videoHeight * (218 / 640) : 0;
  const sourceHeight =
    region === "reference"
      ? video.videoHeight * (390 / 640)
      : video.videoHeight;
  const scale = Math.max(width / sourceWidth, height / sourceHeight);
  const cropWidth = width / scale;
  const cropHeight = height / scale;
  ctx.drawImage(
    video,
    (sourceWidth - cropWidth) / 2,
    sourceY + (sourceHeight - cropHeight) / 2,
    cropWidth,
    cropHeight,
    0,
    0,
    width,
    height,
  );
  const captured = Date.now();
  const jpeg = await new Promise<Blob | null>((resolve) =>
    canvas.toBlob(resolve, "image/jpeg", 0.86),
  );
  if (!jpeg) return null;
  const bytes = new Uint8Array(await jpeg.arrayBuffer());
  const packet = new ArrayBuffer(12 + bytes.length);
  const view = new DataView(packet);
  view.setUint32(0, sequence, true);
  view.setFloat64(4, captured, true);
  new Uint8Array(packet, 12).set(bytes);
  return packet;
}
