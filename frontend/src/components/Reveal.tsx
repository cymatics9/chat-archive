import type { ReactNode } from "react";
import { AnimatePresence, motion, useIsPresent, useReducedMotion } from "motion/react";

interface RevealProps {
  open: boolean;
  children: ReactNode;
  className?: string;
  inline?: boolean;
}

function RevealContent({ children, className, inline }: Omit<RevealProps, "open">) {
  const isPresent = useIsPresent();
  const hidden = { height: 0, opacity: 0, overflow: "hidden", ...(inline && { width: 0 }) };

  return (
    <motion.div
      initial={hidden}
      animate={{ height: "auto", opacity: 1, ...(inline && { width: "auto" }), transitionEnd: { overflow: "visible" } }}
      exit={hidden}
      transition={{ duration: 0.18, ease: [0.22, 1, 0.36, 1] }}
      ref={(node) => {
        if (node) node.inert = !isPresent;
      }}
      className={className}
      data-state={isPresent ? "open" : "closed"}
      aria-hidden={isPresent ? undefined : true}
    >
      {inline ? <div className="w-max">{children}</div> : children}
    </motion.div>
  );
}

export function Reveal({ open, children, className, inline }: RevealProps) {
  const reduceMotion = useReducedMotion();

  if (reduceMotion) {
    return open ? <div className={className} data-state="open">{children}</div> : null;
  }

  return (
    <AnimatePresence initial={false}>
      {open && <RevealContent className={className} inline={inline}>{children}</RevealContent>}
    </AnimatePresence>
  );
}
