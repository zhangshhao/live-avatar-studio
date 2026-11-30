import { useCallback, useEffect, useRef, useState } from "react";
import { api, post, socketUrl, friendlyError, download } from "./api";
import { defaultConfig } from "./types";
import type { Preset, RenderConfig } from "./types";
import type { CloudDriver } from "./xmaxDriver";
import "./xmax.css";
import { CloudEncoder } from "./cloudEncoder";
import { CloudFrameGuard } from "./cloudHealth";

type CloudConfig = Omit<RenderConfig, "profile"> & { profile: "xmax" };
type CloudStatus = {
  configured: boolean;
  lease_id: string | null;
  deadline: number | null;
  pending_cleanup: number;
  cleanup_error: boolean;
  max_seconds: number;
};
type Lease = {
  id: string;
  temporaryApiKey: string;
  referencePath: string | null;
  model: string;
  deadline: number;
};
type Run = {
  cancelled: boolean;
  lease?: Lease;
  socket?: WebSocket;
  driver?: CloudDriver;
  encoder?: CloudEncoder;
  stream?: MediaStream;
  timer?: number;
  pulse?: number;
  sequence: number;
  encoding: boolean;
  lastFrame: number;
  remoteTime: number;
  lastImage: number;
  config: CloudConfig;
};
function cropFrame(
  context: CanvasRenderingContext2D,
  video: HTMLVideoElement,
  width: number,
  height: number,
  crop: number[] | null,
) {
  let [x, y, w, h] = crop ?? [0, 0, video.videoWidth, video.videoHeight];
  x = Math.max(0, Math.min(x, video.videoWidth - 1));
  y = Math.max(0, Math.min(y, video.videoHeight - 1));
  w = Math.max(1, Math.min(w, video.videoWidth - x));
  h = Math.max(1, Math.min(h, video.videoHeight - y));
  const ratio = width / height;
  if (w / h > ratio) {
    const next = h * ratio;
    x += (w - next) / 2;
    w = next;
  } else {
    const next = w / ratio;
    y += (h - next) / 2;
    h = next;
  }
  context.drawImage(video, x, y, w, h, 0, 0, width, height);
}

