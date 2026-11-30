import { lazy, Suspense, StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { Output } from "./Output";
import "./style.css";

const XmaxStudio = lazy(() =>
  import("./XmaxStudio").then((module) => ({ default: module.XmaxStudio })),
);

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <Suspense fallback={<div style={{ padding: 40 }}>正在加载工作室…</div>}>
      {location.pathname === "/output" ? (
        <Output />
      ) : location.pathname === "/xmax" ? (
        <XmaxStudio />
      ) : (
        <App />
      )}
    </Suspense>
  </StrictMode>,
);
