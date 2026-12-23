import React, { useEffect, useState } from "react";
import { motion } from "framer-motion";
import {
  Activity,
  Cpu,
  Database,
  Heart,
  RefreshCw,
  Settings,
  Shield,
  Snowflake,
  Trash2,
} from "lucide-react";
import { merlinApi, useMerlinConnection } from "../hooks/useMerlinStream";

type TabId = "general" | "api" | "soul" | "memory" | "security" | "today";

interface MonitorItem {
  index: number;
  label: string;
}

interface StateSnapshot {
  host_monitor_index: number;
  monitors: MonitorItem[];
  auto_allow_actions: boolean;
  autostart_enabled: boolean;
  enable_startup_brief: boolean;
  watcher_enabled: boolean;
  clipboard_enabled: boolean;
  focus_guard_enabled: boolean;
  proactive_enabled: boolean;
  activity_poll_seconds: number;
  focus_break_minutes: number;
  proactive_check_interval_sec: number;
  proactive_cooldown_minutes: number;
  enable_gui_actions: boolean;
  proactive_allow_vision: boolean;
  llm_base_url: string;
  llm_model: string;
  llm_api_key: string;
  reasoning_effort: string;
  max_agent_steps: number;
  shortcuts: { keys: string; desc: string }[];
}

interface TodayPayload {
  worklog_summary: string;
  reminders: { id: number; text: string; due_at: string }[];
  recent_activity: { time: string; app: string; title: string; monitor: number }[];
  audit_log: { time: string; agent: string; tool: string; decision: string; status: string; detail: string }[];
}

function Toggle({ checked, onChange }: { checked: boolean; onChange: (v: boolean) => void }) {
  return (
    <button
      type="button"
      onClick={() => onChange(!checked)}
      className={`w-11 h-6 rounded-full p-0.5 transition-colors duration-150 shrink-0 ${
        checked ? "bg-gradient-to-r from-ice1 to-ice3" : "bg-[#132235] border border-ice2/25"
      }`}
    >
      <motion.div
        layout
        transition={{ type: "spring", stiffness: 520, damping: 32 }}
        className={`w-5 h-5 rounded-full ${checked ? "bg-[#061320] ml-auto" : "bg-[#B8D3EA]"}`}
      />
    </button>
  );
}

