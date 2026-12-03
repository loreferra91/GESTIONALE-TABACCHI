"""Local FastAPI runtime with guarded first-boot MongoDB provisioning.

Only a native, loopback-bound MongoDB is used. Existing legacy data is never
migrated or reset, and this entry never contacts Atlas.
"""
from __future__ import annotations

import argparse
import importlib.util
import os
from pathlib import Path
import shutil
import sys
import threading

DB_PORT = 27028
API_PORT = 18085
DB_NAME = "gestionale_desktop"
REPLICA = "rsGestionaleDesktopSecure"
SERVICE_HTTP = "GestionaleTabacchiDesktopHTTPPreview"


class SidecarPreflightError(RuntimeError):
    pass


def bundle_root() -> Path:
    # PyInstaller sets __file__ for bundled modules under sys._MEIPASS;
    # backend.server expects ../frontend/build relative to backend/__file__.
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parents[1]


def preflight_assets(root: Path, *, import_backend: bool = False) -> dict:
    index = root / "frontend" / "build" / "index.html"
    if not index.is_file() or not (root / "frontend" / "build" / "static").is_dir():
        raise SidecarPreflightError("Bundled React production build is missing")
    if importlib.util.find_spec("backend.server") is None:
        raise SidecarPreflightError("Bundled FastAPI backend is missing")
    if importlib.util.find_spec("uvicorn") is None:
        raise SidecarPreflightError("Uvicorn dependency missing")
    if import_backend:
        # A self-test runs in its own short-lived process. Import the whole
        # backend with a non-routable Mongo target to catch missing frozen
        # modules without connecting to a database or caching a fake client
        # in the real service process.
        previous = {name: os.environ.get(name) for name in ("MONGO_URL", "DB_NAME")}
        os.environ["MONGO_URL"] = "mongodb://127.0.0.1:1"
        os.environ["DB_NAME"] = "desktop_bundle_selftest"
        try:
            importlib.import_module("backend.server")
        except ImportError as exc:
            raise SidecarPreflightError(f"Bundled backend import failed: {exc}") from exc
        finally:
            for name, value in previous.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
    return {"assets": "ok", "backend_import": "ok", "production_writes": False}


def prepare_existing_secure_mongo(root: Path, device_id: str) -> str:
    """Read existing secrets from native keychain; NEVER create/migrate Mongo."""
    from desktop_runtime.secure_runtime import REPLICA as SECURE_REPLICA
    from desktop_runtime.secure_runtime import _native_store
    from desktop_runtime.mongo_auth import authenticated_uri, verify_authenticated_access
    from desktop_runtime.local_mongo import loopback_port_available

    if SECURE_REPLICA != REPLICA:
        raise SidecarPreflightError("Replica-set contract mismatch")
    if not (root / "secure-mongo-data").is_dir() or (root / "mongo-data").exists():
        raise SidecarPreflightError("Authenticated desktop MongoDB must be provisioned separately")
    # A populated port is mandatory. We only connect to a known authenticated
    # replica set. Do not start, stop, or attach to an unknown Mongo process.
    if loopback_port_available(DB_PORT):
        raise SidecarPreflightError("Authenticated desktop MongoDB is not running")
    store = _native_store()
    password = store.get_password("GestionaleTabacchiDesktopMongoPreview", f"{device_id}/api")
    if not password:
        raise SidecarPreflightError("Native keychain has no desktop database credentials")
    uri = authenticated_uri(DB_PORT, DB_NAME, password, REPLICA)
    verify_authenticated_access(uri, expected_replica=REPLICA, database=DB_NAME)
    return uri


def prepare_local_mongo(root: Path, device_id: str):
    """Start a new secure local database or verify an already running one.

    The Mongo process can survive a force-quit of the UI. On the next launch
    we attach only after verifying the native keychain credential and replica.
    """
    from desktop_runtime.local_mongo import loopback_port_available
    if not loopback_port_available(DB_PORT):
        return prepare_existing_secure_mongo(root, device_id), None
    if (root / "mongo-data").exists():
        raise SidecarPreflightError("Legacy desktop data requires explicit migration")
    mongod = find_mongod()
    if not mongod:
        raise SidecarPreflightError("MongoDB Community Server is not installed")
    from desktop_runtime.secure_runtime import start_secure_owned_mongo
    process, uri = start_secure_owned_mongo(mongod, DB_PORT, root, device_id)
    return uri, process


