# Gate 5B — experimental bundled FastAPI sidecar (fail-closed)

The separate online window uses the existing production website and does not
start this sidecar or the local database.

**Still a limited offline preview.** This stage packages FastAPI and the React interface as a Python executable for Tauri to launch on demand. MongoDB Community Server must be installed separately. The sidecar provisions a new authenticated local profile and starts MongoDB, or verifies an existing authenticated process. Nothing connects to Atlas.

## Security gates

The `--serve` path:
1. Requires the React production build and importable backend packaged in the frozen binary.
2. Ignores any inherited desktop data-directory override, creates a new private OS-specific user data directory if needed, and refuses an occupied API port.
3. Starts a new `rsGestionaleDesktopSecure` profile on loopback port 27028 with credentials stored in native macOS Keychain or Windows Credential Manager. For an occupied database port, it verifies the saved credentials and expected replica. It never migrates an unauthenticated database.
4. Reads a separate FastAPI Basic Auth credential from the native keychain. The GUI reveals it only on an explicit click; the user authenticates in the webview.
5. Forces desktop strict mode and disables non-instrumented write routes, agent integration, Excel imports and Auto-Order 3.1. The cloud sender is not run.
6. Starts Uvicorn in the sidecar process, not through `sys.executable -m uvicorn`, which would fail inside PyInstaller.

The `--self-test` path validates packaged assets only: no MongoDB, no network and no runtime data mutation.

## Limitations and release blockers

- **Full self-contained startup is NOT yet achieved.** MongoDB Community Server is a separate prerequisite. The secure profile is still experimental; Windows and Intel runtime QA and backup restore remain pending.
- The Rust Tauri GUI owns the sidecar process. Normal sidecar shutdown stops MongoDB started during that run; a forced termination can leave it running, and the next launch verifies it before reuse.
- The GUI shows the local Basic Auth password only after an explicit click. The desktop write guard permits manual shop sales only; other business mutations are blocked. Real shop data remain forbidden.
- PyInstaller native builds must be validated on each target. PyInstaller binaries cannot simply be cross-compiled from Intel to ARM via the Rust target triple.
- No installer or code signing claim until GitHub Actions uploads a verified artifact. Do not merge or deploy to Render.

## Tauri interface integration

The Tauri Rust layer contains three **fixed** commands on the local main
window: `start_experimental_runtime`, `stop_experimental_runtime`,
`show_local_login`, and `open_owned_local_backend`. It invokes only a packaged `gestionale-runtime`
sidecar with the fixed `--serve` argument. No arbitrary process path, URL
or injected environment arguments are accepted. If the diagnostic-only build
contains no sidecar, the start command returns a safe error. The Rust plugin
manages the child process and requests graceful shutdown over stdin when the
main window closes. The sidecar owns MongoDB when it starts a new process.

The optional Tauri config `src-tauri/tauri.sidecar.conf.json` adds
`bundle.externalBin = ["binaries/gestionale-runtime"]`. Standard diagnostic
builds still use the original config and do not bundle Python.
