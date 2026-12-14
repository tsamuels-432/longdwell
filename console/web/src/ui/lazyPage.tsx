/* Loading a page's code, and recovering when that fails.

   A page's chunk can fail to load for two reasons: the network blinked, or the console was rebuilt
   while this tab was open (the old chunk's file name no longer exists). React.lazy remembers a
   failed import for ever, so the page would stay broken until a reload even after the network is
   back. `lazyPage` retries the import once, and after a failure makes a fresh lazy component, so
   going to another page and back (or "Try again") tries again. ErrorBoundary recognises the error
   and offers "Reload" as the one fix for a rebuilt console. */

import { type ComponentType, lazy } from "react";

export class ChunkLoadError extends Error {
  constructor(cause: unknown) {
    super(cause instanceof Error ? cause.message : String(cause));
    this.name = "ChunkLoadError";
  }
}

const CHUNK_MESSAGE = /dynamically imported module|Importing a module script failed|error loading dynamically imported|Failed to fetch|Loading chunk|Unable to preload CSS/i;

/** Whether an error is a failed code import (Chrome, Firefox and Safari each word it differently). */
export function isChunkError(error: unknown): boolean {
  return error instanceof ChunkLoadError || (error instanceof Error && CHUNK_MESSAGE.test(error.message));
}

const wait = (ms: number) => new Promise<void>((resolve) => window.setTimeout(resolve, ms));

export function lazyPage<P extends object>(factory: () => Promise<{ default: ComponentType<P> }>): ComponentType<P> {
  const make = () =>
    lazy(() =>
      factory()
        .catch(() => wait(400).then(factory))
        .catch((error: unknown) => {
          // the failed lazy is spent: the next render of this page gets a new one, which imports again
          current = make();
          throw new ChunkLoadError(error);
        }),
    );
  let current = make();
  function LazyPage(props: P) {
    const Page = current;
    return <Page {...props} />;
  }
  return LazyPage;
}
