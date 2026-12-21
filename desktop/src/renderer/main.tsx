import { createRoot } from "react-dom/client";
import { App } from "./App";
import { AutomationConsoleWindow } from "./automation/AutomationConsoleWindow";
import { MirrorWindow } from "./mirror/MirrorWindow";
import "./styles/tokens.css";
import "./styles/app.css";
import "./styles/automation.css";
import "./styles/mirror.css";
import "./styles/qr-tool.css";
import "./styles/automation-panel.css";

const container = document.getElementById("root");

if (!container) {
  throw new Error("缺少渲染根节点 #root");
}

/**
 * 单页复用：主窗口与自动化控制台共用同一份 dist/index.html。
 * 主进程用 loadFile(..., { query: { panel: "automation" } }) 打开控制台窗口。
 */
const params = new URLSearchParams(window.location.search);
const panel = params.get("panel") ?? window.location.hash.replace(/^#/, "");

createRoot(container).render(
  panel === "automation" ? <AutomationConsoleWindow /> : panel === "mirror" ? <MirrorWindow /> : <App />,
);