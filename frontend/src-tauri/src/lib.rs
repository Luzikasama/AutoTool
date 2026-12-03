// The desktop shell owns only the engine it spawns. Its end of the control
// pipe lives as long as the shell, so even an unexpected shell exit is visible
// to the engine. The browser edition keeps its own lifetime.
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Mutex,
};
use std::time::{Duration, Instant};

use serde::Deserialize;
use tauri::{
    menu::{Menu, MenuItem},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
    AppHandle, Manager, RunEvent, WebviewUrl, WebviewWindowBuilder, WindowEvent,
};

const ENGINE_ADDR: &str = "127.0.0.1:8765";
const VERSION: &str = env!("CARGO_PKG_VERSION");
const HEALTH_TIMEOUT: Duration = Duration::from_secs(90);
const EXIT_TIMEOUT: Duration = Duration::from_secs(9);
const TRAY: &str = "autotool-tray";

#[derive(Default)]
struct EngineHandle {
    child: Mutex<Option<Child>>,
    closing: AtomicBool,
    dirty: AtomicBool,
}

fn data_dir() -> PathBuf {
    PathBuf::from(std::env::var_os("APPDATA").unwrap_or_default()).join("AutoTool")
}

fn shell_log(msg: &str) {
    let path = std::env::var_os("AUTOTOOL_SHELL_LOG")
        .filter(|p| !p.is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(|| data_dir().join("shell.log"));
    if let Some(dir) = path.parent() {
        let _ = std::fs::create_dir_all(dir);
    }
    if let Ok(mut f) = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(path)
    {
        let secs = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_secs())
            .unwrap_or(0);
        let _ = writeln!(f, "[unix={secs}] {msg}");
    }
}

fn random_id() -> Result<String, String> {
    let mut bytes = [0_u8; 24];
    getrandom::fill(&mut bytes).map_err(|_| "无法生成引擎会话标识".to_string())?;
    Ok(bytes.iter().map(|b| format!("{b:02x}")).collect())
}

fn read_token(path: PathBuf) -> Option<String> {
    let value = std::fs::read_to_string(path).ok()?;
    let value = value.trim();
    (value.len() >= 16
        && value.len() <= 256
        && value
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || c == b'_' || c == b'-'))
    .then(|| value.to_owned())
}

#[derive(Deserialize)]
struct Health {
    status: String,
    engine: String,
    version: String,
    desktop: bool,
    instance: Option<String>,
}

fn engine_addr() -> SocketAddr {
    ENGINE_ADDR.parse().expect("loopback address")
}

/// Health is a public, bounded loopback request. Its response is read using
/// Content-Length; a truncated body or a slow listener never means "ready".
fn engine_health() -> Option<Health> {
    let mut stream = TcpStream::connect_timeout(&engine_addr(), Duration::from_millis(300)).ok()?;
    stream
        .set_read_timeout(Some(Duration::from_millis(500)))
        .ok()?;
    stream
        .set_write_timeout(Some(Duration::from_millis(500)))
        .ok()?;
    write!(
        stream,
        "GET /health HTTP/1.1\r\nHost: {ENGINE_ADDR}\r\nConnection: close\r\n\r\n"
    )
    .ok()?;
    parse_health(stream)
}

fn parse_health(stream: impl Read) -> Option<Health> {
    let mut reader = BufReader::new(stream.take(8192));
    let mut line = String::new();
    reader.read_line(&mut line).ok()?;
    if line.split_whitespace().nth(1)? != "200" {
        return None;
    }
    let mut length = None;
    loop {
        line.clear();
        if reader.read_line(&mut line).ok()? == 0 {
            return None;
        }
        if line == "\r\n" || line == "\n" {
            break;
        }
        if let Some((name, value)) = line.split_once(':') {
            if name.eq_ignore_ascii_case("content-length") {
                length = value.trim().parse::<usize>().ok();
            }
        }
    }
    let mut body = vec![0; length.filter(|n| (1..=4096).contains(n))?];
    reader.read_exact(&mut body).ok()?;
    serde_json::from_slice(&body).ok()
}

