import { useEffect, useRef, useState } from "react";
import { invoke } from "@tauri-apps/api/core";

export interface SidecarConn {
  port: number;
  token: string;
}

export interface ConfirmRequest {
  tool_name: string;
  summary: string;
  monitor_label: string;
  abs_x?: number | null;
  abs_y?: number | null;
  preview_data_url?: string | null;
}

export interface QuickAction {
  label: string;
  key: string;
  primary: boolean;
}

export interface AgentDot {
  idx: number;
  agent: string;
  state: string;
}

export interface MerlinEvent {
  type: string;
  state?: string;
  busy?: boolean;
  active_tasks?: number;
  text?: string;
  is_error?: boolean;
  progress?: number | null;
  remaining?: number;
  idx?: number;
  agent?: string;
  running?: number;
  auto_hide_ms?: number;
  actions?: QuickAction[];
  rewrite_text?: string;
  suggested_prompt?: string;
  reminder_id?: number;
  tool_name?: string;
  summary?: string;
  monitor_label?: string;
  abs_x?: number | null;
  abs_y?: number | null;
  preview_data_url?: string | null;
}

export function useMerlinConnection() {
  const [conn, setConn] = useState<SidecarConn | null>(null);
  useEffect(() => {
    invoke<SidecarConn>("get_sidecar_info")
      .then((info) => setConn(info))
      .catch(() => setConn({ port: 47821, token: "" }));
  }, []);
  return conn;
}

export async function merlinApi<T = Record<string, unknown>>(
  conn: SidecarConn,
  path: string,
  method: "GET" | "POST" = "GET",
  body?: Record<string, unknown>
): Promise<T> {
  const res = await fetch(`http://127.0.0.1:${conn.port}${path}`, {
    method,
    headers: {
      Authorization: `Bearer ${conn.token}`,
      ...(body ? { "Content-Type": "application/json" } : {}),
    },
    ...(body ? { body: JSON.stringify(body) } : {}),
  });
  if (!res.ok) {
    throw new Error(`HTTP ${res.status}`);
  }
  return (await res.json()) as T;
}

export function useMerlinStream(conn: SidecarConn | null, onEvent: (ev: MerlinEvent) => void) {
  const handlerRef = useRef(onEvent);
  handlerRef.current = onEvent;
  const [connected, setConnected] = useState(false);

  useEffect(() => {
    if (!conn || !conn.token) return;
    let disposed = false;
    let ws: WebSocket | null = null;
    let retryTimer: number | null = null;

    const connect = () => {
      if (disposed) return;
      ws = new WebSocket(`ws://127.0.0.1:${conn.port}/ws?token=${encodeURIComponent(conn.token)}`);
      ws.onopen = () => setConnected(true);
      ws.onclose = () => {
        setConnected(false);
        if (!disposed) {
          retryTimer = window.setTimeout(connect, 1200);
        }
      };
      ws.onerror = () => ws?.close();
      ws.onmessage = (msg) => {
        try {
          const parsed = JSON.parse(String(msg.data)) as MerlinEvent;
          handlerRef.current(parsed);
        } catch {
          // ignore malformed event
        }
      };
    };

    connect();
    return () => {
      disposed = true;
      if (retryTimer !== null) clearTimeout(retryTimer);
      ws?.close();
    };
  }, [conn]);

  return { connected };
}