export function XmaxStudio() {
  const [status, setStatus] = useState<CloudStatus | null>(null);
  const [error, setError] = useState("");
  const [phase, setPhase] = useState("未连接");
  const [busy, setBusy] = useState(false);
  const [updating, setUpdating] = useState(false);
  const [source, setSource] = useState("");
  const [key, setKey] = useState("");
  const [saving, setSaving] = useState(false);
  const [authRequired, setAuthRequired] = useState(false);
  const [accessToken, setAccessToken] = useState("");
  const [prompt, setPrompt] = useState(
    "视频中角色替换成参考图中角色，保持人物动作自然、画面连续稳定",
  );
  const [model, setModel] = useState("x2.1-flash");
  const [seconds, setSeconds] = useState(30);
  const [points, setPoints] = useState(15);
  const [size, setSize] = useState("768x1024");
  const [reference, setReference] = useState<string | null>(null);
  const [presets, setPresets] = useState<Preset[]>([]);
  const [useCrop, setUseCrop] = useState(false);
  const [crop, setCrop] = useState([0, 218, 288, 390]);
  const [remaining, setRemaining] = useState(0);
  const [fps, setFps] = useState(0);
  const [bridgeFps, setBridgeFps] = useState(0);
  const [frames, setFrames] = useState(0);
  const [hasImage, setHasImage] = useState(false);
  const [recording, setRecording] = useState(false);
  const [audio, setAudio] = useState(false);
  const [cameraRunning, setCameraRunning] = useState(false);
  const video = useRef<HTMLVideoElement>(null);
  const input = useRef<HTMLCanvasElement>(null);
  const output = useRef<HTMLCanvasElement>(null);
  const remote = useRef<HTMLDivElement>(null);
  const camera = useRef<MediaStream | null>(null);
  const mediaURL = useRef("");
  const active = useRef<Run | null>(null);
  const mounted = useRef(true);
  const recorder = useRef<MediaRecorder | null>(null);
  const recordStream = useRef<MediaStream | null>(null);
  const mic = useRef<MediaStream | null>(null);
  const recordTimer = useRef(0);
  const captureCrop = useRef<number[] | null>(null);
  const recordingPending = useRef(false);
  const conditionsPending = useRef(false);
  captureCrop.current = useCrop ? crop : null;

  const refresh = useCallback(async () => {
    const value = await api<CloudStatus>("/api/xmax/status");
    if (mounted.current) setStatus(value);
    return value;
  }, []);
  const stopRecord = useCallback(() => {
    if (recorder.current?.state === "recording") recorder.current.stop();
  }, []);
  const dispose = useCallback(async (run: Run) => {
    run.cancelled = true;
    if (run.timer) clearInterval(run.timer);
    run.encoder?.close();
    if (run.pulse) clearInterval(run.pulse);
    run.socket?.close();
    run.stream?.getTracks().forEach((track) => track.stop());
    await Promise.allSettled([
      run.driver
        ? Promise.race([
            run.driver.close(),
            new Promise<void>((resolve) => window.setTimeout(resolve, 8000)),
          ])
        : undefined,
      run.lease
        ? api<{ ok: boolean }>("/api/xmax/" + run.lease.id + "/stop", {
            method: "POST",
            signal: AbortSignal.timeout(20000),
          })
        : undefined,
    ]);
  }, []);
  const stop = useCallback(async () => {
    const run = active.current;
    if (!run) return;
    active.current = null;
    stopRecord();
    setPhase("正在断开并回收会话");
    setBusy(true);
    await dispose(run);
    if (mounted.current) {
      setBusy(false);
      setRemaining(0);
      setPhase("已停止");
      setFps(0);
      setBridgeFps(0);
      await refresh().catch((e) => setError(friendlyError(e)));
    }
  }, [dispose, refresh, stopRecord]);
  const stopRef = useRef(stop);
  stopRef.current = stop;

  useEffect(() => {
    mounted.current = true;
    void refresh().catch((e) => setError(friendlyError(e)));
    void api<{ authenticated: boolean }>("/api/auth").then((value) => {
      if (mounted.current) setAuthRequired(!value.authenticated);
    });
    void api<{ id: string; url: string }[]>("/api/xmax/references")
      .then((items) => {
        if (mounted.current)
          setPresets(
            items.map((item, i) => ({
              id: item.id,
              name: "参考角色 " + (i + 1),
              color: "#ffffff",
              config: { ...defaultConfig, reference_id: item.id },
            })),
          );
      })
      .catch(() => {});
    const poll = window.setInterval(() => void refresh().catch(() => {}), 3000);
    const leaving = () => {
      const run = active.current;
      if (run) {
        run.cancelled = true;
        run.socket?.close();
        if (run.lease)
          void fetch("/api/xmax/" + run.lease.id + "/stop", {
            method: "POST",
            keepalive: true,
          });
      }
    };
    window.addEventListener("pagehide", leaving);
    return () => {
      mounted.current = false;
      clearInterval(poll);
      window.removeEventListener("pagehide", leaving);
      if (active.current) void dispose(active.current);
      active.current = null;
      camera.current?.getTracks().forEach((track) => track.stop());
      if (mediaURL.current) URL.revokeObjectURL(mediaURL.current);
      if (recordTimer.current) clearTimeout(recordTimer.current);
      stopRecord();
    };
  }, [dispose, refresh, stopRecord]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      if (video.current && input.current && video.current.readyState >= 2) {
        const canvas = input.current;
        cropFrame(
          canvas.getContext("2d")!,
          video.current,
          canvas.width,
          canvas.height,
          captureCrop.current,
        );
      }
    }, 33);
    return () => clearInterval(timer);
  }, []);

  const setFile = async (file?: File) => {
    if (!file || !video.current || active.current) return;
    setError("");
    camera.current?.getTracks().forEach((track) => track.stop());
    camera.current = null;
    video.current.srcObject = null;
    if (mediaURL.current) URL.revokeObjectURL(mediaURL.current);
    mediaURL.current = URL.createObjectURL(file);
    video.current.src = mediaURL.current;
    try {
      await video.current.play();
      setSource(file.name);
    } catch (e) {
      setError(friendlyError(e));
    }
  };
  const useCamera = async () => {
    try {
      setError("");
      const next = await navigator.mediaDevices.getUserMedia({
        video: { width: 1280, height: 720 },
        audio: false,
      });
      camera.current?.getTracks().forEach((track) => track.stop());
      if (!mounted.current || !video.current) {
        next.getTracks().forEach((track) => track.stop());
        return;
      }
      camera.current = next;
      video.current.removeAttribute("src");
      video.current.srcObject = next;
      await video.current.play();
      setSource("摄像头");
      setUseCrop(false);
    } catch (e) {
      setError(friendlyError(e));
    }
  };
  const upload = async (file?: File) => {
    if (!file) return;
    try {
      const data = new FormData();
      data.append("file", file);
      const result = await api<{ id: string }>("/api/references", {
        method: "POST",
        body: data,
      });
      setReference(result.id);
      setPresets((old) => [
        {
          id: result.id,
          name: file.name,
          color: "#ffffff",
          config: { ...defaultConfig, reference_id: result.id },
        },
        ...old,
      ]);
    } catch (e) {
      setError(friendlyError(e));
    }
  };
  const referencePath = async (id: string | null) => {
    if (!id) return undefined;
    const result = await post<{ url: string }>("/api/xmax/reference/" + id);
    return result.url;
  };
  const login = async () => {
    setSaving(true);
    setError("");
    try {
      await post("/api/login", { token: accessToken });
      setAccessToken("");
      setAuthRequired(false);
      await refresh();
      const items = await api<{ id: string }[]>("/api/xmax/references");
      setPresets(
        items.map((item, i) => ({
          id: item.id,
          name: "参考角色 " + (i + 1),
          color: "#ffffff",
          config: { ...defaultConfig, reference_id: item.id },
        })),
      );
    } catch (e) {
      setError(friendlyError(e));
    } finally {
      setSaving(false);
    }
  };
  const saveKey = async () => {
    setSaving(true);
    setError("");
    try {
      const next = await post<CloudStatus>("/api/xmax/credentials", {
        api_key: key,
      });
      setStatus(next);
      setKey("");
    } catch (e) {
      setError(friendlyError(e));
    } finally {
      setSaving(false);
    }
  };
  const start = async () => {
    if (active.current) return;
    if (!source || !video.current || video.current.readyState < 2) {
      setError("请先选择视频或打开摄像头，等待原画预览出现");
      return;
    }
    const [width, height] = size.split("x").map(Number);
    const config: CloudConfig = {
      ...defaultConfig,
      profile: "xmax",
      prompt,
      width,
      height,
      reference_id: reference,
    };
    const run: Run = {
      cancelled: false,
      sequence: 0,
      encoding: false,
      lastFrame: 0,
      remoteTime: -1,
      lastImage: performance.now(),
      config,
    };
    active.current = run;
    setError("");
    setBusy(true);
    setPhase(reference ? "上传参考图，成功后连接云服务" : "准备云会话");
    setFps(0);
    setFrames(0);
    setHasImage(false);
    setBridgeFps(0);
    const outputContext = output.current?.getContext("2d");
    if (outputContext && output.current)
      outputContext.clearRect(
        0,
        0,
        output.current.width,
        output.current.height,
      );
    try {
      if (video.current.paused) await video.current.play();
      run.lease = await post<Lease>("/api/xmax/start", {
        config,
        model,
        max_seconds: seconds,
        points_limit: points,
      });
      if (run.cancelled) {
        await dispose(run);
        return;
      }
      const ws = new WebSocket(socketUrl("/api/xmax/live/" + run.lease.id));
      run.socket = ws;
      await new Promise<void>((resolve, reject) => {
        const timeout = window.setTimeout(() => {
          ws.close();
          reject(new Error("连接本机输出通道超时"));
        }, 10000);
        ws.onopen = () => {
          clearTimeout(timeout);
          resolve();
        };
        ws.onerror = () => {
          clearTimeout(timeout);
          reject(new Error("本机输出通道连接失败"));
        };
        ws.onclose = () => {
          clearTimeout(timeout);
          reject(new Error("本机会话已结束"));
        };
      });
      if (run.cancelled) {
        await dispose(run);
        return;
      }
      ws.onclose = () => {
        if (!run.cancelled) {
          setError("输出连接已断开，会话正在回收");
          void stopRef.current();
        }
      };
      run.pulse = window.setInterval(() => {
        if (run.lease) {
          const left = Math.max(
            0,
            Math.ceil(run.lease.deadline - Date.now() / 1000),
          );
          setRemaining(left);
          if (!left) {
            void stopRef.current();
            return;
          }
        }
        if (ws.readyState === WebSocket.OPEN)
          ws.send(JSON.stringify({ type: "pulse" }));
      }, 5000);
      run.stream = input.current!.captureStream(30);
      const { createDriver } = await import("./xmaxDriver");
      if (run.cancelled) {
        await dispose(run);
        return;
      }
      run.driver = await createDriver({
        key: run.lease.temporaryApiKey,
        model: run.lease.model,
        track: run.stream.getVideoTracks()[0],
        width,
        height,
        container: remote.current!,
        state: (state, sid, problem) => {
          if (run.cancelled) return;
          const names: Record<string, string> = {
            Idle: "等待",
            Preparing: "准备连接",
            Ready: "准备就绪",
            Connecting: "连接云服务",
            Connected: "已连接",
            Starting: "启动生成",
            Generating: run.sequence > 0 ? "正在生成" : "云已连接，等待画面",
            Disconnecting: "正在断开",
          };
          setPhase(names[state] ?? state);
          if (sid && ws.readyState === WebSocket.OPEN)
            ws.send(JSON.stringify({ session_id: sid }));
          if (problem) {
            setError(problem);
            void stopRef.current();
          }
        },
        stats: (value) => {
          if (!run.cancelled) setFps(value);
        },
      });
      if (run.cancelled) {
        await dispose(run);
        return;
      }
      const path = run.lease.referencePath ?? undefined;
      if (run.cancelled) {
        await dispose(run);
        return;
      }
      await run.driver.generate(prompt, path);
      if (run.cancelled) {
        await dispose(run);
        return;
      }
      setBusy(false);
      run.lastImage = performance.now();
      const health = new CloudFrameGuard(run.lastImage);
      run.encoder = new CloudEncoder();
      let count = 0;
      let lastStats = performance.now();
      let lastCount = 0;
      let imageShown = false;
      const publish = async () => {
        if (run.cancelled || !run.driver || !run.lease) return;
        const now = performance.now();
        const left = Math.max(
          0,
          Math.ceil(run.lease.deadline - Date.now() / 1000),
        );
        setRemaining(left);
        if (!left) {
          void stopRef.current();
          return;
        }
        const missing = health.check(now, run.sequence);
        if (missing) {
          setError(missing);
          void stopRef.current();
          return;
        }
        if (
          run.encoding ||
          now - run.lastFrame < 30 ||
          ws.readyState !== WebSocket.OPEN ||
          ws.bufferedAmount > 1024 * 1024
        )
          return;
        const result = run.driver.video;
        if (
          result.readyState < 2 ||
          result.getVideoPlaybackQuality().totalVideoFrames === run.remoteTime
        )
          return;
        run.remoteTime = result.getVideoPlaybackQuality().totalVideoFrames;
        run.lastFrame = now;
        run.lastImage = now;
        run.encoding = true;
        try {
          const target = output.current!;
          if (target.width !== width) target.width = width;
          if (target.height !== height) target.height = height;
          const rect = target.getBoundingClientRect();
          if (
            !target.isConnected ||
            rect.width < 2 ||
            rect.height < 2 ||
            getComputedStyle(target).visibility === "hidden"
          )
            throw new Error("生成预览未能显示，已停止并回收云会话");
          target.getContext("2d")!.drawImage(result, 0, 0, width, height);
          const invalid = health.observe(now, target, input.current!);
          if (invalid) throw new Error(invalid);
          if (!imageShown && health.hasVisibleFrame) {
            imageShown = true;
            setHasImage(true);
            setPhase("正在生成");
          }
          const { generated: g, original: o } = await run.encoder!.encode(
            target,
            input.current!,
          );
          if (run.cancelled || ws.readyState !== WebSocket.OPEN) return;
          if (16 + g.byteLength + o.byteLength > 2 * 1024 * 1024)
            throw new Error("画面数据超过 2MB，请停止后选择较小画幅");
          const packet = new Uint8Array(16 + g.byteLength + o.byteLength);
          const header = new DataView(packet.buffer);
          header.setUint32(0, ++run.sequence, true);
          header.setFloat64(4, Date.now(), true);
          header.setUint32(12, g.byteLength, true);
          packet.set(new Uint8Array(g), 16);
          packet.set(new Uint8Array(o), 16 + g.byteLength);
          ws.send(packet);
          count++;
          if (now - lastStats >= 1000) {
            setBridgeFps(((count - lastCount) * 1000) / (now - lastStats));
            setFrames(count);
            lastStats = now;
            lastCount = count;
          }
        } catch (e) {
          if (!run.cancelled) {
            setError(friendlyError(e));
            void stopRef.current();
          }
        } finally {
          run.encoding = false;
        }
      };
      run.timer = window.setInterval(() => void publish(), 33);
      void publish();
    } catch (e) {
      if (!run.cancelled) setError(friendlyError(e));
      if (active.current === run) await stopRef.current();
      else await dispose(run);
    } finally {
      if (mounted.current) void refresh().catch(() => {});
    }
  };
  const update = async () => {
    const run = active.current;
    if (!run?.driver || run.cancelled || conditionsPending.current) return;
    conditionsPending.current = true;
    setUpdating(true);
    setError("");
    try {
      const path = await referencePath(reference);
      if (!run.cancelled) await run.driver.generate(prompt, path);
      if (!run.cancelled) {
        run.config = { ...run.config, prompt, reference_id: reference };
        await api("/api/xmax/" + run.lease!.id + "/config", {
          method: "PUT",
          body: JSON.stringify(run.config),
        });
      }
    } catch (e) {
      setError(friendlyError(e));
    } finally {
      conditionsPending.current = false;
      setUpdating(false);
    }
  };
  const record = async () => {
    if (recording) {
      stopRecord();
      return;
    }
    if (recordingPending.current) return;
    recordingPending.current = true;
    try {
      if (!output.current || !active.current) return;
      const stream = output.current.captureStream(30);
      recordStream.current = stream;
      if (audio) {
        mic.current = await navigator.mediaDevices.getUserMedia({
          audio: true,
        });
        if (!active.current) {
          mic.current.getTracks().forEach((track) => track.stop());
          stream.getTracks().forEach((track) => track.stop());
          return;
        }
        mic.current.getAudioTracks().forEach((track) => stream.addTrack(track));
      }
      const mimeType = [
        "video/webm;codecs=vp9,opus",
        "video/webm;codecs=vp8,opus",
        "video/webm",
      ].find((value) => MediaRecorder.isTypeSupported(value));
      const next = new MediaRecorder(
        stream,
        mimeType ? { mimeType, videoBitsPerSecond: 5000000 } : undefined,
      );
      const chunks: Blob[] = [];
      let total = 0;
      next.ondataavailable = (event) => {
        if (event.data.size) {
          chunks.push(event.data);
          total += event.data.size;
          if (total > 512 * 1024 * 1024) next.stop();
        }
      };
      next.onstop = () => {
        clearTimeout(recordTimer.current);
        const url = URL.createObjectURL(
          new Blob(chunks, { type: next.mimeType }),
        );
        download(
          url,
          "xmax-" + new Date().toISOString().replaceAll(":", "-") + ".webm",
        );
        window.setTimeout(() => URL.revokeObjectURL(url), 30000);
        stream.getTracks().forEach((track) => track.stop());
        mic.current?.getTracks().forEach((track) => track.stop());
        mic.current = null;
        recordStream.current = null;
        recorder.current = null;
        if (mounted.current) setRecording(false);
      };
      recorder.current = next;
      next.start(1000);
      setRecording(true);
      recordTimer.current = window.setTimeout(stopRecord, 5 * 60 * 1000);
    } catch (e) {
      recordStream.current?.getTracks().forEach((track) => track.stop());
      mic.current?.getTracks().forEach((track) => track.stop());
      setError(friendlyError(e));
    } finally {
      recordingPending.current = false;
    }
  };
  const snapshot = async () => {
    try {
      const value = await post<{ url: string }>("/api/snapshot");
      download(value.url, "xmax-snapshot.jpg");
    } catch (e) {
      setError(friendlyError(e));
    }
  };
  const virtualCamera = async () => {
    try {
      await post("/api/virtual-camera/" + (cameraRunning ? "stop" : "start"));
      setCameraRunning(!cameraRunning);
    } catch (e) {
      setError(friendlyError(e));
    }
  };
  const running = Boolean(active.current);
  const [width, height] = size.split("x").map(Number);
  return (
    <div className="xmax-page">
      <header className="xmax-header">
        <a href="/">映身 LIVE STUDIO</a>
        <nav>
          <a href="/">本地 GPU</a>
          <strong>XMAX 云端</strong>
          <a href="/output" target="_blank" rel="noreferrer">
            OBS 输出 ↗
          </a>
        </nav>
        <span className="cloud-badge">CLOUD · 按额度使用</span>
      </header>
      <main className="xmax-main">
        <div className="xmax-title">
          <div>
            <small>REALTIME CHARACTER STUDIO</small>
            <h1>让角色跟着你动。</h1>
            <p>官方 XMAX 接口 · 实时人物变换 · 参考图与提示词切换</p>
          </div>
          <div className="cloud-state" role="status">
            {phase}
            {remaining > 0 && <b>剩余 {remaining} 秒</b>}
          </div>
        </div>
        {authRequired && (
          <div className="cloud-panel cloud-login">
            <h2>登录工作站</h2>
            <label>
              工作站访问口令
              <input
                aria-label="工作站访问口令"
                type="password"
                value={accessToken}
                autoComplete="current-password"
                onChange={(event) => setAccessToken(event.target.value)}
              />
            </label>
            <button
              disabled={saving || !accessToken}
              onClick={() => void login()}
            >
              登录工作站
            </button>
          </div>
        )}
        {error && (
          <div className="cloud-error" role="alert">
            {error}
            <button onClick={() => setError("")}>关闭</button>
          </div>
        )}
        {status?.pending_cleanup ? (
          <div className="cloud-error">
            云端会话正在回收。
            {status.cleanup_error
              ? "网络请求失败，服务端正在重试，请保持本机服务运行。"
              : "回收完成前不能新建会话。"}
          </div>
        ) : null}
        {status?.lease_id && !running && (
          <div className="cloud-notice">
            已有云会话正在其他页面运行。
            <button
              onClick={() =>
                void post("/api/xmax/" + status.lease_id + "/stop")
                  .then(refresh)
                  .catch((e) => setError(friendlyError(e)))
              }
            >
              停止该会话
            </button>
          </div>
        )}
        <div className="xmax-grid">
          <aside className="cloud-panel cloud-controls">
            <h2>01 / 云端连接</h2>
            <p className="cloud-muted">
              {status?.configured
                ? "已配置永久密钥，浏览器仅使用限时、限额的临时凭据。"
                : "请在 XMAX 平台创建 API Key，再保存到这台工作站。"}
            </p>
            <label>
              API Key
              <input
                aria-label="XMAX API Key"
                type="password"
                autoComplete="off"
                value={key}
                onChange={(e) => setKey(e.target.value)}
                placeholder={
                  status?.configured ? "已配置；输入新密钥可更换" : "uk-…"
                }
                disabled={running || saving}
              />
            </label>
            <button
              onClick={() => void saveKey()}
              disabled={!key || saving || running}
            >
              {saving ? "正在保存" : "保存密钥到本机"}
            </button>
            <label>
              生成模型
              <select
                value={model}
                disabled={running}
                onChange={(e) => {
                  setModel(e.target.value);
                  setSize(
                    e.target.value === "x2.1-flash" ? "768x1024" : "1152x1536",
                  );
                }}
              >
                <option value="x2.1-flash">X2.1 Flash · 优先低费用</option>
                <option value="x2.1">X2.1 · 标准版</option>
              </select>
            </label>
            <div className="cloud-two">
              <label>
                最长运行 / 秒
                <input
                  type="number"
                  min="30"
                  max={status?.max_seconds ?? 28800}
                  value={seconds}
                  disabled={running}
                  onChange={(e) => setSeconds(Number(e.target.value))}
                />
              </label>
              <label>
                积分上限
                <input
                  type="number"
                  min="1"
                  max="30000"
                  value={points}
                  disabled={running}
                  onChange={(e) => setPoints(Number(e.target.value))}
                />
              </label>
            </div>
            <p className="cloud-muted">
              点击开始会连接付费云服务。时长与积分任一达到限制即结束，连接准备也占用时限；具体扣费以
              XMAX 账单为准。当前默认最多 {points} 积分、{seconds} 秒。
            </p>
            <h2>02 / 输入与画幅</h2>
            <div className="cloud-two">
              <button onClick={() => void useCamera()} disabled={running}>
                打开摄像头
              </button>
              <label className="cloud-file">
                导入视频
                <input
                  aria-label="导入视频"
                  type="file"
                  accept="video/*"
                  disabled={running}
                  onChange={(e) => void setFile(e.target.files?.[0])}
                />
              </label>
            </div>
            <p className="cloud-muted">{source || "尚未选择输入"}</p>
            <label>
              输出画幅
              <select
                value={size}
                disabled={running}
                onChange={(e) => setSize(e.target.value)}
              >
                {(model === "x2.1-flash"
                  ? [
                      ["768x1024", "768 × 1024 · 竖屏"],
                      ["704x1280", "704 × 1280 · 竖屏宽幅"],
                      ["1280x704", "1280 × 704 · 横屏"],
                      ["960x960", "960 × 960 · 方形"],
                      ["1024x768", "1024 × 768 · 横屏 4:3"],
                    ]
                  : [
                      ["1152x1536", "1152 × 1536 · 竖屏"],
                      ["1080x1920", "1080 × 1920 · 竖屏高清"],
                      ["1920x1080", "1920 × 1080 · 横屏高清"],
                      ["1408x1408", "1408 × 1408 · 方形"],
                      ["1536x1152", "1536 × 1152 · 横屏 4:3"],
                    ]
                ).map(([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
            <label className="cloud-check">
              <input
                type="checkbox"
                checked={useCrop}
                disabled={running}
                onChange={(e) => setUseCrop(e.target.checked)}
              />
              裁剪输入区域（演示原片可用下列默认值）
            </label>
            {useCrop && (
              <div className="cloud-crop">
                {["X", "Y", "宽", "高"].map((name, i) => (
                  <label key={name}>
                    {name}
                    <input
                      aria-label={"裁剪" + name}
                      type="number"
                      min={i < 2 ? 0 : 1}
                      value={crop[i]}
                      disabled={running}
                      onChange={(e) =>
                        setCrop(
                          crop.map((v, j) =>
                            j === i ? Number(e.target.value) : v,
                          ),
                        )
                      }
                    />
                  </label>
                ))}
              </div>
            )}
            <h2>03 / 角色与生成条件</h2>
            <div className="cloud-references">
              <button
                className={!reference ? "chosen" : ""}
                onClick={() => setReference(null)}
              >
                仅提示词
              </button>
              {presets.map((item) => (
                <button
                  key={item.id}
                  className={
                    reference === item.config.reference_id ? "chosen" : ""
                  }
                  onClick={() => setReference(item.config.reference_id)}
                  title={item.name}
                >
                  <img
                    src={
                      "/media/references/" + item.config.reference_id + ".jpg"
                    }
                    alt={item.name}
                  />
                </button>
              ))}
            </div>
            <label className="cloud-file">
              上传参考图
              <input
                aria-label="上传参考图"
                type="file"
                accept="image/jpeg,image/png,image/webp"
                onChange={(e) => void upload(e.target.files?.[0])}
              />
            </label>
            <label>
              提示词
              <textarea
                aria-label="提示词"
                rows={4}
                maxLength={1024}
                value={prompt}
                onChange={(e) => setPrompt(e.target.value)}
              />
            </label>
            <button
              onClick={() => void update()}
              disabled={!running || busy || updating}
            >
              {updating ? "正在更新" : "应用角色 / 提示词"}
            </button>
            <p className="cloud-muted">
              开始后选择另一张图，点击应用即可更新同一会话；无需重新开始。画面、参考图和提示词会发送到
              XMAX。
            </p>
          </aside>
          <section className="cloud-panel cloud-stage">
            <div className="cloud-stage-head">
              <h2>实时预览</h2>
              <span>
                云解码 {fps.toFixed(1)} FPS · 输出转发 {bridgeFps.toFixed(1)}{" "}
                FPS
              </span>
            </div>
            <div className="cloud-previews">
              <div>
                <h3>上传原画</h3>
                <canvas
                  ref={input}
                  width={width}
                  height={height}
                  aria-label="上传原画"
                />
              </div>
              <div>
                <h3>XMAX 生成 {hasImage ? "· 已显示画面" : "· 等待画面"}</h3>
                <div
                  className="cloud-remote"
                  style={{ aspectRatio: width / height }}
                  aria-label="XMAX 生成画面"
                >
                  <canvas
                    ref={output}
                    className="cloud-result"
                    width={width}
                    height={height}
                    aria-label="生成输出画布"
                  />
                  {!hasImage && (
                    <div className="cloud-image-wait">
                      {running ? "等待第一张可显示画面…" : "尚未生成画面"}
                    </div>
                  )}
                </div>
              </div>
            </div>
            <div ref={remote} className="cloud-sdk-host" aria-hidden="true" />
            <p className="cloud-muted">
              左侧是当前原画，右侧经云端处理返回，存在生成延迟；原画与生成图并非逐帧同步。转发
              FPS 不代表模型推理速度。
            </p>
            <div className="cloud-actions">
              <button
                className="cloud-start"
                onClick={() => void start()}
                disabled={
                  running ||
                  busy ||
                  !status?.configured ||
                  !source ||
                  Boolean(status?.lease_id) ||
                  Boolean(status?.pending_cleanup)
                }
              >
                开始云端生成
              </button>
              <button
                className="cloud-stop"
                onClick={() => void stop()}
                disabled={!running}
              >
                停止并回收
              </button>
              <button
                onClick={() => void record()}
                disabled={!running || frames === 0}
              >
                {recording ? "结束录制并下载" : "录制生成画面"}
              </button>
              <button onClick={() => void snapshot()} disabled={frames === 0}>
                保存快照
              </button>
            </div>
            <label className="cloud-check">
              <input
                type="checkbox"
                checked={audio}
                disabled={recording}
                onChange={(e) => setAudio(e.target.checked)}
              />
              录制时加入麦克风（录制每段最长 5 分钟，停止生成会自动下载）
            </label>
            <div className="cloud-output">
              <h3>直播输出</h3>
              <p>
                OBS 浏览器源：<code>{location.origin}/output</code>
              </p>
              <p>
                对比画面：<code>{location.origin}/output?layout=split</code>
              </p>
              <button
                onClick={() => void virtualCamera()}
                disabled={!running && !cameraRunning}
              >
                {cameraRunning ? "关闭虚拟摄像头" : "开启虚拟摄像头"}
              </button>
              <p className="cloud-muted">
                虚拟摄像头需要本机已安装 OBS Virtual
                Camera。直播时保持本页与本机服务运行；连接中断后服务端会回收临时凭据。
              </p>
            </div>
            <details>
              <summary>输入源预览 / 视频播放控制</summary>
              <video
                ref={video}
                muted
                playsInline
                loop
                controls
                className="cloud-source"
              />
            </details>
          </section>
        </div>
      </main>
    </div>
  );
}