export function ControlCenter() {
  const conn = useMerlinConnection();
  const [tab, setTab] = useState<TabId>("today");
  const [st, setSt] = useState<StateSnapshot | null>(null);
  const [soul, setSoul] = useState("");
  const [memoryMd, setMemoryMd] = useState("");
  const [today, setToday] = useState<TodayPayload | null>(null);
  const [showKey, setShowKey] = useState(false);
  const [forgetTopic, setForgetTopic] = useState("");
  const [toast, setToast] = useState<{ text: string; err?: boolean }>({ text: "" });
  const [testing, setTesting] = useState(false);

  const loadAll = async () => {
    if (!conn) return;
    const [s, sl, mm, td] = await Promise.all([
      merlinApi<StateSnapshot>(conn, "/api/state"),
      merlinApi<{ content: string }>(conn, "/api/soul"),
      merlinApi<{ content: string }>(conn, "/api/memory"),
      merlinApi<TodayPayload>(conn, "/api/today"),
    ]);
    setSt(s);
    setSoul(sl.content || "");
    setMemoryMd(mm.content || "");
    setToday(td);
  };

  useEffect(() => {
    loadAll().catch((e) => setToast({ text: String(e), err: true }));
  }, [conn]);

  const refreshToday = async () => {
    if (!conn) return;
    setToday(await merlinApi<TodayPayload>(conn, "/api/today"));
  };

  const handleSave = async () => {
    if (!conn || !st) return;
    try {
      let res: { message?: string } = {};
      if (tab === "general") res = await merlinApi(conn, "/api/general", "POST", st as unknown as Record<string, unknown>);
      else if (tab === "api") res = await merlinApi(conn, "/api/api", "POST", st as unknown as Record<string, unknown>);
      else if (tab === "security") res = await merlinApi(conn, "/api/security", "POST", st as unknown as Record<string, unknown>);
      else if (tab === "soul") res = await merlinApi(conn, "/api/soul", "POST", { content: soul });
      else if (tab === "memory") res = await merlinApi(conn, "/api/memory", "POST", { content: memoryMd });
      setToast({ text: res.message || "Tersimpan." });
    } catch (e) {
      setToast({ text: String(e), err: true });
    }
  };

  const navItems: { id: TabId; label: string; icon: React.ReactNode }[] = [
    { id: "today", label: "Today & Audit", icon: <Activity size={17} /> },
    { id: "general", label: "Umum", icon: <Settings size={17} /> },
    { id: "api", label: "API & Model", icon: <Cpu size={17} /> },
    { id: "soul", label: "SOUL.md", icon: <Heart size={17} /> },
    { id: "memory", label: "MEMORY.md", icon: <Database size={17} /> },
    { id: "security", label: "Keamanan & Pintasan", icon: <Shield size={17} /> },
  ];

  return (
    <div className="flex h-screen w-screen bg-[#08101A] text-[#F1F7FE] select-text overflow-hidden">
      {/* Sidebar */}
      <aside className="w-60 shrink-0 bg-[#0B1522] border-r border-ice2/[0.14] flex flex-col p-4 gap-5">
        <div className="flex items-center gap-3 px-2 pt-2">
          <div className="w-9 h-9 rounded-xl bg-gradient-to-br from-ice1/25 to-ice3/10 border border-ice2/30 flex items-center justify-center text-ice2">
            <Snowflake size={19} strokeWidth={1.8} />
          </div>
          <div>
            <div className="font-semibold text-[16px] tracking-tight">MerlinDesk</div>
            <div className="text-[11.5px] text-[#94B0CC]">v2.0 · Snow Edition</div>
          </div>
        </div>

        <nav className="flex-1 space-y-1">
          {navItems.map((n) => (
            <button
              key={n.id}
              onClick={() => {
                setTab(n.id);
                setToast({ text: "" });
                if (n.id === "today") refreshToday();
              }}
              className={`w-full flex items-center gap-3 px-3.5 py-2.5 rounded-xl text-[14px] font-medium transition-all ${
                tab === n.id
                  ? "bg-gradient-to-r from-ice1/25 to-ice3/5 border border-ice2/35 text-ice3"
                  : "text-[#94B0CC] border border-transparent hover:bg-ice1/10 hover:text-white"
              }`}
            >
              {n.icon}
              {n.label}
            </button>
          ))}
        </nav>

        <div className="text-[11.5px] text-[#7D99B5] px-2 pt-3 border-t border-ice2/[0.12]">
          Tauri v2 · WebView2 + Python
        </div>
      </aside>

      {/* Main Content */}
      <main className="flex-1 flex flex-col overflow-hidden">
        <div className="flex-1 overflow-y-auto snow-scroll p-8 space-y-5">
          {!st ? (
            <div className="text-[#94B0CC]">Menghubungkan ke MerlinDesk Engine...</div>
          ) : (
            <>
              {tab === "today" && (
                <>
                  <div className="flex items-center justify-between">
                    <div>
                      <h1 className="text-[22px] font-semibold tracking-tight">Today & Audit Inspector</h1>
                      <p className="text-[13.5px] text-[#94B0CC]">{today?.worklog_summary || "-"}</p>
                    </div>
                    <button
                      onClick={refreshToday}
                      className="flex items-center gap-2 px-3.5 py-2 rounded-xl bg-white/[0.06] border border-ice2/20 text-[13px] hover:bg-ice1/15"
                    >
                      <RefreshCw size={14} /> Refresh
                    </button>
                  </div>

                  {/* 2-Column Step-by-Step Timeline Inspector */}
                  <div className="grid grid-cols-2 gap-4">
                    <div className="rounded-2xl bg-[#0F1A28]/90 border border-ice2/[0.14] p-5">
                      <div className="text-[15px] font-semibold text-ice3 mb-3">Timeline Aktivitas</div>
                      <div className="space-y-2.5 max-h-64 overflow-y-auto snow-scroll pr-1">
                        {(today?.recent_activity || []).map((a, i) => (
                          <div key={i} className="flex gap-3 pb-2.5 border-b border-white/[0.06]">
                            <span className="font-mono text-[12px] text-ice2 shrink-0">{a.time}</span>
                            <div className="min-w-0">
                              <div className="text-[13.5px] font-medium truncate">
                                {a.app} <span className="text-[#7E98B3] text-[12px]">· M{a.monitor}</span>
                              </div>
                              <div className="text-[12px] text-[#94B0CC] truncate">{a.title}</div>
                            </div>
                          </div>
                        ))}
                      </div>
                    </div>

                    <div className="rounded-2xl bg-[#0F1A28]/90 border border-ice2/[0.14] p-5">
                      <div className="text-[15px] font-semibold text-ice3 mb-3">Pengingat Aktif</div>
                      {(today?.reminders || []).length === 0 ? (
                        <div className="text-[13px] text-[#94B0CC]">Tidak ada pengingat aktif.</div>
                      ) : (
                        <div className="space-y-2">
                          {today?.reminders.map((r) => (
                            <div key={r.id} className="flex gap-3 pb-2 border-b border-white/[0.06] text-[13px]">
                              <span className="font-mono text-ice2 text-[12px]">{r.due_at}</span>
                              <span>{r.text}</span>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  </div>

                  <div className="rounded-2xl bg-[#0F1A28]/90 border border-ice2/[0.14] p-5">
                    <div className="text-[15px] font-semibold text-ice3 mb-3">Audit Trail (Sentinel-scrubbed)</div>
                    <div className="overflow-x-auto">
                      <table className="w-full text-[12.5px]">
                        <thead>
                          <tr className="text-left text-ice2 border-b border-ice2/15">
                            <th className="py-2 pr-3">Waktu</th>
                            <th className="py-2 pr-3">Agent</th>
                            <th className="py-2 pr-3">Tool</th>
                            <th className="py-2 pr-3">Decision</th>
                            <th className="py-2">Detail</th>
                          </tr>
                        </thead>
                        <tbody>
                          {(today?.audit_log || []).map((a, i) => (
                            <tr key={i} className="border-b border-white/[0.05]">
                              <td className="py-2 pr-3 font-mono text-[#94B0CC]">{a.time}</td>
                              <td className="py-2 pr-3">{a.agent}</td>
                              <td className="py-2 pr-3">{a.tool}</td>
                              <td className="py-2 pr-3">
                                <span
                                  className={`px-2 py-0.5 rounded-full text-[11px] font-semibold ${
                                    a.decision === "BLOCKED" || a.status === "ERROR" || a.decision === "EMPTY"
                                      ? "bg-coral/20 text-[#FFB5BC]"
                                      : "bg-ice1/20 text-ice2"
                                  }`}
                                >
                                  {a.decision}/{a.status}
                                </span>
                              </td>
                              <td className="py-2 text-[#BDD4EA]">{a.detail}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                </>
              )}

              {tab === "general" && (
                <>
                  <h1 className="text-[22px] font-semibold">Pengaturan Umum</h1>
                  <div className="rounded-2xl bg-[#0F1A28]/90 border border-ice2/[0.14] p-6 space-y-4">
                    <div>
                      <label className="block text-[13px] text-[#94B0CC] mb-1.5">Monitor Poni</label>
                      <select
                        value={st.host_monitor_index}
                        onChange={(e) => setSt({ ...st, host_monitor_index: Number(e.target.value) })}
                        className="w-full px-3.5 py-2.5 rounded-xl bg-[#09121D] border border-ice2/20 outline-none"
                      >
                        {st.monitors.map((m) => (
                          <option key={m.index} value={m.index}>{m.label}</option>
                        ))}
                      </select>
                    </div>
                    {[
                      ["auto_allow_actions", "Auto Allow", "Eksekusi CONFIRM otomatis. Aturan BLOCKED Sentinel tetap aktif."],
                      ["autostart_enabled", "Auto-Start Windows", "Jalankan diam-diam saat login."],
                      ["enable_startup_brief", "Startup Brief", "Tampilkan ringkasan singkat saat mulai."],
                      ["watcher_enabled", "Activity Watcher", "Catat metadata jendela aktif."],
                      ["clipboard_enabled", "Clipboard Error Watcher", "Pulse sopan saat menyalin error."],
                      ["focus_guard_enabled", "Focus & Eye-Care Guard", "Pengingat istirahat berkala."],
                      ["proactive_enabled", "Proactive Companion", "Sapaan kontekstual ringan."],
                    ].map(([k, title, desc]) => (
                      <div key={k} className="flex items-center justify-between gap-4 pt-3 border-t border-white/[0.06]">
                        <div>
                          <div className="font-medium text-[14px]">{title}</div>
                          <div className="text-[12.5px] text-[#94B0CC]">{desc}</div>
                        </div>
                        <Toggle
                          checked={Boolean(st[k as keyof StateSnapshot])}
                          onChange={(v) => setSt({ ...st, [k]: v })}
                        />
                      </div>
                    ))}
                  </div>
                </>
              )}

              {tab === "api" && (
                <>
                  <h1 className="text-[22px] font-semibold">API & Model</h1>
                  <div className="rounded-2xl bg-[#0F1A28]/90 border border-ice2/[0.14] p-6 space-y-4">
                    <div>
                      <label className="block text-[13px] text-[#94B0CC] mb-1.5">LLM_BASE_URL</label>
                      <input
                        value={st.llm_base_url}
                        onChange={(e) => setSt({ ...st, llm_base_url: e.target.value })}
                        className="w-full px-3.5 py-2.5 rounded-xl bg-[#09121D] border border-ice2/20 outline-none"
                      />
                    </div>
                    <div className="grid grid-cols-2 gap-4">
                      <div>
                        <label className="block text-[13px] text-[#94B0CC] mb-1.5">LLM_MODEL</label>
                        <input
                          value={st.llm_model}
                          onChange={(e) => setSt({ ...st, llm_model: e.target.value })}
                          className="w-full px-3.5 py-2.5 rounded-xl bg-[#09121D] border border-ice2/20 outline-none"
                        />
                      </div>
                      <div>
                        <label className="block text-[13px] text-[#94B0CC] mb-1.5">REASONING_EFFORT</label>
                        <select
                          value={st.reasoning_effort}
                          onChange={(e) => setSt({ ...st, reasoning_effort: e.target.value })}
                          className="w-full px-3.5 py-2.5 rounded-xl bg-[#09121D] border border-ice2/20 outline-none"
                        >
                          <option value="minimal">minimal</option>
                          <option value="low">low</option>
                          <option value="medium">medium</option>
                          <option value="high">high</option>
                        </select>
                      </div>
                    </div>
                    <div>
                      <label className="block text-[13px] text-[#94B0CC] mb-1.5">LLM_API_KEY</label>
                      <div className="flex gap-2">
                        <input
                          type={showKey ? "text" : "password"}
                          value={st.llm_api_key}
                          onChange={(e) => setSt({ ...st, llm_api_key: e.target.value })}
                          className="flex-1 px-3.5 py-2.5 rounded-xl bg-[#09121D] border border-ice2/20 outline-none"
                        />
                        <button
                          onClick={() => setShowKey(!showKey)}
                          className="px-4 rounded-xl bg-white/[0.06] border border-ice2/20 text-[13px]"
                        >
                          {showKey ? "Sembunyi" : "Lihat"}
                        </button>
                      </div>
                    </div>
                    <button
                      disabled={testing || !conn}
                      onClick={async () => {
                        if (!conn) return;
                        setTesting(true);
                        const res = await merlinApi<{ ok: boolean; message: string }>(conn, "/api/test-api", "POST", {
                          llm_base_url: st.llm_base_url,
                          llm_model: st.llm_model,
                          llm_api_key: st.llm_api_key,
                          reasoning_effort: st.reasoning_effort,
                        });
                        setToast({ text: res.message, err: !res.ok });
                        setTesting(false);
                      }}
                      className="px-4 py-2 rounded-xl bg-ice1/15 border border-ice2/30 text-ice3 text-[13px] font-medium"
                    >
                      {testing ? "Menguji..." : "Test Koneksi API"}
                    </button>
                  </div>
                </>
              )}

              {tab === "soul" && (
                <>
                  <h1 className="text-[22px] font-semibold">SOUL.md</h1>
                  <div className="rounded-2xl bg-[#0F1A28]/90 border border-ice2/[0.14] p-5">
                    <textarea
                      value={soul}
                      onChange={(e) => setSoul(e.target.value)}
                      className="w-full h-[380px] p-4 rounded-xl bg-[#09121D] border border-ice2/20 font-mono text-[13.5px] leading-relaxed outline-none"
                    />
                  </div>
                </>
              )}

              {tab === "memory" && (
                <>
                  <h1 className="text-[22px] font-semibold">MEMORY.md</h1>
                  <div className="rounded-2xl bg-[#0F1A28]/90 border border-ice2/[0.14] p-5">
                    <textarea
                      value={memoryMd}
                      onChange={(e) => setMemoryMd(e.target.value)}
                      className="w-full h-[290px] p-4 rounded-xl bg-[#09121D] border border-ice2/20 font-mono text-[13.5px] leading-relaxed outline-none"
                    />
                  </div>
                  <div className="rounded-2xl bg-[#0F1A28]/90 border border-ice2/[0.14] p-5 flex gap-3">
                    <input
                      value={forgetTopic}
                      onChange={(e) => setForgetTopic(e.target.value)}
                      placeholder="Lupakan topik (memory_forget)..."
                      className="flex-1 px-3.5 py-2.5 rounded-xl bg-[#09121D] border border-ice2/20 outline-none"
                    />
                    <button
                      onClick={async () => {
                        if (!conn || !forgetTopic.trim()) return;
                        const res = await merlinApi<{ ok: boolean; message: string; memory_md: string }>(conn, "/api/forget", "POST", { topic: forgetTopic.trim() });
                        setMemoryMd(res.memory_md || memoryMd);
                        setForgetTopic("");
                        setToast({ text: res.message, err: !res.ok });
                      }}
                      className="flex items-center gap-2 px-4 rounded-xl bg-coral/15 border border-coral/40 text-[#FFC2C7] text-[13.5px] font-semibold hover:bg-coral hover:text-[#1A090B]"
                    >
                      <Trash2 size={15} /> Lupakan
                    </button>
                  </div>
                </>
              )}

              {tab === "security" && (
                <>
                  <h1 className="text-[22px] font-semibold">Keamanan & Pintasan</h1>
                  <div className="rounded-2xl bg-[#0F1A28]/90 border border-ice2/[0.14] p-6 space-y-4">
                    <p className="text-[13px] text-[#94B0CC]">
                      Saat Auto Allow aktif, aksi CONFIRM otomatis berjalan — tetapi aksi BLOCKED (API key, JWT, OTP, rm -rf, Format-Volume, del /s, reg delete, diskpart, shutdown) tetap diblokir Sentinel.
                    </p>
                    <div className="flex items-center justify-between pt-2 border-t border-white/[0.06]">
                      <span className="text-[14px] font-medium">Auto Allow</span>
                      <Toggle checked={st.auto_allow_actions} onChange={(v) => setSt({ ...st, auto_allow_actions: v })} />
                    </div>
                    <div className="flex items-center justify-between pt-2 border-t border-white/[0.06]">
                      <span className="text-[14px] font-medium">ENABLE_GUI_ACTIONS</span>
                      <Toggle checked={st.enable_gui_actions} onChange={(v) => setSt({ ...st, enable_gui_actions: v })} />
                    </div>
                    <div className="flex items-center justify-between pt-2 border-t border-white/[0.06]">
                      <span className="text-[14px] font-medium">PROACTIVE_ALLOW_VISION</span>
                      <Toggle checked={st.proactive_allow_vision} onChange={(v) => setSt({ ...st, proactive_allow_vision: v })} />
                    </div>
                  </div>
                  <div className="rounded-2xl bg-[#0F1A28]/90 border border-ice2/[0.14] p-6">
                    <div className="text-[15px] font-semibold text-ice3 mb-3">Pintasan Global</div>
                    <div className="space-y-2.5">
                      {st.shortcuts.map((s) => (
                        <div key={s.keys} className="flex items-center gap-4 text-[13.5px]">
                          <kbd className="px-2.5 py-1 rounded-lg bg-[#09121D] border border-ice2/25 font-mono text-[12px] text-ice3 min-w-[128px] text-center">
                            {s.keys}
                          </kbd>
                          <span className="text-[#C7DCF0]">{s.desc}</span>
                        </div>
                      ))}
                    </div>
                  </div>
                </>
              )}
            </>
          )}
        </div>

        {/* Bottom Save Bar */}
        <footer className="flex items-center justify-between px-8 py-3.5 bg-[#0B1522] border-t border-ice2/[0.14]">
          <div className={`text-[13px] ${toast.err ? "text-coral" : "text-ice2"}`}>{toast.text}</div>
          {tab !== "today" && (
            <button
              onClick={handleSave}
              className="px-5 py-2 rounded-xl bg-gradient-to-r from-ice1 to-ice3 text-[#061320] text-[13.5px] font-semibold hover:brightness-105 transition"
            >
              Simpan & Terapkan
            </button>
          )}
        </footer>
      </main>
    </div>
  );
}
