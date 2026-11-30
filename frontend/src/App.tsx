import { useCallback, useEffect, useRef, useState } from "react";
import {
  Activity,
  ArrowDownToLine,
  ArrowUpRight,
  AudioLines,
  Camera,
  Check,
  ChevronDown,
  CircleHelp,
  Clapperboard,
  Cpu,
  Film,
  FolderOpen,
  Gauge,
  History,
  ImagePlus,
  Layers3,
  LoaderCircle,
  Maximize2,
  MonitorUp,
  MoreHorizontal,
  Play,
  Plus,
  Power,
  Radio,
  Save,
  ScanLine,
  Settings2,
  ShieldCheck,
  Sparkles,
  Square,
  Trash2,
  Upload,
  Video,
  WandSparkles,
  X,
} from "lucide-react";
import { api, download, friendlyError, post, socketUrl } from "./api";
import { closeFrame, clearCanvas, drawFrame, encodeInput } from "./video";
import { useOutput } from "./useOutput";
import { defaultConfig } from "./types";
import type {
  Frame,
  Layout,
  Preset,
  Profile,
  RenderConfig,
  StudioStatus,
} from "./types";

type SessionRow = {
  id: string;
  started_at: number;
  ended_at: number | null;
  profile: string;
  frames: number;
  dropped: number;
  error: string | null;
};
function duration(seconds: number) {
  const n = Math.max(0, Math.floor(seconds));
  return `${String(Math.floor(n / 3600)).padStart(2, "0")}:${String(Math.floor((n % 3600) / 60)).padStart(2, "0")}:${String(n % 60).padStart(2, "0")}`;
}

