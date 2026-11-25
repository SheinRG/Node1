import { motion } from "motion/react";
import { item, lift, list, press } from "../lib/motion";

const EXAMPLES = [
  {
    label: "Full audit of a small library",
    goal: "Audit https://github.com/pallets/itsdangerous for code quality and security issues and suggest the top fixes.",
  },
  {
    label: "Dependencies only",
    goal: "Check whether the dependencies of https://github.com/psf/requests are outdated, yanked or unpinned.",
  },
  {
    label: "One folder of Django",
    goal: "Find security problems in the django/utils folder of https://github.com/django/django.",
  },
  {
    label: "A vague goal",
    goal: "Audit my project for bugs.",
  },
];

export function ExampleChips({ onPick }: { onPick: (goal: string) => void }) {
  return (
    <motion.ul
      variants={list}
      initial="hidden"
      animate="show"
      className="flex flex-wrap justify-center gap-2"
      aria-label="Example goals"
    >
      {EXAMPLES.map(({ label, goal }) => (
        <motion.li key={label} variants={item}>
          <motion.button
            type="button"
            whileHover={lift}
            whileTap={press}
            onClick={() => onPick(goal)}
            className="rounded-full border border-white/10 bg-white/[0.03] px-3.5 py-1.5 text-[0.8125rem] text-zinc-400 transition-colors hover:border-white/20 hover:text-zinc-100"
          >
            {label}
          </motion.button>
        </motion.li>
      ))}
    </motion.ul>
  );
}
