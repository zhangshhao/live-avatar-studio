import {
  XmaxClient,
  XmaxConfiguration,
  XmaxEnvironment,
  RealtimeConfiguration,
  RealtimeContext,
  RealtimeVideoFormat,
  XmaxRealtimeVideoView,
} from "@xmaxai/web-sdk";

export interface CloudDriver {
  video: HTMLVideoElement;
  generate(prompt: string, referencePath?: string): Promise<void>;
  close(): Promise<void>;
}
export interface DriverOptions {
  key: string;
  model: string;
  track: MediaStreamTrack;
  width: number;
  height: number;
  container: HTMLElement;
  state: (state: string, session?: string, error?: string) => void;
  stats: (fps: number) => void;
}
export async function createDriver(
  options: DriverOptions,
): Promise<CloudDriver> {
  const client = new XmaxClient(
    new XmaxConfiguration({
      apiKey: options.key,
      environment: XmaxEnvironment.china,
    }),
  );
  const manager = client.createRealtimeManager(
    new RealtimeConfiguration({ model: options.model }),
  );
  const view = new XmaxRealtimeVideoView({
    isInteractionEnabled: false,
    fadeInDurationMs: 0,
  });
  // Explicit SDK host sizing; the visible preview uses the same canvas as OBS/recording.
  view.element.style.width = "100%";
  view.element.style.height = "100%";
  view.attach(options.container);
  try {
    await manager.setStateListener((state) => {
      const reason = state.reason;
      options.state(
        state.connectionState,
        state.sessionID,
        reason?.kind === "failure"
          ? (reason.error?.message ?? "XMAX 连接失败")
          : undefined,
      );
    });
    await manager.setDownlinkVideoStatisticsListener((stats) => {
      options.stats(stats?.renderFrameRate ?? stats?.decodeFrameRate ?? 0);
    });
    const localStream = await manager.createExternalVideoStream({
      videoTrack: options.track,
      videoFormat: new RealtimeVideoFormat({
        width: options.width,
        height: options.height,
        fps: 30,
      }),
    });
    return {
      video: view.videoElement,

      async generate(prompt, referencePath) {
        const remote = await manager.startGeneration({
          localStream,
          context: new RealtimeContext({ prompt, referencePath }),
        });
        view.track = remote.videoTrack;
      },
      async close() {
        view.detach();
        await manager.close();
      },
    };
  } catch (error) {
    view.detach();
    await manager.close().catch(() => {});
    throw error;
  }
}
