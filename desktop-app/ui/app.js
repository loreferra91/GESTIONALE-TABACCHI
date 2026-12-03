const button = document.getElementById("open");
const status = document.getElementById("status");

button.addEventListener("click", async () => {
  button.disabled = true;
  try {
    const invoke = window.__TAURI__?.core?.invoke;
    if (!invoke) throw new Error("Apri questa pagina dall'app desktop.");
    await invoke("open_online_gestionale");
    status.textContent = "Gestionale aperto in una nuova finestra.";
  } catch (error) {
    status.textContent = String(error);
  } finally {
    button.disabled = false;
  }
});