def find_mongod() -> str | None:
    """Find an installed native server even when GUI apps have a short PATH."""
    found = shutil.which("mongod")
    if found:
        return found
    if sys.platform == "darwin":
        candidates = [Path("/opt/homebrew/bin/mongod"), Path("/usr/local/bin/mongod")]
    elif sys.platform == "win32":
        candidates = []
        for variable in ("ProgramFiles", "ProgramW6432"):
            base = os.environ.get(variable)
            if base:
                candidates.extend(sorted((Path(base) / "MongoDB" / "Server").glob("*/bin/mongod.exe"), reverse=True))
    else:
        candidates = [Path("/usr/bin/mongod"), Path("/usr/local/bin/mongod")]
    return next((str(path) for path in candidates if path.is_file()), None)


def prepare_http_auth(device_id: str) -> tuple[str, str]:
    from desktop_runtime.secure_runtime import _native_store
    import secrets

    store = _native_store()
    account = f"{device_id}/http-api"
    password = store.get_password(SERVICE_HTTP, account)
    if password is None:
        # A dedicated access password, not the MongoDB login.
        password = secrets.token_urlsafe(42)
        store.set_password(SERVICE_HTTP, account, password)
    if not isinstance(password, str) or len(password) < 32:
        raise SidecarPreflightError("Invalid HTTP credential in native keychain")
    return "desktop", password


def run_service(*, control_stdin: bool = False) -> int:
    from desktop_runtime.local_mongo import app_data_dir, loopback_port_available
    from desktop_runtime.run_local import device_identity

    # Do not trust an inherited data-directory override or remote DB settings.
    os.environ.pop("GESTIONALE_DESKTOP_DATA_DIR", None)
    root = app_data_dir()
    if root.is_symlink() or (root.exists() and not root.is_dir()):
        raise SidecarPreflightError("Invalid desktop user data directory")
    if not loopback_port_available(API_PORT):
        raise SidecarPreflightError("FastAPI port already occupied; refusing to attach")
    preflight_assets(bundle_root())
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    device = device_identity(root)
    mongo_uri, mongo_process = prepare_local_mongo(root, device)
    try:
        http_user, http_password = prepare_http_auth(device)
        os.environ.update({
            "MONGO_URL": mongo_uri, "DB_NAME": DB_NAME,
            "ENVIRONMENT": "local",
            "GESTIONALE_DESKTOP_STRICT_MODE": "1",
            "GESTIONALE_DESKTOP_STANDALONE_MODE": "1",
            "GESTIONALE_DESKTOP_DEVICE_ID": device,
            "APP_USERNAME": http_user, "APP_PASSWORD": http_password,
            "AGENT_INTEGRATION_ENABLED": "false",
            "ENABLE_LEGACY_EXCEL_IMPORT": "false",
            "AUTO_ORDER_3_1_ENABLED": "0",
            "CORS_ORIGINS": f"http://127.0.0.1:{API_PORT}",
        })
        # Import *after* all fail-closed config is set.
        from backend.server import app
        import uvicorn
        config = uvicorn.Config(app, host="127.0.0.1", port=API_PORT,
                                log_level="warning", access_log=False)
        server = uvicorn.Server(config)
        if control_stdin:
            threading.Thread(target=watch_shutdown, args=(server,), daemon=True).start()
        server.run()
        return 0 if server.started else 1
    finally:
        if mongo_process is not None:
            from desktop_runtime.local_mongo import stop_owned_process
            stop_owned_process(mongo_process)


def watch_shutdown(server) -> None:
    """Stop gracefully when the owning Tauri process requests shutdown/exits."""
    try:
        line = sys.stdin.readline()
    except OSError:
        line = ""
    if line == "shutdown\n" or line == "":
        server.should_exit = True


def show_login() -> int:
    from desktop_runtime.local_mongo import app_data_dir
    from desktop_runtime.run_local import device_identity
    root = app_data_dir()
    if root.is_symlink() or not (root / "device.id").is_file():
        raise SidecarPreflightError("Desktop has not been initialized")
    username, password = prepare_http_auth(device_identity(root))
    print(f"{username}:{password}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Experimental secure-local FastAPI sidecar")
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--self-test", action="store_true")
    choice.add_argument("--serve", action="store_true")
    choice.add_argument("--show-login", action="store_true")
    parser.add_argument("--control-stdin", action="store_true")
    args = parser.parse_args(argv)
    if args.control_stdin and not args.serve:
        parser.error("--control-stdin requires --serve")
    try:
        if args.self_test:
            preflight_assets(bundle_root(), import_backend=True)
            print("DESKTOP SIDECAR ASSETS PASS — no network, no DB access")
            return 0
        if args.show_login:
            return show_login()
        return run_service(control_stdin=args.control_stdin)
    except Exception as exc:
        if args.self_test:
            print(f"Sidecar self-test blocked: {exc}", file=sys.stderr)
        # Never log mongo URI, OS keychain credentials, or exception payload.
        print(f"Sidecar startup blocked ({type(exc).__name__}). Check local secure preflight.",
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
