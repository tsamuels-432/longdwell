import { Link } from "../lib/router";

/** The longdwell.ing wordmark ("J: the long line"): the word, then a rule that runs from the end of
    the word to the right edge of its container. Only the period takes the accent colour. */
export function Wordmark() {
  return (
    <Link to="/" className="wordmark" aria-label="longdwell.ing">
      <span className="wm-text">
        longdwell<span className="wm-dot">.</span>ing
      </span>
      <span className="wm-rule" aria-hidden="true" />
    </Link>
  );
}
