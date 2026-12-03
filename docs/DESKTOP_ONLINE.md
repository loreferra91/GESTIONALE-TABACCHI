# Gestionale Tabacchi Online for desktop

The `desktop-online.yml` workflow builds an online-only native installer for
Windows x64, macOS Intel, and macOS Apple Silicon. It opens the existing
`https://gestionale-tabacchi.onrender.com/` service in a separate webview.
It uses the same credentials and data as the web app. Internet is required.
There is no local database, synchronization, or offline write path in this
package.

The remote webview has label `online`, while the Tauri capability applies only
to the bundled `main` launcher. No remote URL is granted IPC access. The
launcher command accepts no URL from JavaScript; its HTTPS destination is fixed
in Rust. The remote service still handles authentication and business writes.

Installers are currently unsigned and not notarized. GitHub Actions artifacts
are retained for 30 days. A green native build proves packaging; Windows and
both macOS runtime launches should be checked before announcing a stable
release. Production Render data and deployment are not changed by building
these installers.
