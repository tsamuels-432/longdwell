/* The console's one toast: what `flash()` (lib/keys.ts) says. "copied …", "dataset DEMO", "that run
   is in DEMO …". A snackbar at the bottom of the screen on every device: above the tab bar on a
   phone, above the status bar on the desktop frame. It was a cell in the status bar, which a phone
   drew off screen. Screen readers hear the same text from the shell's live region. */

import { useEffect, useState } from "react";
import { onFlash } from "../lib/keys";

const SHOW_MS = 2600;
const EXIT_MS = 160;

/** The current message ("" when none) and whether it is on its way out. */
export function useToast(): { message: string; leaving: boolean } {
  const [message, setMessage] = useState("");
  const [leaving, setLeaving] = useState(false);
  useEffect(() => {
    let hide = 0;
    let clear = 0;
    onFlash((text) => {
      window.clearTimeout(hide);
      window.clearTimeout(clear);
      setLeaving(false);
      setMessage(text);
      // long messages stay long enough to read
      const ms = SHOW_MS + Math.min(4000, Math.max(0, text.length - 40) * 45);
      hide = window.setTimeout(() => {
        setLeaving(true);
        clear = window.setTimeout(() => {
          setMessage("");
          setLeaving(false);
        }, EXIT_MS);
      }, ms);
    });
    return () => {
      onFlash(null);
      window.clearTimeout(hide);
      window.clearTimeout(clear);
    };
  }, []);
  return { message, leaving };
}

export function Toast({ message, leaving }: { message: string; leaving: boolean }) {
  if (!message) return null;
  return (
    // aria-hidden: the always-mounted live region in the shell announces the text
    <div className={`toast${leaving ? " is-leaving" : ""}`} aria-hidden="true" data-toast="">
      <span className="toast-text">{message}</span>
    </div>
  );
}
