export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  if (init?.body && !(init.body instanceof FormData))
    headers.set("Content-Type", "application/json");
  const res = await fetch(path, {
    ...init,
    headers,
    credentials: "same-origin",
  });
  if (!res.ok) {
    const value = await res.json().catch(() => ({}));
    const detail =
      typeof value.detail === "string"
        ? value.detail
        : Array.isArray(value.detail)
          ? value.detail.map((x: { msg: string }) => x.msg).join("；")
          : `请求失败 (${res.status})`;
    throw new Error(detail);
  }
  return res.json();
}
export const post = <T>(path: string, body?: unknown) =>
  api<T>(path, {
    method: "POST",
    body: body === undefined ? undefined : JSON.stringify(body),
  });
export function socketUrl(path: string) {
  return `${location.protocol === "https:" ? "wss:" : "ws:"}//${location.host}${path}`;
}
export function friendlyError(error: unknown): string {
  if (error instanceof DOMException && error.name === "NotAllowedError")
    return "摄像头权限未开启。请点击地址栏的权限按钮，允许摄像头后重试。";
  if (error instanceof DOMException && error.name === "NotFoundError")
    return "未找到摄像头，请连接摄像头或选择视频文件。";
  if (error instanceof DOMException && error.name === "NotReadableError")
    return "摄像头被其他程序占用，请关闭占用后重试。";
  return error instanceof Error ? error.message : "操作失败，请重试";
}
export function download(url: string, filename: string) {
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
}
