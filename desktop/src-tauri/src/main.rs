#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use rand::{distributions::Alphanumeric, Rng};
use serde::Serialize;
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use tauri::{
    menu::{Menu, MenuItem},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
    AppHandle, Manager, PhysicalPosition, PhysicalSize, State, WebviewUrl, WebviewWindowBuilder,
};
use tauri_plugin_global_shortcut::{GlobalShortcutExt, ShortcutState};

#[cfg(windows)]
use std::os::windows::process::CommandExt;

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;
const SIDECAR_PORT: u16 = 47821;

#[derive(Clone, Serialize)]
struct SidecarInfo {
    port: u16,
    token: String,
}

struct AppState {
    port: u16,
    token: String,
    sidecar: Arc<Mutex<Option<Child>>>,
}

#[cfg(windows)]
fn enable_per_monitor_dpi_v2() {
    use windows::Win32::UI::HiDpi::{SetProcessDpiAwarenessContext, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2};
    unsafe {
        let _ = SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
    }
}

#[cfg(windows)]
fn apply_exclude_from_capture(win: &tauri::WebviewWindow) {
    use windows::Win32::Foundation::HWND;
    use windows::Win32::UI::WindowsAndMessaging::{SetWindowDisplayAffinity, WDA_EXCLUDEFROMCAPTURE};
    if let Ok(hwnd) = win.hwnd() {
        unsafe {
            let _ = SetWindowDisplayAffinity(HWND(hwnd.0), WDA_EXCLUDEFROMCAPTURE);
        }
    }
}

#[cfg(not(windows))]
fn apply_exclude_from_capture(_win: &tauri::WebviewWindow) {}

fn find_repo_root() -> PathBuf {
    let mut cur = std::env::current_exe().unwrap_or_else(|_| PathBuf::from("."));
    for _ in 0..8 {
        if cur.join("src").join("api_server.py").exists() {
            return cur;
        }
        if !cur.pop() {
            break;
        }
    }
    std::env::current_dir().unwrap_or_else(|_| PathBuf::from("."))
}

fn spawn_python_sidecar(port: u16, token: &str) -> Option<Child> {
    let root = find_repo_root();
    let venv_py = root.join(".venv").join("Scripts").join("python.exe");
    let exe = if venv_py.exists() {
        venv_py
    } else {
        PathBuf::from("python")
    };

    let mut cmd = Command::new(exe);
    cmd.args([
        "-m",
        "src.api_server",
        "--host",
        "127.0.0.1",
        "--port",
        &port.to_string(),
        "--token",
        token,
    ])
    .current_dir(&root)
    .env("MERLIN_API_TOKEN", token)
    .stdout(Stdio::null())
    .stderr(Stdio::null());

    #[cfg(windows)]
    cmd.creation_flags(CREATE_NO_WINDOW);

    cmd.spawn().ok()
}

