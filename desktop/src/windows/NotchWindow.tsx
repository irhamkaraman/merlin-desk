import React, { useRef, useState } from "react";
import { motion, AnimatePresence } from "framer-motion";
import { ArrowUp, Square } from "lucide-react";
import { invoke } from "@tauri-apps/api/core";
import { merlinApi, useMerlinConnection, useMerlinStream } from "../hooks/useMerlinStream";

export function NotchWindow() {
  const conn = useMerlinConnection();
  const [expanded, setExpanded] = useState(false);
  const [prompt, setPrompt] = useState("");
  const [orbState, setOrbState] = useState("idle");
  const [busy, setBusy] = useState(false);
  const [timerProgress, setTimerProgress] = useState<number | null>(null);
  const collapseRef = useRef<number | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  useMerlinStream(conn, (ev) => {
    if (ev.type === "hello" || ev.type === "orb_state") {
      if (ev.state) setOrbState(ev.state);
      if (typeof ev.busy === "boolean") setBusy(ev.busy);
    } else if (ev.type === "timer_update") {
      setTimerProgress(ev.progress ?? null);
    }
  });

  const handleEnter = () => {
    if (collapseRef.current) clearTimeout(collapseRef.current);
    setExpanded(true);
    invoke("resize_notch", { expanded: true }).catch(() => {});
    setTimeout(() => inputRef.current?.focus(), 60);
  };

  const handleLeave = () => {
    if (busy || prompt.trim()) return;
    collapseRef.current = window.setTimeout(() => {
      setExpanded(false);
      invoke("resize_notch", { expanded: false }).catch(() => {});
    }, 450);
  };

  const handleSubmit = async (e?: React.FormEvent) => {
    e?.preventDefault();
    if (!conn) return;
    if (busy) {
      await merlinApi(conn, "/api/stop", "POST").catch(() => {});
      return;
    }
    const text = prompt.trim();
    if (!text) return;
    setPrompt("");
    await merlinApi(conn, "/api/prompt", "POST", { prompt: text, agent_mode: true }).catch(() => {});
  };

  const orbSrc = orbState === "working" || orbState === "thinking" ? "/orb/orb_working.webp" : "/orb/orb_idle.webp";
  const ringStyle =
    timerProgress !== null
      ? { boxShadow: `0 0 0 1.5px rgba(56,189,248,${0.3 + timerProgress * 0.6})` }
      : undefined;

  return (
    <div
      className="w-full h-full flex items-start justify-center bg-transparent"
      onMouseEnter={handleEnter}
      onMouseLeave={handleLeave}
      onContextMenu={(e) => {
        e.preventDefault();
        invoke("open_control_center").catch(() => {});
      }}
    >
      <motion.form
        onSubmit={handleSubmit}
        animate={{
          width: expanded ? 436 : busy ? 120 : 96,
          height: expanded ? 44 : 30,
          borderBottomLeftRadius: expanded ? 18 : 14,
          borderBottomRightRadius: expanded ? 18 : 14,
        }}
        transition={{ type: "spring", stiffness: 420, damping: 32, mass: 0.7 }}
        className="flex items-center gap-2.5 px-3.5 bg-[#08070A]/[0.95] border border-t-0 border-white/[0.08] overflow-hidden"
        style={{
          boxShadow:
            orbState === "error"
              ? "inset 0 -10px 24px -14px rgba(255,90,95,0.45)"
              : busy
                ? "inset 0 -10px 26px -14px rgba(56,189,248,0.42)"
                : "inset 0 -8px 18px -14px rgba(56,189,248,0.25)",
        }}
      >
        <motion.img
          src={orbSrc}
          alt="Merlin Orb"
          animate={{ scale: busy ? [0.95, 1.03, 0.95] : orbState === "proactive" ? [0.92, 1.08, 0.92] : 0.92 }}
          transition={{ duration: busy ? 1.4 : 2.2, repeat: Infinity, ease: "easeInOut" }}
          className="w-6 h-6 rounded-full shrink-0 object-cover pointer-events-none"
          style={{
            filter: orbState === "error" ? "hue-rotate(155deg) saturate(1.4)" : undefined,
            ...ringStyle,
          }}
        />

        {!expanded && busy && (
          <div className="flex items-center gap-[2.5px] h-3.5 shrink-0">
            {[0, 1, 2, 3].map((i) => (
              <motion.span
                key={i}
                className="w-[2.4px] rounded-full bg-gradient-to-b from-white via-ice2 to-ice1"
                animate={{ height: [4, 12, 5] }}
                transition={{ duration: 0.75, repeat: Infinity, delay: i * 0.12, ease: "easeInOut" }}
              />
            ))}
          </div>
        )}

        <AnimatePresence>
          {expanded && (
            <motion.input
              ref={inputRef}
              key="input"
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
              exit={{ opacity: 0 }}
              transition={{ duration: 0.14 }}
              value={prompt}
              disabled={busy}
              onChange={(e) => setPrompt(e.target.value)}
              placeholder="Tanya Merlin..."
              className="flex-1 min-w-0 bg-transparent text-[13.5px] text-[#F1F7FE] placeholder-[#7C93AA] outline-none"
            />
          )}
        </AnimatePresence>

        <AnimatePresence>
          {expanded && (
            <motion.button
              key="btn"
              type="submit"
              initial={{ opacity: 0, scale: 0.75 }}
              animate={{ opacity: 1, scale: 1 }}
              exit={{ opacity: 0, scale: 0.75 }}
              whileTap={{ scale: 0.88 }}
              transition={{ duration: 0.14 }}
              className={`w-7 h-7 rounded-full flex items-center justify-center shrink-0 transition-colors ${
                busy
                  ? "bg-coral/90 text-[#1A090B]"
                  : "bg-gradient-to-br from-ice3 via-ice2 to-ice1 text-[#061320]"
              }`}
              aria-label={busy ? "Stop" : "Send"}
            >
              {busy ? <Square size={10} fill="currentColor" /> : <ArrowUp size={15} strokeWidth={2.3} />}
            </motion.button>
          )}
        </AnimatePresence>
      </motion.form>
    </div>
  );
}
