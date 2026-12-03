use tauri::Manager;
use tauri::{webview::WebviewWindowBuilder, WebviewUrl};

const ONLINE_URL: &str = "https://gestionale-tabacchi.onrender.com/";

#[tauri::command]
fn open_online_gestionale(window: tauri::WebviewWindow, app: tauri::AppHandle) -> Result<(), String> {
    if window.label() != "main" {
        return Err("Il comando è riservato alla finestra principale.".into());
    }
    if let Some(existing) = app.get_webview_window("online") {
        return existing.set_focus().map_err(|_| "Impossibile attivare la finestra online.".into());
    }
    let url = ONLINE_URL.parse().map_err(|_| "URL online non valido.".to_string())?;
    WebviewWindowBuilder::new(&app, "online", WebviewUrl::External(url))
        .title("Gestionale Tabacchi — online")
        .inner_size(1280.0, 820.0)
        .min_inner_size(850.0, 600.0)
        .build()
        .map_err(|_| "Impossibile aprire il gestionale online.".to_string())?;
    Ok(())
}

pub fn run() {
    tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![open_online_gestionale])
        .run(tauri::generate_context!())
        .expect("failed to start Gestionale Tabacchi Online");
}