export function App() {
  const [authenticated, setAuthenticated] = useState<boolean | null>(null);
  const [password, setPassword] = useState("");
  const [status, setStatus] = useState<StudioStatus | null>(null);
  const [config, setConfig] = useState<RenderConfig>(defaultConfig);
  const configRef = useRef(config);
  configRef.current = config;
  const [presets, setPresets] = useState<Preset[]>([]);
  const [selected, setSelected] = useState("");
  const [presetName, setPresetName] = useState("我的人物");
  const [error, setError] = useState("");
  const [dismissedError, setDismissedError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [source, setSource] = useState<"camera" | "video">("camera");
  const [inputRegion, setInputRegion] = useState<"full" | "reference">("full");
  const inputRegionRef = useRef(inputRegion);
  inputRegionRef.current = inputRegion;
  const [sourceReady, setSourceReady] = useState(false);
  const [sourceName, setSourceName] = useState("未连接摄像头");
  const [devices, setDevices] = useState<MediaDeviceInfo[]>([]);
  const [deviceId, setDeviceId] = useState("");
  const [layout, setLayout] = useState<Layout>("generated");
  const layoutRef = useRef(layout);
  layoutRef.current = layout;
  const [hasFrame, setHasFrame] = useState(false);
  const [latency, setLatency] = useState(0);
  const [elapsed, setElapsed] = useState(0);
  const [recording, setRecording] = useState(false);
  const [includeMic, setIncludeMic] = useState(false);
  const [modal, setModal] = useState<"history" | "help" | "save" | null>(null);
  const [sessions, setSessions] = useState<SessionRow[]>([]);
  const video = useRef<HTMLVideoElement>(null);
  const output = useRef<HTMLCanvasElement>(null);
  const nativePreview = useRef<HTMLCanvasElement>(null);
  const capture = useRef(document.createElement("canvas"));
  const currentFrame = useRef<Frame | null>(null);
  const stream = useRef<MediaStream | null>(null);
  const videoUrl = useRef<string | null>(null);
  const liveSocket = useRef<WebSocket | null>(null);
  const captureTimer = useRef<number | null>(null);
  const ownedSession = useRef<string | null>(null);
  const seenSession = useRef<string | null>(null);
  const recorder = useRef<MediaRecorder | null>(null);
  const mic = useRef<MediaStream | null>(null);
  const videoInput = useRef<HTMLInputElement>(null);
  const imageInput = useRef<HTMLInputElement>(null);

  const receiveStatus = useCallback((value: StudioStatus) => {
    if (!value.error) setDismissedError("");
    if (!value.active && recorder.current?.state === "recording")
      recorder.current.stop();
    if (
      value.session_id &&
      value.session_id !== seenSession.current &&
      !ownedSession.current &&
      (value.config.profile as string) !== "xmax"
    ) {
      setConfig(value.config);
      setSelected("");
    }
    seenSession.current = value.session_id;
    setStatus((previous) => ({
      ...previous,
      ...value,
      virtual_camera: value.virtual_camera ?? previous?.virtual_camera,
    }));
  }, []);
  const handleFrame = useCallback((frame: Frame | null) => {
    closeFrame(currentFrame.current);
    currentFrame.current = frame;
    setHasFrame(Boolean(frame));
    if (frame && output.current) {
      drawFrame(output.current, frame, layoutRef.current);
      setLatency(Math.max(0, Math.round(Date.now() - frame.captured)));
    } else clearCanvas(output.current);
    if (frame && nativePreview.current) {
      const c = nativePreview.current;
      c.width = frame.original.width;
      c.height = frame.original.height;
      c.getContext("2d")?.drawImage(frame.original, 0, 0);
    } else clearCanvas(nativePreview.current);
  }, []);
  const { connected, metrics, warning } = useOutput(
    authenticated === true,
    handleFrame,
    receiveStatus,
  );
  const active = status?.active ?? false;
  const nativePublisher =
    active && status?.publisher_connected && !ownedSession.current;
  const loading = status?.engine.status === "loading";
  const matchingEngine =
    status?.engine.status === "ready" &&
    status.engine.profile === config.profile &&
    status.engine.pose_control === config.pose_control;
  const displayedMetrics = metrics ?? status?.metrics;
  const modelVram = active
    ? (displayedMetrics?.vram_allocated_mb ?? status?.engine.vram_allocated_mb)
    : status?.engine.vram_allocated_mb;
  const serverError = status?.error !== dismissedError ? status?.error : null;

  useEffect(() => {
    void api<{ authenticated: boolean }>("/api/auth")
      .then((r) => setAuthenticated(r.authenticated))
      .catch((e) => setError(friendlyError(e)));
  }, []);
  useEffect(() => {
    if (!authenticated) return;
    let cancelled = false;
    let timer = 0;
    const poll = async () => {
      try {
        const value = await api<StudioStatus>("/api/status");
        if (!cancelled) {
          receiveStatus(value);
          setError((previous) =>
            previous === "Failed to fetch" ? "" : previous,
          );
        }
      } catch (e) {
        if (!cancelled) setError(friendlyError(e));
      }
      if (!cancelled) timer = window.setTimeout(poll, 1800);
    };
    void poll();
    void api<Preset[]>("/api/presets")
      .then((items) => {
        if (!cancelled) {
          setPresets(items);
          const initial =
            items.find((p) => p.config.profile === "motion") ?? items[0];
          if (initial && !seenSession.current) {
            setConfig(initial.config);
            setSelected(initial.id);
          }
        }
      })
      .catch((e) => setError(friendlyError(e)));
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [authenticated, receiveStatus]);
  useEffect(() => {
    const timer = setInterval(
      () =>
        setElapsed(
          status?.started_at ? Date.now() / 1000 - status.started_at : 0,
        ),
      1000,
    );
    return () => clearInterval(timer);
  }, [status?.started_at]);
  useEffect(() => {
    if (currentFrame.current && output.current)
      drawFrame(output.current, currentFrame.current, layout);
  }, [layout]);
  useEffect(
    () => () => {
      if (captureTimer.current !== null) clearInterval(captureTimer.current);
      liveSocket.current?.close();
      stream.current?.getTracks().forEach((t) => t.stop());
      mic.current?.getTracks().forEach((t) => t.stop());
      if (recorder.current?.state === "recording") recorder.current.stop();
      if (videoUrl.current) URL.revokeObjectURL(videoUrl.current);
    },
    [],
  );

  const run = async (label: string, action: () => Promise<void>) => {
    setError("");
    setNotice("");
    setBusy(label);
    try {
      await action();
    } catch (e) {
      setError(friendlyError(e));
    } finally {
      setBusy("");
    }
  };
  const patch = (value: Partial<RenderConfig>) =>
    setConfig((c) => ({ ...c, ...value }));
  const refresh = async () =>
    receiveStatus(await api<StudioStatus>("/api/status"));
  const refreshPresets = async () =>
    setPresets(await api<Preset[]>("/api/presets"));
  const stopRecording = () => {
    if (recorder.current?.state === "recording") recorder.current.stop();
  };
  const stop = async () => {
    if (captureTimer.current !== null) clearInterval(captureTimer.current);
    captureTimer.current = null;
    ownedSession.current = null;
    stopRecording();
    await post("/api/sessions/stop");
    liveSocket.current?.close();
    liveSocket.current = null;
    clearCanvas(output.current);
    setHasFrame(false);
    await refresh();
  };
  const disconnectSource = () => {
    stream.current?.getTracks().forEach((t) => t.stop());
    stream.current = null;
    if (videoUrl.current) {
      URL.revokeObjectURL(videoUrl.current);
      videoUrl.current = null;
    }
    if (video.current) {
      video.current.pause();
      video.current.srcObject = null;
      video.current.removeAttribute("src");
      video.current.load();
    }
    setSourceReady(false);
  };
  const openCamera = async (id?: string) => {
    if (active) throw new Error("请先停止生成，再切换输入源");
    const next = await navigator.mediaDevices.getUserMedia({
      video: {
        deviceId: id ? { exact: id } : undefined,
        width: { ideal: 1280 },
        height: { ideal: 720 },
        frameRate: { ideal: 30 },
      },
      audio: false,
    });
    disconnectSource();
    stream.current = next;
    setSource("camera");
    setInputRegion("full");
    if (video.current) {
      video.current.srcObject = next;
      await video.current.play();
    }
    const list = (await navigator.mediaDevices.enumerateDevices()).filter(
      (d) => d.kind === "videoinput",
    );
    setDevices(list);
    const track = next.getVideoTracks()[0];
    setDeviceId(track.getSettings().deviceId ?? "");
    setSourceName(track.label || "摄像头");
    setSourceReady(true);
  };
  const openVideo = async (file: File) => {
    if (active) throw new Error("请先停止生成，再切换输入源");
    disconnectSource();
    setSource("video");
    setInputRegion(
      file.name === "cf0cddd8b660f44639749c9c88047768.mp4"
        ? "reference"
        : "full",
    );
    videoUrl.current = URL.createObjectURL(file);
    if (video.current) {
      video.current.src = videoUrl.current;
      await video.current.play();
    }
    setSourceName(file.name);
    setSourceReady(true);
  };
  const loadEngine = () =>
    run("加载引擎", async () => {
      await post("/api/engine/load", {
        profile: config.profile,
        pose_control: config.pose_control,
      });
      await refresh();
    });
  const start = () =>
    run("开始生成", async () => {
      if (!sourceReady || !video.current)
        throw new Error("请先连接摄像头或选择视频文件");
      if (!matchingEngine) throw new Error("请先加载当前选择的本地引擎");
      const { id } = await post<{ id: string }>("/api/sessions", config);
      ownedSession.current = id;
      let socket: WebSocket;
      try {
        socket = new WebSocket(socketUrl(`/api/live/${id}`));
        liveSocket.current = socket;
        await new Promise<void>((resolve, reject) => {
          const timeout = setTimeout(() => {
            socket.close();
            reject(new Error("采集连接超时"));
          }, 10000);
          socket.onopen = () => {
            clearTimeout(timeout);
            resolve();
          };
          socket.onerror = () => {
            clearTimeout(timeout);
            reject(new Error("无法连接采集服务"));
          };
          socket.onclose = () => {
            clearTimeout(timeout);
            reject(new Error("采集连接被拒绝"));
          };
        });
      } catch (e) {
        ownedSession.current = null;
        await post("/api/sessions/stop");
        throw e;
      }
      let sequence = 0;
      let encoding = false;
      socket.onclose = () => {
        if (captureTimer.current !== null) clearInterval(captureTimer.current);
        captureTimer.current = null;
        if (ownedSession.current === id) {
          ownedSession.current = null;
          stopRecording();
          setError("采集连接已断开，生成已停止。请检查状态后重新开始。");
          void refresh();
        }
      };
      let nextCaptureAt = 0;
      let lastVideoTime = -1;
      const tick = async () => {
        if (
          encoding ||
          !video.current ||
          socket.readyState !== WebSocket.OPEN ||
          socket.bufferedAmount > 256 * 1024
        )
          return;
        const cfg = configRef.current;
        const now = performance.now();
        if (
          now + 1 < nextCaptureAt ||
          video.current.currentTime === lastVideoTime ||
          video.current.paused ||
          video.current.ended
        )
          return;
        nextCaptureAt = Math.max(nextCaptureAt + 1000 / cfg.input_fps, now);
        lastVideoTime = video.current.currentTime;
        encoding = true;
        try {
          const packet = await encodeInput(
            video.current,
            capture.current,
            sequence++,
            cfg.width,
            cfg.height,
            inputRegionRef.current,
          );
          if (
            packet &&
            socket.readyState === WebSocket.OPEN &&
            ownedSession.current === id
          )
            socket.send(packet);
        } catch (e) {
          setError(friendlyError(e));
          socket.close();
        } finally {
          encoding = false;
        }
      };
      captureTimer.current = window.setInterval(() => void tick(), 8);
      void tick();
      await refresh();
    });
  const apply = async (next = config) => {
    if (
      recording &&
      (next.width !== config.width || next.height !== config.height)
    ) {
      throw new Error("请先结束录制，再切换输出尺寸不同的人物");
    }
    await api("/api/session/config", {
      method: "PUT",
      body: JSON.stringify(next),
    });
    setNotice("人物设置已应用，等待新画面");
    await refresh();
  };
  const selectPreset = (preset: Preset) =>
    run("切换人物", async () => {
      if (
        active &&
        (preset.config.profile !== config.profile ||
          preset.config.pose_control !== config.pose_control)
      )
        throw new Error("该人物使用不同引擎，请先停止生成后切换");
      setSelected(preset.id);
      setConfig(preset.config);
      setPresetName(preset.name);
      if (active) await apply(preset.config);
    });
  const switchProfile = (profile: Profile) => {
    if (active || loading) return;
    patch({
      profile,
      reference_id: profile === "turbo" ? null : config.reference_id,
      pose_control: false,
      preserve_background: false,
      input_fps: profile === "motion" ? 30 : config.input_fps,
      motion_mode: "avd",
      temporal_attention: false,
      steps: profile === "turbo" ? 2 : 4,
    });
    setSelected("");
  };
  const uploadReference = (file: File) =>
    run("上传参考图", async () => {
      if (active && config.profile === "turbo")
        throw new Error("请先停止极速模式，再上传参考人物");
      const form = new FormData();
      form.append("file", file);
      const value = await api<{ id: string }>("/api/references", {
        method: "POST",
        body: form,
      });
      patch({
        profile: config.profile === "motion" ? "motion" : "character",
        steps: Math.max(4, config.steps),
        reference_id: value.id,
      });
      setSelected("");
      setNotice("参考图已保存在本机。加载所选引擎后开始生成。");
    });
  const savePreset = () =>
    run("保存预设", async () => {
      const item = await post<Preset>("/api/presets", {
        name: presetName.trim(),
        color: "#c7e8c6",
        config,
      });
      await refreshPresets();
      setSelected(item.id);
      setModal(null);
      setNotice("人物预设已保存");
    });
  const takeSnapshot = () =>
    run("保存截图", async () => {
      const value = await post<{ url: string }>("/api/snapshot");
      download(value.url, `映身-${Date.now()}.jpg`);
      setNotice("截图已保存到项目 data/snapshots，并已发起下载");
    });
  const record = () =>
    run("开始录制", async () => {
      if (!output.current || !hasFrame) throw new Error("请先生成画面");
      const resultStream = output.current.captureStream(30);
      if (includeMic) {
        mic.current = await navigator.mediaDevices.getUserMedia({
          audio: true,
        });
        mic.current
          .getAudioTracks()
          .forEach((track) => resultStream.addTrack(track));
      }
      const mimeType = [
        "video/webm;codecs=vp9,opus",
        "video/webm;codecs=vp8,opus",
        "video/webm",
      ].find((type) => MediaRecorder.isTypeSupported(type));
      if (!mimeType) {
        mic.current?.getTracks().forEach((t) => t.stop());
        throw new Error("当前浏览器不支持 WebM 录制，请使用 Chrome 或 Edge");
      }
      const chunks: BlobPart[] = [];
      const rec = new MediaRecorder(resultStream, {
        mimeType,
        videoBitsPerSecond: 6_000_000,
      });
      recorder.current = rec;
      let bytes = 0;
      rec.ondataavailable = (event) => {
        if (event.data.size) {
          chunks.push(event.data);
          bytes += event.data.size;
          if (bytes > 512 * 1024 * 1024 && rec.state === "recording") {
            rec.stop();
            setNotice("录制达到 512MB，已自动保存；可继续开启下一段录制");
          }
        }
      };
      rec.onerror = () => {
        setError("录制失败，请检查浏览器和可用内存");
        if (rec.state === "recording") rec.stop();
      };
      rec.onstop = () => {
        setRecording(false);
        mic.current?.getTracks().forEach((t) => t.stop());
        mic.current = null;
        resultStream.getVideoTracks().forEach((t) => t.stop());
        if (chunks.length) {
          const url = URL.createObjectURL(new Blob(chunks, { type: mimeType }));
          download(url, `映身录制-${Date.now()}.webm`);
          setTimeout(() => URL.revokeObjectURL(url), 60000);
        }
      };
      rec.start(1000);
      setRecording(true);
    });
  const openOutput = () =>
    window.open(`/output?layout=${layout}`, "_blank", "noopener,noreferrer");
  const copyOutput = () =>
    run("复制输出地址", async () => {
      await navigator.clipboard.writeText(
        `${location.origin}/output?layout=${layout}`,
      );
      setNotice("OBS 浏览器源地址已复制");
    });
  const showHistory = () =>
    run("加载记录", async () => {
      setSessions(await api<SessionRow[]>("/api/sessions"));
      setModal("history");
    });

  if (authenticated === null)
    return (
      <div className="auth-screen">
        <LoaderCircle className="spin" />
        <p>{error || "正在连接本地工作室…"}</p>
      </div>
    );
  if (!authenticated)
    return (
      <div className="auth-screen">
        <div className="login-card">
          <div className="brand-mark">
            <ScanLine />
          </div>
          <h1>进入映身工作室</h1>
          <p>输入部署时设置的访问口令</p>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void run("登录", async () => {
                await post("/api/login", { token: password });
                setAuthenticated(true);
              });
            }}
          >
            <input
              type="password"
              autoComplete="current-password"
              placeholder="访问口令"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
            <button className="primary" disabled={!!busy}>
              进入工作室 <ArrowUpRight size={16} />
            </button>
          </form>
          {error && <p className="error-text">{error}</p>}
        </div>
      </div>
    );

  return (
    <div className="studio-shell">
      <header className="topbar">
        <div className="brand">
          <div className="brand-mark">
            <ScanLine size={23} />
          </div>
          <span>
            映身 <small>LIVE STUDIO</small>
          </span>
          <span className="version">LOCAL</span>
        </div>
        <nav>
          <button onClick={() => { location.href = "/xmax"; }}>XMAX 云端</button>
          <button className="nav-active">
            <Layers3 size={16} />
            实时工作室
          </button>
          <button onClick={() => void showHistory()}>
            <History size={16} />
            运行记录
          </button>
          <button onClick={() => setModal("help")}>
            <CircleHelp size={16} />
            使用指南
          </button>
        </nav>
        <div className="hardware">
          <span className={`status-dot ${connected ? "green" : ""}`} />
          <span>
            {status?.engine.gpu?.replace("NVIDIA GeForce ", "") ||
              "本地 GPU 工作站"}
          </span>
          <ShieldCheck size={16} />
        </div>
      </header>
      <div className="workspace-title">
        <div>
          <span className="eyebrow">YOUR CAMERA. ANOTHER POSSIBILITY.</span>
          <h1>
            让另一个你，实时登场<span>.</span>
          </h1>
        </div>
        <div className="privacy-note">
          <ShieldCheck size={16} />
          <span>
            本地推理<span className="separator">/</span>无按时长生成费用
          </span>
        </div>
      </div>
      <main className="workspace-grid">
        <aside className="panel characters-panel">
          <div className="panel-heading">
            <h2>
              <Layers3 size={16} />
              人物库
            </h2>
            <span>{presets.length.toString().padStart(2, "0")}</span>
          </div>
          <p className="panel-caption">选择一个形象，或创建你的人物</p>
          <div className="character-list">
            {presets.map((preset, index) => (
              <button
                key={preset.id}
                className={`character-card ${selected === preset.id ? "selected" : ""}`}
                onClick={() => void selectPreset(preset)}
                disabled={!!busy}
                style={{ "--card-accent": preset.color } as React.CSSProperties}
              >
                <div className="character-art">
                  {preset.config.reference_id ? (
                    <img
                      src={`/media/references/${preset.config.reference_id}.jpg`}
                      alt={preset.name}
                    />
                  ) : (
                    <>
                      <div
                        className={`abstract-portrait portrait-${index % 4}`}
                      >
                        <span />
                        <i />
                      </div>
                      <span className="preset-number">0{index + 1}</span>
                    </>
                  )}
                </div>
                <div className="character-info">
                  <div>
                    <strong>{preset.name}</strong>
                    <small>
                      {preset.config.reference_id ? "参考人物" : "提示词形象"} ·{" "}
                      {preset.config.profile === "turbo"
                        ? "极速"
                        : preset.config.profile === "motion"
                          ? "动作"
                          : "人物"}
                    </small>
                  </div>
                  <span className="select-check">
                    {selected === preset.id ? (
                      <Check size={13} />
                    ) : (
                      <ArrowUpRight size={14} />
                    )}
                  </span>
                </div>
              </button>
            ))}
          </div>
          <button
            className="add-character"
            onClick={() => {
              setSelected("");
              setPresetName("我的人物");
              setModal("save");
            }}
          >
            <Plus size={17} />
            保存为新人物
          </button>
          <div className="library-footnote">
            <span className="tiny-square" />
            预设保存在本机，重启后仍可使用
          </div>
        </aside>

        <section className="center-column">
          <div className="panel stage-panel">
            <div className="stage-heading">
              <div className="panel-heading">
                <h2>
                  <Clapperboard size={16} />
                  实时预览
                </h2>
                <span className={`live-tag ${active ? "on" : ""}`}>
                  <span />
                  {active ? "生成中" : "待机"}
                </span>
              </div>
              <div className="stage-actions">
                <button
                  className="icon-button"
                  title="截图"
                  aria-label="保存截图"
                  disabled={!hasFrame}
                  onClick={() => void takeSnapshot()}
                >
                  <Camera size={16} />
                </button>
                <button
                  className="icon-button"
                  title="打开独立输出"
                  aria-label="打开独立输出"
                  onClick={openOutput}
                >
                  <Maximize2 size={16} />
                </button>
              </div>
            </div>
            <div className="stage-body">
              <div className="stage-grid" />
              <div className="video-layout">
                <div className="generated-view">
                  <canvas
                    ref={output}
                    width="384"
                    height="512"
                    aria-label="AI 生成画面"
                    className={hasFrame ? "visible" : ""}
                  />
                  {!hasFrame && (
                    <div className="empty-stage">
                      <div className={`orb ${loading ? "orb-loading" : ""}`}>
                        <ScanLine size={40} />
                      </div>
                      <h3>
                        {loading
                          ? "正在准备你的本地引擎"
                          : active
                            ? "正在生成第一帧"
                            : "每一次登场，都可以不同"}
                      </h3>
                      <p>
                        {loading
                          ? status?.engine.stage
                          : active
                            ? "首次推理可能需要一些时间"
                            : "连接输入源，选择形象，开启实时变身"}
                      </p>
                      <div className="stage-chips">
                        <span>
                          <Cpu size={12} />
                          本地 GPU
                        </span>
                        <span>
                          <WandSparkles size={12} />
                          AI 人物重绘
                        </span>
                      </div>
                    </div>
                  )}
                  <div className="frame-corner corner-tl" />
                  <div className="frame-corner corner-tr" />
                  <div className="frame-corner corner-bl" />
                  <div className="frame-corner corner-br" />
                  {hasFrame && (
                    <div className="render-badge">
                      <span />
                      AI OUTPUT
                    </div>
                  )}
                </div>
                <div
                  className={`source-view ${!sourceReady ? "source-empty" : ""}`}
                >
                  <video
                    ref={video}
                    autoPlay
                    playsInline
                    muted
                    loop
                    onError={() => {
                      if (videoUrl.current) {
                        setSourceReady(false);
                        setError(
                          "无法播放此视频，请使用浏览器支持的 H.264 MP4 或 WebM",
                        );
                      }
                    }}
                  />
                  {!sourceReady && !hasFrame && (
                    <div className="source-placeholder">
                      <Video size={22} />
                      <span>原始输入</span>
                    </div>
                  )}
                  <canvas
                    ref={nativePreview}
                    className="native-preview"
                    style={{
                      display: !sourceReady && hasFrame ? "block" : "none",
                    }}
                  />
                  <span className="source-label">
                    <span />
                    ORIGINAL
                  </span>
                </div>
              </div>
              <div className="stage-bottom-label">
                <span>PREVIEW CANVAS</span>
                <span>
                  {config.width} × {config.height}
                  {layout === "split" ? " · 上下对照输出" : " · 纯生成输出"}
                </span>
              </div>
            </div>
            <div className="transport">
              <div className="timer">
                <span className={active ? "timer-dot on" : "timer-dot"} />
                <span>{duration(elapsed)}</span>
              </div>
              <div className="transport-center">
                {active ? (
                  <button
                    className="stop-button"
                    onClick={() => void run("停止生成", stop)}
                    disabled={!!busy}
                  >
                    <Square size={14} fill="currentColor" />
                    停止生成
                  </button>
                ) : (
                  <button
                    className="primary start-button"
                    onClick={() => void start()}
                    disabled={!!busy || !sourceReady || !matchingEngine}
                  >
                    <Play size={15} fill="currentColor" />
                    开始生成
                  </button>
                )}
              </div>
              <button
                className={`record-button ${recording ? "recording" : ""}`}
                disabled={!hasFrame && !recording}
                onClick={() => (recording ? stopRecording() : void record())}
              >
                <span />
                {recording ? "结束录制" : "录制"}
              </button>
            </div>
          </div>
          <div className="stats-strip">
            <div>
              <Gauge size={18} />
              <span>
                生成帧率
                <strong>
                  {active && displayedMetrics?.fps
                    ? displayedMetrics.fps.toFixed(1)
                    : "—"}{" "}
                  <small>FPS</small>
                </strong>
              </span>
            </div>
            <div>
              <Activity size={18} />
              <span>
                端到端延迟
                <strong>
                  {hasFrame ? latency : "—"} <small>ms</small>
                </strong>
              </span>
            </div>
            <div>
              <Cpu size={18} />
              <span>
                模型显存
                <strong>
                  {modelVram === undefined
                    ? "—"
                    : (modelVram / 1024).toFixed(1)}{" "}
                  <small>GB</small>
                </strong>
              </span>
            </div>
            <div>
              <Film size={18} />
              <span>
                已生成
                <strong>
                  {displayedMetrics?.frames ?? 0} <small>帧</small>
                </strong>
              </span>
            </div>
          </div>
          <div className="workflow-note">
            <span className="note-icon">
              <ShieldCheck size={16} />
            </span>
            <p>
              你的画面，只在你的电脑里。
              <span>首次加载需要联网下载模型，生成时不调用云端服务。</span>
            </p>
            <span className="local-pill">ON DEVICE</span>
          </div>
          {(error || serverError || warning || notice) && (
            <div
              className={`feedback ${error || serverError ? "error" : warning ? "warning" : ""}`}
              role="status"
            >
              <span>{error || serverError || warning || notice}</span>
              <button
                aria-label="关闭提示"
                onClick={() => {
                  setError("");
                  setNotice("");
                  setDismissedError(status?.error ?? "");
                }}
              >
                <X size={14} />
              </button>
            </div>
          )}
        </section>

        <aside className="panel controls-panel">
          <div className="panel-heading">
            <h2>
              <Settings2 size={16} />
              工作室设置
            </h2>
            <MoreHorizontal size={17} />
          </div>
          <div className="control-scroll">
            <section className="control-section">
              <h3>
                <span>01</span>输入源
                <Video size={14} />
              </h3>
              <div className="segmented">
                <button
                  className={source === "camera" ? "active" : ""}
                  disabled={active}
                  onClick={() => {
                    if (!active) {
                      disconnectSource();
                      setSource("camera");
                      setSourceName("未连接摄像头");
                    }
                  }}
                >
                  <Camera size={14} />
                  摄像头
                </button>
                <button
                  className={source === "video" ? "active" : ""}
                  disabled={active}
                  onClick={() => {
                    if (!active) {
                      disconnectSource();
                      setSource("video");
                      setSourceName("未选择视频");
                    }
                  }}
                >
                  <Film size={14} />
                  视频文件
                </button>
              </div>
              {source === "camera" ? (
                <>
                  <button
                    className="select-source"
                    disabled={active || !!busy}
                    onClick={() =>
                      void run("连接摄像头", () => openCamera(deviceId))
                    }
                  >
                    <Camera size={15} />
                    <span>{nativePublisher ? "原生采集输入" : sourceName}</span>
                    <ChevronDown size={14} />
                  </button>
                  {devices.length > 1 && (
                    <select
                      aria-label="选择摄像头"
                      value={deviceId}
                      disabled={active}
                      onChange={(e) => {
                        setDeviceId(e.target.value);
                        void run("切换摄像头", () =>
                          openCamera(e.target.value),
                        );
                      }}
                    >
                      {devices.map((d) => (
                        <option key={d.deviceId} value={d.deviceId}>
                          {d.label}
                        </option>
                      ))}
                    </select>
                  )}
                </>
              ) : (
                <button
                  className="select-source"
                  disabled={active}
                  onClick={() => videoInput.current?.click()}
                >
                  <FolderOpen size={15} />
                  <span>{nativePublisher ? "原生采集输入" : sourceName}</span>
                  <Upload size={14} />
                </button>
              )}
              <input
                hidden
                ref={videoInput}
                type="file"
                accept="video/mp4,video/webm,video/quicktime"
                onChange={(e) => {
                  const f = e.target.files?.[0];
                  if (f) void run("打开视频", () => openVideo(f));
                  e.target.value = "";
                }}
              />
              {source === "video" && (
                <label className="field-label">
                  采集区域
                  <select
                    value={inputRegion}
                    disabled={active}
                    onChange={(e) =>
                      setInputRegion(e.target.value as "full" | "reference")
                    }
                  >
                    <option value="full">完整视频画面</option>
                    <option value="reference">参考录屏：下方真人区域</option>
                  </select>
                </label>
              )}
              <div className="field-status">
                <span
                  className={`status-dot ${sourceReady || nativePublisher ? "green" : ""}`}
                />
                {nativePublisher
                  ? "原生采集已连接"
                  : sourceReady
                    ? "输入源已连接"
                    : "点击上方按钮连接输入源"}
              </div>
            </section>
            <section className="control-section">
              <h3>
                <span>02</span>生成引擎
                <Cpu size={14} />
              </h3>
              <div className="engine-options">
                <button
                  className={config.profile === "turbo" ? "chosen" : ""}
                  disabled={active || loading}
                  onClick={() => switchProfile("turbo")}
                >
                  <Sparkles size={17} />
                  <div>
                    <strong>极速重绘</strong>
                    <small>提示词驱动 · 更低显存</small>
                  </div>
                  <span className="radio-check" />
                </button>
                <button
                  className={config.profile === "character" ? "chosen" : ""}
                  disabled={active || loading}
                  onClick={() => switchProfile("character")}
                >
                  <ScanLine size={17} />
                  <div>
                    <strong>参考人物</strong>
                    <small>图片驱动 · 更高算力需求</small>
                  </div>
                  <span className="radio-check" />
                </button>
                <button
                  className={config.profile === "motion" ? "chosen" : ""}
                  disabled={active || loading}
                  onClick={() => switchProfile("motion")}
                >
                  <Activity size={17} />
                  <div>
                    <strong>人物动作驱动</strong>
                    <small>固定参考人物 · 本地动作合成</small>
                  </div>
                  <span className="radio-check" />
                </button>
              </div>
              {(config.profile === "character" ||
                config.profile === "motion") && (
                <>
                  <button
                    className="reference-upload"
                    onClick={() => imageInput.current?.click()}
                    disabled={!!busy}
                  >
                    {config.reference_id ? (
                      <>
                        <img
                          src={`/media/references/${config.reference_id}.jpg`}
                          alt="参考人物"
                        />
                        <span>
                          更换参考人物<small>图片保存在本机</small>
                        </span>
                      </>
                    ) : (
                      <>
                        <ImagePlus size={21} />
                        <span>
                          上传人物参考图
                          <small>JPEG / PNG / WebP，最大 10MB</small>
                        </span>
                      </>
                    )}
                  </button>
                  {config.profile === "character" && (
                    <label className="switch-row">
                      <span>
                        姿态约束<small>跟随全身动作，增加显存占用</small>
                      </span>
                      <input
                        type="checkbox"
                        checked={config.pose_control}
                        disabled={active || loading}
                        onChange={(e) =>
                          patch({
                            pose_control: e.target.checked,
                            steps: e.target.checked ? 4 : config.steps,
                          })
                        }
                      />
                    </label>
                  )}
                </>
              )}
              <input
                hidden
                ref={imageInput}
                type="file"
                accept="image/jpeg,image/png,image/webp"
                onChange={(e) => {
                  const f = e.target.files?.[0];
                  if (f) void uploadReference(f);
                  e.target.value = "";
                }}
              />
              <button
                className={`engine-load ${matchingEngine ? "ready" : ""}`}
                onClick={() => void loadEngine()}
                disabled={active || loading || !!busy}
              >
                {loading ? (
                  <LoaderCircle size={14} className="spin" />
                ) : matchingEngine ? (
                  <Check size={14} />
                ) : (
                  <Power size={14} />
                )}
                {loading
                  ? "正在加载模型…"
                  : matchingEngine
                    ? "引擎已就绪"
                    : "加载本地引擎"}
              </button>
              {loading && (
                <p className="engine-stage">{status?.engine.stage}</p>
              )}
              {status?.engine.error && (
                <p className="error-text engine-stage">{status.engine.error}</p>
              )}
            </section>
            <section className="control-section">
              <h3>
                <span>03</span>人物与画面
                <WandSparkles size={14} />
              </h3>
              {config.profile === "motion" && (
                <>
                  <p className="muted-note">
                    用真人动作驱动参考图中的人物和服装。参考图建议正面、手臂自然放下，身体在输入画面中保持相近大小。快速转身和手部遮挡仍可能失真。
                  </p>
                  <label className="field-label">
                    动作映射
                    <select
                      value={config.motion_mode ?? "avd"}
                      onChange={(e) =>
                        patch({
                          motion_mode: e.target.value as "avd" | "relative",
                        })
                      }
                    >
                      <option value="avd">自适应动作</option>
                      <option value="relative">相对动作 · 开始时校准</option>
                    </select>
                  </label>
                </>
              )}
              {config.profile !== "motion" && (
                <>
                  <label className="field-label" htmlFor="prompt">
                    人物描述<span>英文描述效果更稳定</span>
                  </label>
                  <textarea
                    id="prompt"
                    rows={4}
                    maxLength={1800}
                    value={config.prompt}
                    onChange={(e) => {
                      patch({ prompt: e.target.value });
                      setSelected("");
                    }}
                  />
                </>
              )}
              <div className="two-fields">
                <label>
                  生成尺寸
                  <select
                    value={`${config.width}x${config.height}`}
                    disabled={recording}
                    onChange={(e) => {
                      const [width, height] = e.target.value
                        .split("x")
                        .map(Number);
                      patch({ width, height });
                    }}
                  >
                    <option value="256x384">256 × 384 · 轻量</option>
                    <option value="384x512">384 × 512 · 均衡</option>
                    <option value="512x512">512 × 512 · 方形</option>
                    <option value="512x768">
                      512 × 768 ·{" "}
                      {config.profile === "motion" ? "放大输出" : "清晰"}
                    </option>
                  </select>
                </label>
                {config.profile !== "motion" && (
                  <label>
                    推理步数
                    <select
                      value={config.steps}
                      onChange={(e) => patch({ steps: Number(e.target.value) })}
                    >
                      {(config.profile === "turbo"
                        ? [2, 3, 4]
                        : [2, 4, 6, 8]
                      ).map((n) => (
                        <option value={n} key={n}>
                          {n} 步
                        </option>
                      ))}
                    </select>
                  </label>
                )}
              </div>
              {config.profile !== "motion" && (
                <>
                  <label className="range-label">
                    重绘强度<span>{Math.round(config.strength * 100)}%</span>
                    <input
                      type="range"
                      min="0.5"
                      max="1"
                      step="0.05"
                      value={config.strength}
                      onChange={(e) =>
                        patch({ strength: Number(e.target.value) })
                      }
                    />
                  </label>
                  {config.reference_id && (
                    <label className="range-label">
                      参考人物权重
                      <span>{Math.round(config.reference_scale * 100)}%</span>
                      <input
                        type="range"
                        min="0"
                        max="1"
                        step="0.05"
                        value={config.reference_scale}
                        onChange={(e) =>
                          patch({ reference_scale: Number(e.target.value) })
                        }
                      />
                    </label>
                  )}
                  <label className="switch-row">
                    <span>
                      保留原始背景<small>检测人体后合成背景</small>
                    </span>
                    <input
                      type="checkbox"
                      checked={config.preserve_background}
                      onChange={(e) =>
                        patch({ preserve_background: e.target.checked })
                      }
                    />
                  </label>
                </>
              )}
              <div className="inline-buttons">
                <button
                  onClick={() => {
                    setPresetName(
                      presets.find((p) => p.id === selected)?.name ??
                        "我的人物",
                    );
                    setModal("save");
                  }}
                >
                  <Save size={13} />
                  保存人物
                </button>
                <button
                  className="apply-button"
                  disabled={!active || !!busy}
                  onClick={() => void run("应用设置", () => apply())}
                >
                  <Check size={13} />
                  应用设置
                </button>
              </div>
              <details>
                <summary>
                  更多画面设置
                  <ChevronDown size={12} />
                </summary>
                {config.profile !== "motion" && (
                  <label className="switch-row">
                    <span>
                      跨帧特征约束
                      <small>复用首帧和上一帧特征，实验性选项</small>
                    </span>
                    <input
                      type="checkbox"
                      checked={config.temporal_attention ?? false}
                      onChange={(e) =>
                        patch({ temporal_attention: e.target.checked })
                      }
                    />
                  </label>
                )}
                <label className="field-label">
                  采集上限
                  <select
                    value={config.input_fps}
                    onChange={(e) =>
                      patch({ input_fps: Number(e.target.value) })
                    }
                  >
                    {[12, 15, 20, 24, 30].map((n) => (
                      <option key={n} value={n}>
                        {n} FPS
                      </option>
                    ))}
                  </select>
                </label>
                {config.profile !== "motion" && (
                  <>
                    <label className="range-label">
                      时序平滑
                      <span>{Math.round(config.temporal_blend * 100)}%</span>
                      <input
                        type="range"
                        min="0"
                        max="0.35"
                        step="0.01"
                        value={config.temporal_blend}
                        onChange={(e) =>
                          patch({ temporal_blend: Number(e.target.value) })
                        }
                      />
                    </label>
                    <label className="field-label">
                      固定随机种子
                      <input
                        type="number"
                        min="0"
                        max="2147483647"
                        value={config.seed}
                        onChange={(e) =>
                          patch({ seed: Math.max(0, Number(e.target.value)) })
                        }
                      />
                    </label>
                  </>
                )}
                <p className="muted-note">
                  显示的是实际生成帧率。
                  {config.profile === "motion" && (
                    <>
                      动作模型内部推理尺寸为{" "}
                      {config.width === 256 ? "256 × 256" : "384 × 384"}
                      ；输出尺寸会缩放。
                    </>
                  )}
                </p>
              </details>
            </section>
            <section className="control-section output-settings">
              <h3>
                <span>04</span>直播输出
                <MonitorUp size={14} />
              </h3>
              <div className="segmented">
                <button
                  className={layout === "generated" ? "active" : ""}
                  disabled={recording}
                  onClick={() => setLayout("generated")}
                >
                  纯生成画面
                </button>
                <button
                  className={layout === "split" ? "active" : ""}
                  disabled={recording}
                  onClick={() => setLayout("split")}
                >
                  上下对照
                </button>
              </div>
              <button className="output-link" onClick={openOutput}>
                <MonitorUp size={15} />
                打开独立输出
                <ArrowUpRight size={15} />
              </button>
              <button
                className="output-link secondary-link"
                onClick={() => void copyOutput()}
              >
                <Layers3 size={14} />
                复制 OBS 浏览器源地址
                <ArrowDownToLine size={14} />
              </button>
              <button
                className="output-link secondary-link"
                disabled={
                  !active && status?.virtual_camera?.status !== "running"
                }
                onClick={() =>
                  void run("虚拟摄像头", async () => {
                    await post(
                      `/api/virtual-camera/${status?.virtual_camera?.status === "running" ? "stop" : "start"}`,
                    );
                    await refresh();
                  })
                }
              >
                <Radio size={14} />
                {status?.virtual_camera?.status === "running"
                  ? "关闭虚拟摄像头"
                  : "开启 OBS 虚拟摄像头"}
                <ArrowUpRight size={14} />
              </button>
              {status?.virtual_camera?.error && (
                <p className="error-text engine-stage">
                  {status.virtual_camera.error}
                </p>
              )}
              <label className="checkbox-row">
                <input
                  type="checkbox"
                  checked={includeMic}
                  disabled={recording}
                  onChange={(e) => setIncludeMic(e.target.checked)}
                />
                <AudioLines size={13} />
                录制时包含麦克风
              </label>
              <p className="muted-note">
                OBS 浏览器源只输出画面，直播声音请在 OBS 中单独选择麦克风。
              </p>
            </section>
          </div>
        </aside>
      </main>
      <footer className="footer">
        <span>
          <span className={`status-dot ${connected ? "green" : ""}`} />
          {connected ? "工作室已连接" : "正在连接"}
          <i />
          队列深度 ≤ 1
          <span className="footer-drop">
            已丢弃过时输入 {displayedMetrics?.dropped ?? 0} 帧 · 未生成有效画面{" "}
            {displayedMetrics?.rejected ?? 0} 帧
          </span>
        </span>
        <span>
          映身 LIVE STUDIO
          <span className="footer-version">v0.2.0 · 本地工作站</span>
        </span>
      </footer>
      {modal && (
        <div className="modal-backdrop" onClick={() => setModal(null)}>
          <div
            className={`modal ${modal === "history" ? "history-modal" : ""}`}
            role="dialog"
            aria-modal="true"
            aria-label={
              modal === "save"
                ? "保存人物预设"
                : modal === "history"
                  ? "运行记录"
                  : "使用指南"
            }
            onClick={(e) => e.stopPropagation()}
          >
            <button
              className="modal-close icon-button"
              aria-label="关闭"
              onClick={() => setModal(null)}
            >
              <X size={18} />
            </button>
            {modal === "save" ? (
              <>
                <span className="eyebrow">YOUR CHARACTER LIBRARY</span>
                <h2>保存这一次灵感</h2>
                <p>将当前引擎、参考图和画面参数保存为新人物。</p>
                <label className="field-label">
                  人物名称
                  <input
                    autoFocus
                    maxLength={60}
                    value={presetName}
                    onChange={(e) => setPresetName(e.target.value)}
                  />
                </label>
                <button
                  className="primary"
                  disabled={!presetName.trim() || !!busy}
                  onClick={() => void savePreset()}
                >
                  <Save size={15} />
                  保存人物
                </button>
                {selected && (
                  <button
                    className="delete-preset"
                    onClick={() =>
                      void run("删除人物", async () => {
                        await api(`/api/presets/${selected}`, {
                          method: "DELETE",
                        });
                        setSelected("");
                        await refreshPresets();
                        setModal(null);
                      })
                    }
                  >
                    <Trash2 size={13} />
                    删除选中预设
                  </button>
                )}
              </>
            ) : modal === "history" ? (
              <>
                <span className="eyebrow">SESSION HISTORY</span>
                <h2>运行记录</h2>
                <p>仅记录运行时间和统计数据，不自动保存原始视频。</p>
                {sessions.length ? (
                  <div className="history-table">
                    <table>
                      <thead>
                        <tr>
                          <th>开始时间</th>
                          <th>引擎</th>
                          <th>时长</th>
                          <th>生成帧数</th>
                          <th>状态</th>
                        </tr>
                      </thead>
                      <tbody>
                        {sessions.map((s) => (
                          <tr key={s.id}>
                            <td>
                              {new Date(s.started_at * 1000).toLocaleString(
                                "zh-CN",
                              )}
                            </td>
                            <td>
                              {s.profile === "turbo"
                                ? "极速"
                                : s.profile === "motion"
                                  ? "动作"
                                  : "人物"}
                            </td>
                            <td>
                              {duration(
                                (s.ended_at ?? Date.now() / 1000) -
                                  s.started_at,
                              )}
                            </td>
                            <td>{s.frames}</td>
                            <td title={s.error ?? ""}>
                              {s.ended_at
                                ? s.error
                                  ? "中断"
                                  : "完成"
                                : "运行中"}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <div className="empty-history">
                    <History size={30} />
                    <p>还没有运行记录</p>
                  </div>
                )}
              </>
            ) : (
              <>
                <span className="eyebrow">A QUICK START</span>
                <h2>从镜头到另一个你</h2>
                <ol className="help-steps">
                  <li>
                    <strong>连接摄像头或视频</strong>
                    <p>
                      选择视频文件可以先测试效果，无需打开摄像头。仅支持浏览器能播放的视频编码。
                    </p>
                  </li>
                  <li>
                    <strong>选择引擎并加载</strong>
                    <p>
                      极速模式用文字改变外观；人物模式用参考图片约束形象，可开启姿态控制。首次下载需要数
                      GB 空间。
                    </p>
                  </li>
                  <li>
                    <strong>开始生成，调整人物</strong>
                    <p>
                      点击“应用设置”使修改生效。切换人物库预设会直接应用。8GB
                      显存建议先从 256×384 或 384×512 开始。
                    </p>
                  </li>
                  <li>
                    <strong>将画面送到直播软件</strong>
                    <p>
                      在 OBS
                      添加浏览器源，粘贴输出地址；上下对照模式的高度是生成高度的两倍。麦克风在
                      OBS 中单独添加。也可安装 OBS 虚拟摄像头驱动后直接输出。
                    </p>
                  </li>
                </ol>
                <div className="help-note">
                  生成速度和人物还原度取决于显卡与模型。人物重绘可能出现脸部漂移、手部变形和闪烁；正式开播前请先完成目标场景的连续测试。
                </div>
                <button className="primary" onClick={() => setModal(null)}>
                  开始使用 <ArrowUpRight size={15} />
                </button>
              </>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
