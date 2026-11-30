import { useEffect, useRef, useState } from "react";
import { PlayoutQueue } from "./playout";
import { socketUrl } from "./api";
import { closeFrame, decodePacket } from "./video";
import type { Frame, Metrics, StudioStatus } from "./types";

export function useOutput(
  enabled: boolean,
  onFrame: (frame: Frame | null) => void,
  onStatus?: (status: StudioStatus) => void,
) {
  const onFrameRef = useRef(onFrame);
  onFrameRef.current = onFrame;
  const statusRef = useRef(onStatus);
  statusRef.current = onStatus;
  const [connected, setConnected] = useState(false);
  const [metrics, setMetrics] = useState<Metrics | null>(null);
  const [warning, setWarning] = useState("");
  useEffect(() => {
    if (!enabled) return;
    let disposed = false;
    let socket: WebSocket | null = null;
    let timer = 0;
    let epoch = 0;
    let decoding = false;
    let pending: ArrayBuffer | null = null;
    const playout = new PlayoutQueue<Frame>((frame) => closeFrame(frame));
    let animation = 0;
    let latestMetrics: Metrics | null = null;
    const metricsTimer = window.setInterval(() => {
      if (latestMetrics) {
        setMetrics(latestMetrics);
        latestMetrics = null;
      }
    }, 250);
    const present = (now: number) => {
      if (disposed) return;
      const frame = playout.take(now);
      if (frame) onFrameRef.current(frame);
      animation = requestAnimationFrame(present);
    };
    animation = requestAnimationFrame(present);
    const decode = async (buffer: ArrayBuffer) => {
      if (decoding) {
        pending = buffer;
        return;
      }
      decoding = true;
      const generation = epoch;
      try {
        const frame = await decodePacket(buffer);
        if (!disposed && generation === epoch) {
          setWarning("");
          playout.push(frame, performance.now());
        } else closeFrame(frame);
      } catch {
        if (!disposed) setWarning("视频帧解码失败，等待下一帧");
      } finally {
        decoding = false;
        const next = pending;
        pending = null;
        if (next && !disposed) void decode(next);
      }
    };
    const connect = () => {
      if (disposed) return;
      socket = new WebSocket(socketUrl("/api/output/socket"));
      socket.binaryType = "arraybuffer";
      socket.onopen = () => setConnected(true);
      socket.onmessage = (event) => {
        if (event.data instanceof ArrayBuffer) {
          void decode(event.data);
          return;
        }
        try {
          const message = JSON.parse(event.data);
          if (message.type === "metrics") latestMetrics = message.data;
          if (message.type === "warning") setWarning(message.message);
          if (message.type === "status") statusRef.current?.(message.data);
          if (message.type === "clear") {
            epoch++;
            pending = null;
            setWarning("");
            latestMetrics = null;
            playout.clear();
            setMetrics(null);
            onFrameRef.current(null);
          }
        } catch {
          setWarning("收到无效状态消息");
        }
      };
      socket.onclose = () => {
        epoch++;
        pending = null;
        if (!disposed) {
          playout.clear();
          latestMetrics = null;
          setMetrics(null);
          setConnected(false);
          onFrameRef.current(null);
          timer = window.setTimeout(connect, 2000);
        }
      };
      socket.onerror = () => socket?.close();
    };
    connect();
    return () => {
      disposed = true;
      epoch++;
      pending = null;
      clearTimeout(timer);
      clearInterval(metricsTimer);
      cancelAnimationFrame(animation);
      playout.clear();
      socket?.close();
      onFrameRef.current(null);
    };
  }, [enabled]);
  return { connected, metrics, warning };
}
