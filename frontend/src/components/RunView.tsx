import { History, Plus, Zap } from "lucide-react";
import { AnimatePresence, LayoutGroup, motion } from "motion/react";
import { lazy, Suspense, useEffect, useState } from "react";
import { fade, item, press, softSpring, spring } from "../lib/motion";
import { isLive, type RunPhase, type RunState } from "../state/runReducer";
import { Brand } from "./Brand";
import { ClarificationCard } from "./ClarificationCard";
import { PlanTimeline } from "./PlanTimeline";
import { StatsPanel } from "./StatsPanel";
import { TraceFeed } from "./TraceFeed";

// The Markdown renderer is a third of the bundle and is only needed once there is a report.
const ReportView = lazy(() =>
  import("./ReportView").then((module) => ({ default: module.ReportView })),
);

type Tab = "trace" | "report";

interface Props {
  run: RunState;
  onNew: () => void;
  onHistory: () => void;
  onAnswer: (answer: string) => void;
}

/** A run in progress, or a past one being replayed. */
export function RunView({ run, onNew, onHistory, onAnswer }: Props) {
  const [tab, setTab] = useState<Tab>("trace");

  useEffect(() => setTab("trace"), [run.runId]);
  useEffect(() => {
    if (run.reportReady) setTab("report");
  }, [run.reportReady]);

  return (
    <motion.div
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0, transition: fade }}
      className="flex min-h-dvh flex-col lg:h-dvh"
    >
      <header className="flex items-center gap-4 border-b border-white/[0.07] px-5 py-3">
        <Brand onClick={onNew} />
        <motion.p
          layoutId="goal"
          layout="position"
          transition={softSpring}
          title={run.goal}
          className="hidden min-w-0 flex-1 truncate text-sm text-zinc-400 md:block"
        >
          {run.goal}
        </motion.p>
        <div className="ml-auto flex items-center gap-2">
          {run.fault && (
            <span className="hidden items-center gap-1.5 rounded-full border border-medium/30 bg-medium/10 px-2.5 py-1 font-mono text-[0.6875rem] text-medium sm:flex">
              <Zap className="size-3" aria-hidden />
              {run.fault}
            </span>
          )}
          <PhaseChip phase={run.phase} />
          <IconButton label="Run history" onClick={onHistory} icon={<History className="size-4" />} />
          <IconButton label="New audit" onClick={onNew} icon={<Plus className="size-4" />} />
        </div>
      </header>

      <motion.div
        variants={{ hidden: {}, show: { transition: { staggerChildren: 0.06 } } }}
        initial="hidden"
        animate="show"
        className="grid min-h-0 flex-1 grid-cols-1 gap-6 px-5 py-5 lg:grid-cols-[19rem_minmax(0,1fr)_14rem]"
      >
        <motion.div variants={item} className="min-h-0 lg:overflow-y-auto lg:pr-1">
          <PlanTimeline
            steps={run.steps}
            reasoning={run.planReasoning}
            addedBecause={run.addedBecause}
            live={isLive(run.phase)}
          />
        </motion.div>

        <motion.main variants={item} className="flex min-h-0 flex-col gap-4">
          <Tabs tab={tab} onChange={setTab} reportReady={run.reportReady} />
          <AnimatePresence mode="wait" initial={false}>
            <motion.div
              key={tab}
              initial={{ opacity: 0, y: 8 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: -6 }}
              transition={fade}
              className="flex min-h-0 flex-1 flex-col"
            >
              {tab === "report" && run.runId ? (
                <div className="min-h-0 flex-1 lg:overflow-y-auto lg:pr-2">
                  <Suspense fallback={<p className="text-sm text-muted">Loading the report</p>}>
                    <ReportView runId={run.runId} />
                  </Suspense>
                </div>
              ) : (
                <TraceFeed feed={run.feed} phase={run.phase}>
                  {run.phase === "needs_clarification" && run.question && (
                    <ClarificationCard question={run.question} onAnswer={onAnswer} />
                  )}
                  {run.phase === "interrupted" && (
                    <p className="mt-4 text-sm text-medium">{run.error}</p>
                  )}
                </TraceFeed>
              )}
            </motion.div>
          </AnimatePresence>
        </motion.main>

        <motion.div variants={item} className="min-h-0 lg:overflow-y-auto">
          <StatsPanel run={run} />
        </motion.div>
      </motion.div>
    </motion.div>
  );
}

function Tabs({
  tab,
  onChange,
  reportReady,
}: {
  tab: Tab;
  onChange: (tab: Tab) => void;
  reportReady: boolean;
}) {
  return (
    <LayoutGroup id="view">
      <div role="tablist" aria-label="View" className="flex w-fit gap-1 rounded-xl bg-white/[0.04] p-1">
        {(["trace", "report"] as Tab[]).map((name) => (
          <button
            key={name}
            type="button"
            role="tab"
            aria-selected={tab === name}
            disabled={name === "report" && !reportReady}
            onClick={() => onChange(name)}
            className={`relative rounded-lg px-4 py-1.5 text-[0.8125rem] font-medium transition-colors disabled:opacity-35 ${
              tab === name ? "text-white" : "text-muted enabled:hover:text-zinc-300"
            }`}
          >
            {tab === name && (
              <motion.span
                layoutId="view-tab"
                transition={softSpring}
                className="absolute inset-0 rounded-lg bg-white/[0.08]"
              />
            )}
            <span className="relative capitalize">{name}</span>
          </button>
        ))}
      </div>
    </LayoutGroup>
  );
}

const PHASES: Record<RunPhase, { label: string; className: string }> = {
  connecting: { label: "Connecting", className: "text-zinc-400" },
  running: { label: "Running", className: "text-accent" },
  completed: { label: "Completed", className: "text-accent" },
  partial: { label: "Partial", className: "text-medium" },
  unable: { label: "Unable to audit", className: "text-medium" },
  needs_clarification: { label: "Needs an answer", className: "text-accent" },
  failed: { label: "Failed", className: "text-critical" },
  interrupted: { label: "Interrupted", className: "text-medium" },
};

function PhaseChip({ phase }: { phase: RunPhase }) {
  const { label, className } = PHASES[phase];
  return (
    <motion.span
      key={phase}
      initial={{ opacity: 0, scale: 0.9 }}
      animate={{ opacity: 1, scale: 1 }}
      transition={spring}
      role="status"
      className={`flex items-center gap-2 rounded-full border border-white/10 bg-white/[0.03] px-3 py-1 text-xs whitespace-nowrap ${className}`}
    >
      <span className={`size-1.5 rounded-full bg-current ${isLive(phase) ? "animate-pulse" : ""}`} />
      {label}
    </motion.span>
  );
}

function IconButton({
  label,
  icon,
  onClick,
}: {
  label: string;
  icon: React.ReactNode;
  onClick: () => void;
}) {
  return (
    <motion.button
      type="button"
      whileTap={press}
      onClick={onClick}
      aria-label={label}
      title={label}
      className="rounded-lg border border-white/10 p-2 text-zinc-400 transition-colors hover:border-white/20 hover:text-white"
    >
      {icon}
    </motion.button>
  );
}
