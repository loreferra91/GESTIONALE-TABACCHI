# Gestionale Tabacchi Online for desktop

This package opens the existing `https://gestionale-tabacchi.onrender.com/`
service in a native desktop window. It uses the same credentials and data as
the web application, with the full online feature set. Internet is required.
It does not include MongoDB, an offline database, or cloud synchronization.

GitHub Actions builds Windows x64, macOS Intel, and macOS Apple Silicon
installers from the same commit. The website opens in a separate webview with
label `online`. Tauri's only capability applies to the bundled launcher window
`main`; the remote website has no IPC access. The destination HTTPS URL is
fixed in Rust and cannot be supplied by JavaScript.

The current installers are unsigned and not notarized. GitHub artifacts are
retained for 30 days. Native builds and launches must pass before these are
presented as stable downloads. Building the app does not change the Render
deployment or production data.
