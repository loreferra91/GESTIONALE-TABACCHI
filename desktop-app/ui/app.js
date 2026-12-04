/* The offline runtime belongs to this launcher; the remote window gets no commands. */
const check = document.getElementById("check");
const open = document.getElementById("open");
const start = document.getElementById("start");
const stop = document.getElementById("stop");
const login = document.getElementById("login");
const online = document.getElementById("online");
const credentials = document.getElementById("credentials");
const status = document.getElementById("status");
const message = document.getElementById("message");

let monitorTimer = null;
let checkInFlight = false;
let launchStartedAt = 0;
let stopping = false;
let startedOnce = false;
let reachedReady = false;
let startupRetry = null;
let startupRetriesRemaining = 1;

function showStatus(kind, detail) {
  status.classList.remove("ok", "bad");
  if (kind === "ok" || kind === "bad") status.classList.add(kind);
  message.textContent = detail;
}

function setControls(running, ready) {
  start.disabled = running;
  stop.disabled = !running;
  open.disabled = !running || !ready;
  login.disabled = !running || !ready;
  if (!running) credentials.hidden = true;
}

async function invoke(cmd) {
  const api = window.__TAURI__?.core;
  if (!api?.invoke) {
    throw new Error("L'interfaccia non è eseguita nel contenitore Tauri.");
  }
  return api.invoke(cmd);
}

async function refreshRuntime() {
  if (checkInFlight) return;
  checkInFlight = true;
  try {
    const running = await invoke("local_runtime_running");
    const result = await invoke("probe_local_backend");
    const ready = running && result.ready === true;
    setControls(running, ready);

    if (ready) {
      reachedReady = true;
      showStatus("ok", "Copia offline pronta sul tuo computer. Apri il gestionale locale per lavorare.");
    } else if (running && stopping) {
      showStatus("pending", "Arresto della copia locale in corso…");
    } else if (running) {
      const waitingForKeychain = Date.now() - launchStartedAt > 6000;
      showStatus("pending", waitingForKeychain
        ? "Avvio in corso. Se macOS chiede l'accesso al Portachiavi, premi «Consenti» e attendi."
        : "Avvio del database e del gestionale locale in corso…");
    } else {
      if (startupRetry) {
        start.disabled = true;
        showStatus("pending", "Il primo avvio si è interrotto. Riprovo automaticamente…");
        return;
      }
      if (startedOnce && !stopping && !reachedReady && startupRetriesRemaining > 0
          && Date.now() - launchStartedAt < 15000) {
        startupRetriesRemaining -= 1;
        start.disabled = true;
        showStatus("pending", "Il primo avvio si è interrotto. Riprovo automaticamente…");
        startupRetry = setTimeout(() => {
          startupRetry = null;
          return startRuntime(true);
        }, 1500);
        return;
      }
      showStatus(startedOnce && !stopping ? "bad" : "pending",
        startedOnce && !stopping
          ? "Il servizio locale si è arrestato. Riprova l'avvio; se macOS chiede accesso al Portachiavi, premi «Consenti». Se il problema continua, controlla MongoDB Community Server."
          : "Copia offline arrestata. Premi «Riprova avvio locale» per riaprirla.");
      stopping = false;
      if (monitorTimer) {
        clearInterval(monitorTimer);
        monitorTimer = null;
      }
    }
  } catch (err) {
    setControls(false, false);
    showStatus("bad", String(err));
  } finally {
    checkInFlight = false;
  }
}

function monitorRuntime() {
  if (!monitorTimer) monitorTimer = setInterval(refreshRuntime, 1200);
}

async function startRuntime(isRetry = false) {
  if (!isRetry) {
    startupRetriesRemaining = 1;
    reachedReady = false;
    if (startupRetry) {
      clearTimeout(startupRetry);
      startupRetry = null;
    }
  }
  start.disabled = true;
  launchStartedAt = Date.now();
  stopping = false;
  showStatus("pending", "Avvio della copia locale in corso…");
  try {
    if (!(await invoke("local_runtime_running"))) {
      await invoke("start_experimental_runtime");
    }
    startedOnce = true;
    monitorRuntime();
    await refreshRuntime();
  } catch (err) {
    setControls(false, false);
    showStatus("bad", `${String(err)} Verifica che MongoDB Community Server sia installato.`);
  }
}

online.addEventListener("click", async () => {
  online.disabled = true;
  try {
    await invoke("open_online_gestionale");
  } catch (err) {
    showStatus("bad", String(err));
  } finally {
    online.disabled = false;
  }
});

check.addEventListener("click", refreshRuntime);
start.addEventListener("click", () => startRuntime());

open.addEventListener("click", async () => {
  open.disabled = true;
  try {
    await invoke("open_owned_local_backend");
    showStatus("ok", "Finestra locale aperta. Inserisci le credenziali mostrate da «Mostra accesso locale».");
  } catch (err) {
    showStatus("bad", String(err));
  } finally {
    await refreshRuntime();
  }
});

stop.addEventListener("click", async () => {
  stop.disabled = true;
  stopping = true;
  try {
    await invoke("stop_experimental_runtime");
    showStatus("pending", "Arresto della copia locale in corso…");
    monitorRuntime();
  } catch (err) {
    stopping = false;
    showStatus("bad", String(err));
    await refreshRuntime();
  }
});

login.addEventListener("click", async () => {
  login.disabled = true;
  try {
    const value = await invoke("show_local_login");
    const separator = value.indexOf(":");
    credentials.textContent = `Utente: ${value.slice(0, separator)} · Password: ${value.slice(separator + 1)}`;
    credentials.hidden = false;
  } catch (err) {
    showStatus("bad", String(err));
  } finally {
    await refreshRuntime();
  }
});

startRuntime();
