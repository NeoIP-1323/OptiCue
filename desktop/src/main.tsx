import React from "react";
import ReactDOM from "react-dom/client";
import { App } from "./App";
import "./styles.css";
import { EditorWindow } from "./EditorWindow";
import { installAppearance } from "./preferences";
import "./settings.css";
import "./windowBar.css";

installAppearance();
const params = new URLSearchParams(window.location.search);

ReactDOM.createRoot(document.getElementById("root") as HTMLElement).render(
  <React.StrictMode>
    {params.get("editor") === "1" ? <EditorWindow jobId={params.get("jobId") ?? ""} /> : <App />}
  </React.StrictMode>,
);