fn engine_command(app: &AppHandle) -> Result<Command, String> {
    let mut cmd = if cfg!(debug_assertions) {
        let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../engine");
        let py = root.join(".venv").join("Scripts").join("python.exe");
        if !py.is_file() {
            return Err(format!("找不到引擎解释器：{}", py.display()));
        }
        let mut command = Command::new(py);
        command
            .arg("main.py")
            .current_dir(root)
            .env("AUTOTOOL_DEV", "1");
        command
    } else {
        let dir = app
            .path()
            .resource_dir()
            .map_err(|e| e.to_string())?
            .join("engine");
        let exe = dir.join("AutoTool.exe");
        if !exe.is_file() {
            return Err(format!("找不到随包引擎：{}", exe.display()));
        }
        let mut command = Command::new(exe);
        command.current_dir(dir).env_remove("AUTOTOOL_DEV");
        command
    };
    cmd.env("AUTOTOOL_DESKTOP", "1")
        .env("AUTOTOOL_NO_BROWSER", "1")
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    Ok(cmd)
}

fn start_engine(app: &AppHandle) -> Result<String, String> {
    // A previous shell can disappear just before this process starts. Give its
    // engine time to finish cleaning up. A mismatched service is never opened.
    let mut occupied = false;
    for attempt in 0..16 {
        if TcpStream::connect_timeout(&engine_addr(), Duration::from_millis(250)).is_err() {
            occupied = false;
            break;
        }
        occupied = true;
        match engine_health() {
            Some(h) if h.engine == "autotool" && h.version != VERSION => {
                return Err(format!(
                    "端口 8765 正在运行 AutoTool {}。请退出旧实例后重试。",
                    h.version
                ));
            }
            Some(h)
                if h.engine == "autotool"
                    && h.version == VERSION
                    && h.status == "ok"
                    && !h.desktop =>
            {
                // The browser engine is an explicitly independent instance.
                if let Some(token) = read_token(data_dir().join("engine.token")) {
                    if verify_browser_token(&token) {
                        shell_log("已验证并连接独立启动的同版本引擎");
                        return Ok(token);
                    }
                }
                return Err(
                    "同版本的独立引擎已在运行，但登录信息不一致。请退出该引擎后重试。".into(),
                );
            }
            Some(h) if h.engine == "autotool" && h.version == VERSION && h.desktop => {}
            _ if attempt < 2 => {}
            _ => return Err("本机 8765 端口被其他服务占用。请释放端口后重试。".into()),
        }
        std::thread::sleep(Duration::from_millis(350));
    }
    if occupied {
        return Err("此前启动的 AutoTool 引擎仍未退出。请稍等片刻后重试。".into());
    }

    let token = random_id()?;
    let instance = random_id()?;
    let mut cmd = engine_command(app)?;
    let mut child = cmd
        .env("AUTOTOOL_TOKEN", &token)
        .env("AUTOTOOL_SHELL_SESSION", &instance)
        .spawn()
        .map_err(|e| format!("启动引擎失败：{e}"))?;
    shell_log(&format!("启动引擎，PID={}", child.id()));
    let started = Instant::now();
    while started.elapsed() < HEALTH_TIMEOUT {
        if child.try_wait().map_or(true, |status| status.is_some()) {
            break;
        }
        if engine_health().is_some_and(|h| {
            h.status == "ok"
                && h.engine == "autotool"
                && h.version == VERSION
                && h.desktop
                && h.instance.as_deref() == Some(instance.as_str())
        }) {
            *app.state::<EngineHandle>().child.lock().unwrap() = Some(child);
            shell_log(&format!("已验证引擎 /health，版本 {VERSION}"));
            return Ok(token);
        }
        std::thread::sleep(Duration::from_millis(200));
    }
    stop_engine(child);
    Err("随包引擎未能启动。详见 %APPDATA%\\AutoTool\\engine.log。".into())
}

fn verify_browser_token(token: &str) -> bool {
    let Ok(mut stream) = TcpStream::connect_timeout(&engine_addr(), Duration::from_millis(300))
    else {
        return false;
    };
    let timeout = Some(Duration::from_millis(500));
    if stream.set_read_timeout(timeout).is_err() || stream.set_write_timeout(timeout).is_err() {
        return false;
    }
    if write!(stream, "GET /config/diagnostics HTTP/1.1\r\nHost: {ENGINE_ADDR}\r\nAuthorization: Bearer {token}\r\nConnection: close\r\n\r\n").is_err() {
        return false;
    }
    let mut line = String::new();
    BufReader::new(stream.take(1024))
        .read_line(&mut line)
        .is_ok()
        && line.split_whitespace().nth(1) == Some("200")
}

