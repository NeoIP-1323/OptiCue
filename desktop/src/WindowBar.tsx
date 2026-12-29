import { useEffect, useState, type ReactNode } from "react";
import { getCurrentWindow } from "@tauri-apps/api/window";

function WindowControls() {
  const [maximized, setMaximized] = useState(false);
  useEffect(() => {
    // Windows can also change the state via dragging, double-click or Win+Arrow.
    const appWindow = getCurrentWindow();
    let disposed = false;
    let timer: number;
    const refresh = async () => {
      const value = await appWindow.isMaximized();
      if (!disposed) setMaximized(value);
    };
    const onResize = () => {
      window.clearTimeout(timer);
      timer = window.setTimeout(refresh, 60);
    };
    void refresh();
    window.addEventListener("resize", onResize);
    return () => {
      disposed = true;
      window.clearTimeout(timer);
      window.removeEventListener("resize", onResize);
    };
  }, []);

  const sizeLabel = maximized ? "Restore down" : "Maximize";
  return (
    <div className="window-controls" role="group" aria-label="Window controls">
      <button type="button" aria-label="Minimize" title="Minimize" onClick={() => void getCurrentWindow().minimize()}>
        <svg viewBox="0 0 12 12" aria-hidden="true"><path d="M1 6.5h10"/></svg>
      </button>
      <button type="button" aria-label={sizeLabel} title={sizeLabel} onClick={() => void getCurrentWindow().toggleMaximize()}>
        <svg viewBox="0 0 12 12" aria-hidden="true">
          {maximized ? <path d="M3.5 3.5v-2h7v7h-2m-7-5h7v7h-7z"/> : <rect x="1.5" y="1.5" width="9" height="9" rx=".5"/>}
        </svg>
      </button>
      <button type="button" className="window-close" aria-label="Close window" title="Close" onClick={() => void getCurrentWindow().close()}>
        <svg viewBox="0 0 12 12" aria-hidden="true"><path d="m1.5 1.5 9 9m0-9-9 9"/></svg>
      </button>
    </div>
  );
}

export function WindowBar({ className, children }: { className: string; children: ReactNode }) {
  return (
    <header className={`window-bar ${className}`} data-tauri-drag-region="deep">
      {children}
      {"__TAURI_INTERNALS__" in window && <WindowControls/>}
    </header>
  );
}
