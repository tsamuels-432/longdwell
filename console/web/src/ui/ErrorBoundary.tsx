/* A render error is shown as what it is, with a way out, instead of blanking the console.
   main.tsx wraps the whole shell; the shell wraps each page (reset when the path changes) so a failing page
   leaves the rail, the dataset switch and the status bar working. */

import { Component, type ErrorInfo, type ReactNode } from "react";
import { isChunkError } from "./lazyPage";

interface Props {
  /** What failed, for the heading: "This page", "The console". */
  what: string;
  /** When this changes (the path), a shown error is cleared and the children are tried again. */
  resetKey?: string;
  children: ReactNode;
}

interface State {
  error: Error | null;
}

export class ErrorBoundary extends Component<Props, State> {
  override state: State = { error: null };

  static getDerivedStateFromError(error: unknown): State {
    return { error: error instanceof Error ? error : new Error(String(error)) };
  }

  override componentDidUpdate(prev: Props): void {
    if (this.state.error && prev.resetKey !== this.props.resetKey) this.setState({ error: null });
  }

  override componentDidCatch(error: Error, info: ErrorInfo): void {
    // The browser console keeps the stack for whoever debugs it; nothing is sent anywhere.
    console.error(error, info.componentStack);
  }

  override render(): ReactNode {
    const { error } = this.state;
    if (!error) return this.props.children;
    const ds = new URLSearchParams(window.location.search).get("ds");
    const home = ds === "demo" || ds === "smoke" ? `/?ds=${ds}` : "/";
    const retry = () => this.setState({ error: null });
    // The page's code did not arrive: the network dropped, or the console was rebuilt under this tab.
    if (isChunkError(error)) {
      return (
        <div className="page">
          <div className="note note--strong" role="alert">
            <p className="note-title">{this.props.what} could not be loaded.</p>
            <div className="note-body">
              <p>
                {navigator.onLine === false
                  ? "This device is offline, so the page's code could not be fetched. Reconnect, then try again."
                  : "The page's code could not be fetched. Either the connection to the console dropped, or the console was updated while this tab was open. Reloading picks up the new version; nothing you did is lost."}
              </p>
              <p className="error-actions">
                <button type="button" className="btn btn--primary btn--md" onClick={() => window.location.reload()}>
                  Reload
                </button>
                <button type="button" className="btn btn--default btn--md" onClick={retry}>
                  Try again
                </button>
              </p>
            </div>
          </div>
        </div>
      );
    }
    return (
      <div className="page">
        <div className="note note--strong" role="alert">
          <p className="note-title">{this.props.what} could not be shown.</p>
          <div className="note-body">
            <p>A part of the console failed while drawing it. Nothing was written and no data was changed.</p>
            <p className="mono dim">
              {error.name}: {error.message}
            </p>
            <p className="error-actions">
              <button type="button" className="btn btn--default btn--md" onClick={retry}>
                Try again
              </button>
              <a className="btn btn--ghost btn--md" href={home}>
                Go to the overview
              </a>
              <a className="btn btn--ghost btn--md" href={window.location.href}>
                Reload this address
              </a>
            </p>
          </div>
        </div>
      </div>
    );
  }
}