fn kill_sidecar(state: &AppState) {
    if let Ok(mut guard) = state.sidecar.lock() {
        if let Some(mut child) = guard.take() {
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}

fn center_top_window(app: &AppHandle, label: &str, y_offset: i32) {
    if let Some(win) = app.get_webview_window(label) {
        if let Ok(Some(mon)) = win.primary_monitor() {
            let mpos = mon.position();
            let msize = mon.size();
            if let Ok(wsize) = win.outer_size() {
                let x = mpos.x + ((msize.width as i32 - wsize.width as i32) / 2);
                let y = mpos.y + y_offset;
                let _ = win.set_position(PhysicalPosition::new(x, y));
            }
        }
        apply_exclude_from_capture(&win);
    }
}

fn open_or_focus_control_center(app: &AppHandle) {
    if let Some(existing) = app.get_webview_window("control") {
        let _ = existing.show();
        let _ = existing.set_focus();
        return;
    }
    let built = WebviewWindowBuilder::new(
        app,
        "control",
        WebviewUrl::App("index.html?view=control".into()),
    )
    .title("MerlinDesk — Control Center")
    .inner_size(980.0, 680.0)
    .min_inner_size(820.0, 560.0)
    .center()
    .build();

    if let Ok(win) = built {
        apply_exclude_from_capture(&win);
    }
}

#[tauri::command]
fn get_sidecar_info(state: State<'_, AppState>) -> SidecarInfo {
    SidecarInfo {
        port: state.port,
        token: state.token.clone(),
    }
}

#[tauri::command]
fn resize_notch(app: AppHandle, expanded: bool) {
    if let Some(win) = app.get_webview_window("notch") {
        let target_w = if expanded { 460 } else { 150 };
        let target_h = if expanded { 60 } else { 38 };
        let _ = win.set_size(PhysicalSize::new(target_w, target_h));
        center_top_window(&app, "notch", 0);
    }
}

#[tauri::command]
fn set_bubble_visible(app: AppHandle, visible: bool) {
    if let Some(win) = app.get_webview_window("bubble") {
        if visible {
            center_top_window(&app, "bubble", 46);
            let _ = win.show();
        } else {
            let _ = win.hide();
        }
    }
}

#[tauri::command]
fn open_control_center(app: AppHandle) {
    open_or_focus_control_center(&app);
}

fn post_sidecar_action(port: u16, token: &str, path: &str, body_json: &str) {
    let url = format!("http://127.0.0.1:{}{}", port, path);
    let auth = format!("Authorization: Bearer {}", token);
    let body = body_json.to_string();
    std::thread::spawn(move || {
        let mut cmd = Command::new("curl.exe");
        cmd.args(["-s", "-X", "POST", "-H", &auth, "-H", "Content-Type: application/json", "-d", &body, &url])
            .stdout(Stdio::null())
            .stderr(Stdio::null());
        #[cfg(windows)]
        cmd.creation_flags(CREATE_NO_WINDOW);
        let _ = cmd.spawn();
    });
}

fn main() {
    #[cfg(windows)]
    enable_per_monitor_dpi_v2();

    let token: String = rand::thread_rng()
        .sample_iter(&Alphanumeric)
        .take(36)
        .map(char::from)
        .collect();

    let child = spawn_python_sidecar(SIDECAR_PORT, &token);
    let state = AppState {
        port: SIDECAR_PORT,
        token: token.clone(),
        sidecar: Arc::new(Mutex::new(child)),
    };

    let app = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _argv, _cwd| {
            open_or_focus_control_center(app);
        }))
        .plugin(tauri_plugin_global_shortcut::Builder::new().build())
        .manage(state)
        .invoke_handler(tauri::generate_handler![
            get_sidecar_info,
            resize_notch,
            set_bubble_visible,
            open_control_center
        ])
        .setup(move |app| {
            let handle = app.handle().clone();
            center_top_window(&handle, "notch", 0);
            center_top_window(&handle, "bubble", 46);

            // System Tray
            let open_item = MenuItem::with_id(app, "open_control", "Pengaturan...", true, None::<&str>)?;
            let proact_item = MenuItem::with_id(app, "test_proactive", "Tes Sapaan Proaktif", true, None::<&str>)?;
            let quit_item = MenuItem::with_id(app, "quit", "Keluar", true, None::<&str>)?;
            let menu = Menu::with_items(app, &[&open_item, &proact_item, &quit_item])?;

            let st_port = SIDECAR_PORT;
            let st_tok = token.clone();
            TrayIconBuilder::new()
                .menu(&menu)
                .tooltip("MerlinDesk v2.0")
                .icon(app.default_window_icon().cloned().unwrap())
                .on_menu_event(move |app, ev| match ev.id.as_ref() {
                    "open_control" => open_or_focus_control_center(app),
                    "test_proactive" => post_sidecar_action(st_port, &st_tok, "/api/proactive/test", "{}"),
                    "quit" => {
                        let st: State<'_, AppState> = app.state();
                        kill_sidecar(&st);
                        app.exit(0);
                    }
                    _ => {}
                })
                .on_tray_icon_event(|tray, ev| {
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        ..
                    } = ev
                    {
                        open_or_focus_control_center(tray.app_handle());
                    }
                })
                .build(app)?;

            // Global Hotkeys (Ctrl+Alt+Esc, Ctrl+Alt+R, Ctrl+Alt+X, Ctrl+Alt+W)
            let p_hk = SIDECAR_PORT;
            let t_hk = token.clone();
            let shortcuts = [
                ("Ctrl+Alt+Escape", "/api/stop", "{}"),
                ("Ctrl+Alt+X", "/api/selection", "{\"mode\":\"understand\"}"),
                ("Ctrl+Alt+W", "/api/selection", "{\"mode\":\"rewrite\"}"),
            ];
            for (combo, path, body) in shortcuts {
                let p_c = p_hk;
                let t_c = t_hk.clone();
                let path_s = path.to_string();
                let body_s = body.to_string();
                let _ = app.global_shortcut().on_shortcut(combo, move |_app, _sc, ev| {
                    if ev.state == ShortcutState::Pressed {
                        post_sidecar_action(p_c, &t_c, &path_s, &body_s);
                    }
                });
            }
            let _ = app.global_shortcut().on_shortcut("Ctrl+Alt+R", |app, _sc, ev| {
                if ev.state == ShortcutState::Pressed {
                    let st: State<'_, AppState> = app.state();
                    kill_sidecar(&st);
                    app.restart();
                }
            });

            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("Failed to build MerlinDesk v2.0 Tauri app");

    app.run(|handle, event| {
        if let tauri::RunEvent::Exit = event {
            let st: State<'_, AppState> = handle.state();
            kill_sidecar(&st);
        }
    });
}