fn stop_engine(mut child: Child) {
    drop(child.stdin.take()); // EOF requests graceful shutdown over the private pipe.
    let started = Instant::now();
    loop {
        match child.try_wait() {
            Ok(Some(status)) => {
                shell_log(&format!("引擎已退出 (PID {}，{status})", child.id()));
                return;
            }
            Ok(None) if started.elapsed() < EXIT_TIMEOUT => {
                std::thread::sleep(Duration::from_millis(80))
            }
            _ => break,
        }
    }
    shell_log(&format!(
        "引擎清理等待超时，结束本次启动的进程 (PID {})",
        child.id()
    ));
    if let Err(e) = child.kill() {
        shell_log(&format!("结束引擎失败：{e}"));
    } else if let Err(e) = child.wait() {
        shell_log(&format!("确认引擎退出失败：{e}"));
    }
}

fn show_main(app: &AppHandle) {
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.show();
        let _ = win.unminimize();
        let _ = win.set_focus();
    }
}

fn should_hide(app: &AppHandle) -> bool {
    app.tray_by_id(TRAY).is_some()
        && std::fs::read_to_string(data_dir().join("config.json"))
            .ok()
            .and_then(|text| serde_json::from_str::<serde_json::Value>(&text).ok())
            .and_then(|config| config["close_action"].as_str().map(|v| v != "exit"))
            .unwrap_or(true)
}

fn desktop_error(title: &str, message: &str) {
    #[cfg(windows)]
    {
        use windows_sys::Win32::UI::WindowsAndMessaging::{MessageBoxW, MB_ICONERROR, MB_OK};
        let wide = |s: &str| {
            s.encode_utf16()
                .chain(std::iter::once(0))
                .collect::<Vec<_>>()
        };
        let title = wide(title);
        let message = wide(message);
        unsafe {
            MessageBoxW(
                std::ptr::null_mut(),
                message.as_ptr(),
                title.as_ptr(),
                MB_OK | MB_ICONERROR,
            )
        };
    }
    #[cfg(not(windows))]
    eprintln!("{title}: {message}");
}

fn confirm_exit(app: &AppHandle) -> bool {
    if !app.state::<EngineHandle>().dirty.load(Ordering::Acquire) {
        return true;
    }
    #[cfg(windows)]
    {
        use windows_sys::Win32::UI::WindowsAndMessaging::{
            MessageBoxW, IDYES, MB_DEFBUTTON2, MB_ICONQUESTION, MB_YESNO,
        };
        let title: Vec<u16> = "退出 AutoTool\0".encode_utf16().collect();
        let text: Vec<u16> =
            "还有未保存的工程。退出会丢弃这些改动，并停止当前流程和录制。\n确定退出？\0"
                .encode_utf16()
                .collect();
        let parent = app
            .get_webview_window("main")
            .filter(|win| win.is_visible().unwrap_or(false))
            .and_then(|win| win.hwnd().ok())
            .map(|h| h.0)
            .unwrap_or(std::ptr::null_mut());
        (unsafe {
            MessageBoxW(
                parent,
                text.as_ptr(),
                title.as_ptr(),
                MB_YESNO | MB_ICONQUESTION | MB_DEFBUTTON2,
            )
        }) == IDYES
    }
    #[cfg(not(windows))]
    true
}

fn request_exit(app: &AppHandle) {
    let state = app.state::<EngineHandle>();
    if state.closing.swap(true, Ordering::AcqRel) {
        return;
    }
    if !confirm_exit(app) {
        state.closing.store(false, Ordering::Release);
        return;
    }
    let child = state.child.lock().unwrap().take();
    let handle = app.clone();
    std::thread::spawn(move || {
        if let Some(child) = child {
            stop_engine(child);
        }
        handle.exit(0);
    });
}

fn tray_stop(app: &AppHandle) {
    let state = app.state::<EngineHandle>();
    let mut slot = state.child.lock().unwrap();
    if let Some(pipe) = slot.as_mut().and_then(|child| child.stdin.as_mut()) {
        if let Err(e) = pipe.write_all(b"S") {
            shell_log(&format!("托盘停止请求发送失败：{e}"));
        }
    }
}

