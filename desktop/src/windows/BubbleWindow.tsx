import React, { useEffect, useRef, useState } from "react";
import { motion, AnimatePresence } from "framer-motion";
import { X, Check } from "lucide-react";
import { invoke } from "@tauri-apps/api/core";
import {
  AgentDot,
  ConfirmRequest,
  merlinApi,
  QuickAction,
  useMerlinConnection,
  useMerlinStream,
} from "../hooks/useMerlinStream";

function renderSafeMarkdown(raw: string): React.ReactNode[] {
  return raw.split("\n").map((line, li) => {
    const bulletMatch = line.match(/^\s*[-*]\s+(.+)$/);
    const content = bulletMatch ? `• ${bulletMatch[1]}` : line;
    const parts = content.split(/(\*\*[^*]+\*\*|`[^`]+`|\*[^*]+\*)/g);
    return (
      <div key={li} className="leading-[1.45]">
        {parts.map((part, pi) => {
          if (part.startsWith("**") && part.endsWith("**")) {
            return (
              <strong key={pi} className="font-semibold text-white">
                {part.slice(2, -2)}
              </strong>
            );
          }
          if (part.startsWith("`") && part.endsWith("`")) {
            return (
              <code key={pi} className="px-1.5 py-0.5 rounded bg-white/[0.09] font-mono text-[12px] text-ice3">
                {part.slice(1, -1)}
              </code>
            );
          }
          if (part.startsWith("*") && part.endsWith("*")) {
            return (
              <em key={pi} className="italic text-[#DCEBFA]">
                {part.slice(1, -1)}
              </em>
            );
          }
          return <React.Fragment key={pi}>{part}</React.Fragment>;
        })}
      </div>
    );
  });
}

export function BubbleWindow() {
  const conn = useMerlinConnection();
  const [visible, setVisible] = useState(false);
  const [text, setText] = useState("");
  const [isError, setIsError] = useState(false);
  const [confirm, setConfirm] = useState<ConfirmRequest | null>(null);
  const [actions, setActions] = useState<QuickAction[]>([]);
  const [actionMeta, setActionMeta] = useState<{ rewrite_text?: string; suggested_prompt?: string; reminder_id?: number }>({});
  const [dots, setDots] = useState<AgentDot[]>([]);
  const hideTimer = useRef<number | null>(null);
  const hovering = useRef(false);

  const scheduleHide = (ms = 8000) => {
    if (hideTimer.current) clearTimeout(hideTimer.current);
    hideTimer.current = window.setTimeout(() => {
      if (!hovering.current && !confirm) {
        setVisible(false);
        invoke("set_bubble_visible", { visible: false }).catch(() => {});
      }
    }, ms);
  };

  const showBubble = (autoHideMs?: number) => {
    setVisible(true);
    invoke("set_bubble_visible", { visible: true }).catch(() => {});
    if (autoHideMs) scheduleHide(autoHideMs);
    else if (hideTimer.current) clearTimeout(hideTimer.current);
  };

  useMerlinStream(conn, (ev) => {
    if (ev.type === "bubble_ack" || ev.type === "bubble_progress") {
      if (ev.text?.trim()) {
        setText(ev.text);
        setIsError(false);
        setConfirm(null);
        setActions([]);
        showBubble();
      }
    } else if (ev.type === "bubble_final") {
      if (ev.text?.trim()) {
        setText(ev.text);
        setIsError(!!ev.is_error);
        setConfirm(null);
        setActions([]);
        showBubble(ev.auto_hide_ms ?? 8000);
      }
    } else if (ev.type === "bubble_actions") {
      setText(ev.text || "");
      setIsError(false);
      setConfirm(null);
      setActions(ev.actions || []);
      setActionMeta({
        rewrite_text: ev.rewrite_text,
        suggested_prompt: ev.suggested_prompt,
        reminder_id: ev.reminder_id,
      });
      showBubble(ev.auto_hide_ms);
    } else if (ev.type === "confirm_request") {
      setConfirm({
        tool_name: ev.tool_name || "",
        summary: ev.summary || "",
        monitor_label: ev.monitor_label || "",
        abs_x: ev.abs_x,
        abs_y: ev.abs_y,
        preview_data_url: ev.preview_data_url,
      });
      showBubble();
    } else if (ev.type === "confirm_hide") {
      setConfirm(null);
    } else if (ev.type === "agent_status" && typeof ev.idx === "number") {
      setDots((prev) => {
        const next = prev.filter((d) => d.idx !== ev.idx);
        next.push({ idx: ev.idx!, agent: ev.agent || "agent", state: ev.state || "running" });
        return next.sort((a, b) => a.idx - b.idx);
      });
    }
  });

  useEffect(() => {
    if (!visible) setDots([]);
  }, [visible]);

  const sendConfirm = async (approved: boolean) => {
    if (!conn) return;
    setConfirm(null);
    await merlinApi(conn, "/api/confirm", "POST", { approved }).catch(() => {});
  };

  const sendQuickAction = async (key: string) => {
    if (!conn) return;
    setActions([]);
    await merlinApi(conn, "/api/quick-action", "POST", {
      key,
      text: actionMeta.rewrite_text || actionMeta.suggested_prompt || "",
      reminder_id: actionMeta.reminder_id ?? null,
    }).catch(() => {});
  };

  const dismiss = () => {
    setVisible(false);
    setConfirm(null);
    invoke("set_bubble_visible", { visible: false }).catch(() => {});
  };

  return (
    <div className="w-full h-full flex items-start justify-center pt-1 bg-transparent">
      <AnimatePresence>
        {visible && (
          <motion.div
            initial={{ opacity: 0, y: -8, scale: 0.96 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: -6, scale: 0.97 }}
            transition={{ type: "spring", stiffness: 380, damping: 30 }}
            onMouseEnter={() => {
              hovering.current = true;
              if (hideTimer.current) clearTimeout(hideTimer.current);
            }}
            onMouseLeave={() => {
              hovering.current = false;
              if (!confirm && actions.length === 0) scheduleHide(5000);
            }}
            className={`relative max-w-[440px] min-w-[160px] w-fit px-4 py-3 pr-8 rounded-[18px] bg-[#0B121D]/[0.94] backdrop-blur-xl text-[13.5px] text-[#F1F7FE] border ${
              isError ? "border-coral/50" : "border-white/[0.10]"
            }`}
            style={{ boxShadow: "0 14px 36px rgba(4, 9, 16, 0.55)" }}
          >
            <button
              onClick={dismiss}
              className="absolute top-2.5 right-2.5 w-5 h-5 rounded-md flex items-center justify-center text-[#7E96AE] hover:text-white hover:bg-white/10 transition-colors"
              aria-label="Close"
            >
              <X size={13} />
            </button>

            {text && <div className="break-words">{renderSafeMarkdown(text)}</div>}

            {dots.length > 0 && (
              <div className="flex items-center gap-1.5 mt-2">
                {dots.map((d) => (
                  <span
                    key={d.idx}
                    title={`${d.agent}: ${d.state}`}
                    className={`w-4 h-4 rounded-full flex items-center justify-center ${
                      d.state === "done"
                        ? "bg-emerald-400/20 text-emerald-300"
                        : d.state === "error"
                          ? "bg-coral/20 text-coral"
                          : "bg-ice1/20 text-ice2"
                    }`}
                  >
                    {d.state === "done" ? <Check size={10} /> : d.state === "error" ? <X size={10} /> : <span className="w-1.5 h-1.5 rounded-full bg-ice2 animate-pulse" />}
                  </span>
                ))}
              </div>
            )}

            {actions.length > 0 && (
              <div className="flex items-center gap-2 mt-2.5">
                {actions.map((a) => (
                  <button
                    key={a.key}
                    onClick={() => sendQuickAction(a.key)}
                    className={`px-3 py-1 rounded-lg text-[12px] font-semibold transition-all ${
                      a.primary
                        ? "bg-gradient-to-r from-ice1 to-ice3 text-[#061320]"
                        : "bg-white/[0.06] text-[#C7DDF2] border border-white/[0.14] hover:bg-white/[0.12]"
                    }`}
                  >
                    {a.label}
                  </button>
                ))}
              </div>
            )}

            {confirm && (
              <div className="mt-2.5 p-3 rounded-xl bg-[#0F1E30]/90 border border-ice2/30 space-y-2">
                <div className="text-[12.5px] text-[#E6F4FF]">
                  {confirm.summary}
                  {confirm.abs_x != null && confirm.abs_y != null && (
                    <div className="text-[#8FB0CE] text-[11.5px] mt-0.5">
                      {confirm.monitor_label} · ({confirm.abs_x}, {confirm.abs_y})
                    </div>
                  )}
                </div>
                {confirm.preview_data_url && (
                  <img
                    src={confirm.preview_data_url}
                    alt="Target preview"
                    className="w-full max-h-36 object-contain rounded-lg border border-white/10 bg-[#080F18]"
                  />
                )}
                <div className="flex gap-2">
                  <button
                    onClick={() => sendConfirm(true)}
                    className="flex-1 py-1.5 rounded-lg text-[12.5px] font-semibold bg-gradient-to-r from-ice1 to-ice3 text-[#061320]"
                  >
                    Izinkan
                  </button>
                  <button
                    onClick={() => sendConfirm(false)}
                    className="flex-1 py-1.5 rounded-lg text-[12.5px] font-medium bg-coral/15 text-[#FFC2C7] border border-coral/40 hover:bg-coral hover:text-[#1A090B]"
                  >
                    Tolak
                  </button>
                </div>
              </div>
            )}
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
