import React from "react";
import ReactDOM from "react-dom/client";
import "./index.css";
import { NotchWindow } from "./windows/NotchWindow";
import { BubbleWindow } from "./windows/BubbleWindow";
import { ControlCenter } from "./windows/ControlCenter";

const view = new URLSearchParams(window.location.search).get("view") || "notch";

const Root = view === "bubble" ? BubbleWindow : view === "control" ? ControlCenter : NotchWindow;

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <Root />
  </React.StrictMode>
);
