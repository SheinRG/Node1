import { History } from "lucide-react";
import { AnimatePresence, LayoutGroup, motion, MotionConfig } from "motion/react";
import { useCallback, useState } from "react";
import { startRun } from "./api/client";
import { GoalInput } from "./components/GoalInput";
import { RunHistory } from "./components/RunHistory";
import { RunView } from "./components/RunView";
import { fade } from "./lib/motion";
import { useHashRun } from "./lib/useHashRun";
import { useRun } from "./lib/useRun";

export function App() {
  const [runId, openRun] = useHashRun();
  const [goal, setGoal] = useState<string>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const run = useRun(runId, goal);

  const start = async (nextGoal: string, fault: string | null) => {
    setBusy(true);
    setError(null);
    try {
      const id = await startRun(nextGoal, fault);
      setGoal(nextGoal);
      openRun(id);
    } catch (reason) {
      setError((reason as Error).message);
      openRun(null);
    } finally {
      setBusy(false);
    }
  };

  const reset = useCallback(() => {
    setError(null);
    openRun(null);
  }, [openRun]);
  const closeHistory = useCallback(() => setHistoryOpen(false), []);

  return (
    <MotionConfig reducedMotion="user">
      <div className="backdrop" aria-hidden />
      <LayoutGroup>
        <AnimatePresence mode="popLayout" initial={false}>
          {runId ? (
            <RunView
              key="run"
              run={run}
              onNew={reset}
              onHistory={() => setHistoryOpen(true)}
              onAnswer={(answer) => void start(`${run.goal}\n\nClarification: ${answer}`, run.fault)}
            />
          ) : (
            <GoalInput
              key="landing"
              busy={busy}
              error={error}
              onRun={(text, fault) => void start(text, fault)}
            />
          )}
        </AnimatePresence>
      </LayoutGroup>
      {!runId && (
        <motion.button
          type="button"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          transition={fade}
          onClick={() => setHistoryOpen(true)}
          className="fixed top-4 right-5 flex items-center gap-2 rounded-lg px-3 py-2 text-[0.8125rem] text-zinc-500 transition-colors hover:text-zinc-200"
        >
          <History className="size-4" aria-hidden />
          History
        </motion.button>
      )}
      <RunHistory
        open={historyOpen}
        onClose={closeHistory}
        onPick={(id) => {
          setHistoryOpen(false);
          setGoal(undefined);
          openRun(id);
        }}
      />
    </MotionConfig>
  );
}
