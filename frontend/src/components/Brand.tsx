import { motion } from "motion/react";
import { softSpring } from "../lib/motion";

/** The wordmark. It shares a layoutId between the hero and the top bar, so it travels between them. */
export function Brand({ large = false, onClick }: { large?: boolean; onClick?: () => void }) {
  const mark = (
    <>
      <svg viewBox="0 0 24 24" className={large ? "size-9" : "size-5"} fill="none" aria-hidden>
        <path
          d="M1.5 12C5 5.8 8.4 3.2 12 3.2s7 2.6 10.5 8.8C19 18.2 15.6 20.8 12 20.8S5 18.2 1.5 12Z"
          stroke="var(--color-accent)"
          strokeWidth="1.6"
        />
        <circle cx="12" cy="12" r="3.4" fill="var(--color-accent)" />
      </svg>
      <span
        className={
          large
            ? "text-4xl font-semibold tracking-tight text-white sm:text-5xl"
            : "text-sm font-semibold tracking-tight text-white"
        }
      >
        RepoSentinel
      </span>
    </>
  );
  return (
    <motion.div layoutId="brand" layout transition={softSpring} className="w-fit">
      {onClick ? (
        <button
          type="button"
          onClick={onClick}
          aria-label="RepoSentinel, start a new audit"
          className="flex items-center gap-2 rounded-md"
        >
          {mark}
        </button>
      ) : (
        <h1 className="flex items-center gap-3">{mark}</h1>
      )}
    </motion.div>
  );
}