fn create_tray(app: &AppHandle) -> tauri::Result<()> {
    let open = MenuItem::with_id(app, "open", "打开 AutoTool", true, None::<&str>)?;
    let stop = MenuItem::with_id(
        app,
        "stop",
        "停止运行",
        app.state::<EngineHandle>().child.lock().unwrap().is_some(),
        None::<&str>,
    )?;
    let quit = MenuItem::with_id(app, "quit", "退出程序", true, None::<&str>)?;
    let menu = Menu::with_items(app, &[&open, &stop, &quit])?;
    let mut builder = TrayIconBuilder::with_id(TRAY)
        .menu(&menu)
        .show_menu_on_left_click(false)
        .tooltip("AutoTool")
        .on_menu_event(|app, event| match event.id().as_ref() {
            "open" => show_main(app),
            "stop" => tray_stop(app),
            "quit" => request_exit(app),
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                show_main(tray.app_handle());
            }
        });
    if let Some(icon) = app.default_window_icon() {
        builder = builder.icon(icon.clone());
    }
    builder.build(app)?;
    Ok(())
}

fn open_main_window(app: &AppHandle, token: &str) -> Result<(), String> {
    let url = if cfg!(debug_assertions) {
        "http://localhost:1420/".to_string()
    } else {
        format!("http://{ENGINE_ADDR}/?token={token}&v={VERSION}")
    };
    let parsed = url.parse().map_err(|_| "入口地址非法".to_string())?;
    let window = WebviewWindowBuilder::new(app, "main", WebviewUrl::External(parsed))
        .title("AutoTool")
        .visible(false)
        .on_document_title_changed(|window, title| {
            window
                .state::<EngineHandle>()
                .dirty
                .store(title.ends_with(" · 未保存"), Ordering::Release);
        })
        .inner_size(1360.0, 860.0)
        .min_inner_size(1000.0, 660.0)
        .center()
        .build()
        .map_err(|e| format!("创建窗口失败：{e}"))?;
    // The native HWND exists before Tauri can dispatch its CloseRequested event.
    window.show().map_err(|e| format!("显示主窗口失败：{e}"))?;
    shell_log("主窗口已创建");
    Ok(())
}

#[tauri::command]
fn open_external(url: String) -> Result<(), String> {
    tauri_plugin_opener::open_url(url, None::<&str>).map_err(|e| e.to_string())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let built = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _, _| {
            show_main(app)
        }))
        .plugin(tauri_plugin_opener::init())
        .manage(EngineHandle::default())
        .invoke_handler(tauri::generate_handler![open_external])
        .on_window_event(|window, event| {
            if window.label() == "main" {
                if let WindowEvent::CloseRequested { api, .. } = event {
                    api.prevent_close();
                    if should_hide(window.app_handle()) {
                        if window.hide().is_ok() {
                            shell_log("主窗口已最小化到通知区域");
                            return;
                        }
                    }
                    request_exit(window.app_handle());
                }
            }
        })
        .setup(|app| {
            let handle = app.handle();
            shell_log(&format!("桌面程序正在启动，版本 {VERSION}"));
            let ready = start_engine(handle).and_then(|token| {
                // Register the tray before creating a closable, visible window.
                if let Err(e) = create_tray(handle) {
                    shell_log(&format!("系统托盘不可用：{e}"));
                }
                open_main_window(handle, &token)
            });
            if let Err(e) = ready {
                if let Some(child) = handle.state::<EngineHandle>().child.lock().unwrap().take() {
                    stop_engine(child);
                }
                shell_log(&format!("启动失败：{e}"));
                desktop_error("AutoTool 启动失败", &e);
                handle.exit(1);
                return Ok(());
            }
            Ok(())
        })
        .build(tauri::generate_context!());
    match built {
        Ok(app) => app.run(|app, event| {
            if let RunEvent::Exit = event {
                if let Some(child) = app.state::<EngineHandle>().child.lock().unwrap().take() {
                    stop_engine(child);
                }
            }
        }),
        Err(e) => {
            let message = e.to_string();
            shell_log(&format!("启动失败：{message}"));
            desktop_error("AutoTool 启动失败", &message);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn health_checks_http_framing() {
        let body = r#"{"status":"ok","engine":"autotool","version":"0.3.3","desktop":true,"instance":"test"}"#;
        let response = format!(
            "HTTP/1.1 200 OK\r\nContent-Length: {}\r\n\r\n{body}",
            body.len()
        );
        let good = parse_health(response.as_bytes()).unwrap();
        assert!(good.desktop && good.engine == "autotool");
        assert!(parse_health(&response.as_bytes()[..response.len() - 3]).is_none());
        assert!(parse_health(b"HTTP/1.1 200 OK\r\n\r\n<html>".as_slice()).is_none());
    }
}
