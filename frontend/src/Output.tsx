import { useRef, useState } from "react";
import { useOutput } from "./useOutput";
import { clearCanvas, closeFrame, drawFrame } from "./video";
import type { Frame, Layout } from "./types";

export function Output() {
  const canvas = useRef<HTMLCanvasElement>(null);
  const current = useRef<Frame | null>(null);
  const layout =
    new URLSearchParams(location.search).get("layout") === "split"
      ? "split"
      : "generated";
  const [hasFrame, setHasFrame] = useState(false);
  const { connected, warning } = useOutput(true, (frame) => {
    closeFrame(current.current);
    current.current = frame;
    setHasFrame(Boolean(frame));
    if (frame && canvas.current)
      drawFrame(canvas.current, frame, layout as Layout);
    else clearCanvas(canvas.current);
  });
  return (
    <div className="output-page">
      <canvas ref={canvas} width="384" height="512" aria-label="直播输出" />
      {!hasFrame && (
        <div className="output-wait">
          <span className="wait-ring" />
          <p>{connected ? "等待生成画面" : "正在连接工作室"}</p>
          <small>开始生成后，这里将显示直播输出</small>
        </div>
      )}
      {warning && <div className="output-warning">{warning}</div>}
    </div>
  );
}
