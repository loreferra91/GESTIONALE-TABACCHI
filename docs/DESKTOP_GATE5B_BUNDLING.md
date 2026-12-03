# Gate 5B native Python sidecar installer — laboratory

The main Tauri window also offers **Apri il gestionale online**. This opens
the existing production Render site at one fixed HTTPS URL in an unprivileged
webview. It uses the existing online account and complete online feature set;
no database copy or offline synchronization occurs. The remote window has no
Tauri capability or access to local sidecar commands.

**This is experimental. It does NOT contain MongoDB or a working cloud-sync
engine. Never use real tobacco store records.** The original web app on Render,
the production MongoDB Atlas database and `main` are untouched.

Two parallel installer workflows are intentional:

- `desktop-preview.yml` builds the old standalone **diagnostic-only** GUI.
- `desktop-sidecar-lab.yml` builds a separate **runtime lab** installer.
  On each native target runner, PyInstaller freezes `desktop_runtime/packaged_entry.py`,
  bundles the compiled React frontend and Python backend, validates
  `--self-test` **without networking**, and produces a target-suffixed
  `src-tauri/binaries/gestionale-runtime-<target>` for the Tauri
  `bundle.externalBin` override.

Use the official GitHub Actions artifact link only after the relevant job
is green and an artifact is listed. No release publication or signing keys
are provided.

## Runtime behavior

The diagnostic screen offers an explicit **Avvia gestionale locale**
button. Rust uses the Tauri shell plugin internally, with a fixed sidecar
name and fixed `--serve` argument; arbitrary process invocation is forbidden.
Closing the main window sends a graceful shutdown request to the Python
sidecar over its private stdin pipe.

For `--serve` to work, MongoDB Community Server must be installed locally.
On a new profile, the sidecar creates an authenticated local replica set and
stores credentials in the native OS keychain. An already running server is
accepted only after authenticated replica validation. Legacy unauthenticated
data is blocked pending explicit migration. The backend binds to
`127.0.0.1:18085` and enables the strict offline-write guard.

The GUI can reveal the separate HTTP credential on user request. Normal
shutdown stops a MongoDB process started by that sidecar. A forced
termination can leave it running; a subsequent launch validates and reuses it.

## Build verification != runtime certification

The CI proves a frozen binary can locate the React build and backend module
without opening the database. It does not certify account prompts or crash
isolation on macOS/Windows,
data backups, webview ownership binding or full hybrid synchronization.
An isolated native Apple Silicon smoke check passed local MongoDB and FastAPI
startup on 2026-12-03. Windows and Intel runtime QA remain.

PyInstaller must run on the native CPU architecture for Apple Silicon and
Intel macOS. Do not copy an Intel frozen executable into an ARM bundle.
Until verified, retain these binaries only as 7-day GitHub Actions
artifacts. Never merge the draft PR.
