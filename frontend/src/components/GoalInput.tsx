import { ArrowRight, ChevronRight, CircleAlert, LoaderCircle } from "lucide-react";
import { AnimatePresence, LayoutGroup, motion } from "motion/react";
import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { getFaults, getHealth } from "../api/client";
import { fade, item, list, press, softSpring, spring } from "../lib/motion";
import type { FaultInfo, Health } from "../types/events";
import { Brand } from "./Brand";
import { ExampleChips } from "./ExampleChips";
import { FaultSelector } from "./FaultSelector";

interface Props {
  busy: boolean;
  error: string | null;
  onRun: (goal: string, fault: string | null) => void;
}

/** The landing screen. */
export function GoalInput({ busy, error, onRun }: Props) {
  const [goal, setGoal] = useState("");
  const [fault, setFault] = useState<string | null>(null);
  const [advanced, setAdvanced] = useState(false);
  const [faults, setFaults] = useState<FaultInfo[]>([]);
  const [health, setHealth] = useState<Health | null>(null);
  const [offline, setOffline] = useState<string | null>(null);
  const input = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    getFaults().then(setFaults, (reason: Error) => setOffline(reason.message));
    getHealth().then(setHealth, () => undefined);
  }, []);

  const ready = goal.trim().length >= 3 && !busy;
  const run = () => ready && onRun(goal.trim(), fault);
  const pick = (example: string) => {
    setGoal(example);
    input.current?.focus();
  };
  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) run();
  };
  const problem = error ?? offline ?? describeHealth(health);

  return (
    <motion.main
      variants={list}
      initial="hidden"
      animate="show"
      exit={{ opacity: 0, transition: fade }}
      className="mx-auto flex min-h-dvh w-full max-w-2xl flex-col items-center justify-center px-5 py-16"
    >
      <Brand large />
      <motion.p variants={item} className="mt-4 max-w-lg text-center text-balance text-zinc-400">
        An agent that plans an audit of a Python repository, runs it with real tools, recovers when
        something breaks, and cites evidence for every finding.
      </motion.p>

      <LayoutGroup>
        <motion.form
          variants={item}
          layout
          transition={softSpring}
          onSubmit={(event) => {
            event.preventDefault();
            run();
          }}
          className="glass mt-10 w-full rounded-2xl p-2 shadow-2xl shadow-black/40 transition-[border-color] focus-within:border-accent/40"
        >
          <motion.div layout="position" layoutId="goal" transition={softSpring}>
            <label htmlFor="goal" className="sr-only">
              What should be audited
            </label>
            <textarea
              id="goal"
              ref={input}
              value={goal}
              rows={3}
              maxLength={2000}
              autoFocus
              onChange={(event) => setGoal(event.target.value)}
              onKeyDown={onKeyDown}
              placeholder="Audit https://github.com/owner/repo for security issues and suggest the top fixes."
              className="w-full resize-none bg-transparent px-3.5 pt-3 text-base leading-relaxed text-zinc-100 placeholder:text-zinc-600 focus:outline-none"
            />
          </motion.div>
          <motion.div layout="position" className="flex items-center justify-between gap-3 px-1.5 pb-1">
            <button
              type="button"
              aria-expanded={advanced}
              aria-controls="advanced"
              onClick={() => setAdvanced(!advanced)}
              className="flex items-center gap-1.5 rounded-md px-2 py-1.5 text-[0.8125rem] text-muted transition-colors hover:text-zinc-200"
            >
              <motion.span animate={{ rotate: advanced ? 90 : 0 }} transition={spring}>
                <ChevronRight className="size-3.5" aria-hidden />
              </motion.span>
              Advanced
              {fault && <span className="size-1.5 rounded-full bg-medium" aria-label="fault set" />}
            </button>
            <motion.button
              type="submit"
              disabled={!ready}
              whileTap={press}
              layout
              transition={spring}
              className="flex items-center gap-2 rounded-xl bg-accent px-4 py-2.5 text-sm font-semibold text-black transition-[background-color,opacity] hover:bg-emerald-300 disabled:opacity-35"
            >
              {busy ? "Starting" : "Run audit"}
              {busy ? (
                <LoaderCircle className="size-4 animate-spin" aria-hidden />
              ) : (
                <ArrowRight className="size-4" aria-hidden />
              )}
            </motion.button>
          </motion.div>
          <AnimatePresence initial={false}>
            {advanced && (
              <motion.div
                id="advanced"
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                exit={{ opacity: 0 }}
                transition={fade}
                className="px-3 pt-3 pb-3"
              >
                <FaultSelector faults={faults} value={fault} onChange={setFault} />
              </motion.div>
            )}
          </AnimatePresence>
        </motion.form>

        <motion.div layout="position" transition={softSpring} className="mt-6">
          <ExampleChips onPick={pick} />
        </motion.div>
      </LayoutGroup>

      <AnimatePresence>
        {problem && (
          <motion.p
            role="alert"
            initial={{ opacity: 0, y: 6 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0 }}
            className="mt-6 flex items-center gap-2 text-sm text-medium"
          >
            <CircleAlert className="size-4 shrink-0" aria-hidden />
            {problem}
          </motion.p>
        )}
      </AnimatePresence>
    </motion.main>
  );
}

function describeHealth(health: Health | null): string | null {
  if (!health || health.status === "ok") return null;
  if (health.error) return health.error;
  return `Not offered by the provider: ${health.unavailable_models.join(", ")}`;
}
