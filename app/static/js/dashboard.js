const state = {
  data: null,
  charts: {},
  loading: false,
  lastLoadedAt: null,
};

const EVENT_LABELS = {
  block: "Bloqueo",
  unblock: "Desbloqueo",
  manual_skip: "Excepción manual",
};

const EVENT_BADGES = {
  block: "badge--danger",
  unblock: "badge--success",
  manual_skip: "badge--warning",
};

const ACTION_LABELS = {
  blocked: "Bloqueado",
  active_block: "Bloqueo activo",
  suppressed: "Levantado por hoy",
  not_both_connected: "No ambos conectados",
  dry_run_block: "Dry-run: bloquearía",
  just_unblocked: "Bloqueo de 2 h finalizado",
  disabled: "Deshabilitado",
  error: "Error",
};

const TRIGGER_LABELS = {
  auto: "Automático",
  manual: "Manual",
  auto_expiry: "Expiración 2 h",
  dashboard: "Dashboard",
  script: "Script",
};

const ACTOR_SOURCE_LABELS = {
  dashboard: "Dashboard",
  script: "Script",
  cli: "CLI",
};

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => {
    const map = {
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#039;",
    };
    return map[char];
  });
}

function setText(id, value) {
  const element = document.getElementById(id);
  if (element) element.textContent = value;
}

function setBadge(id, label, variant) {
  const element = document.getElementById(id);
  if (!element) return;
  element.textContent = label;
  element.className = `badge ${variant || "badge--neutral"}`;
}

function setHidden(id, hidden) {
  const element = document.getElementById(id);
  if (element) element.hidden = hidden;
}

function shortDate(value) {
  if (!value) return "—";
  const match = String(value).match(/^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/);
  if (!match) return String(value);
  return `${match[3]}/${match[2]} ${match[4]}:${match[5]}`;
}

function fullDate(value) {
  if (!value) return "—";
  return String(value).replace("T", " ").slice(0, 19);
}

function formatDuration(seconds) {
  const total = Math.max(0, Number(seconds || 0));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  if (hours > 0) return `${hours} h ${minutes} min`;
  return `${minutes} min`;
}

function formatRemaining(seconds) {
  const total = Math.max(0, Number(seconds || 0));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  if (hours > 0) return `Quedan ${hours} h ${minutes} min`;
  return `Quedan ${minutes} min`;
}

function toast(message, type = "success") {
  const stack = document.getElementById("toastStack");
  if (!stack) return;
  const item = document.createElement("div");
  item.className = `toast toast--${type}`;
  item.textContent = message;
  stack.appendChild(item);
  window.setTimeout(() => item.remove(), 6000);
}

function renderStatus(status, data) {
  const lastCheck = status.last_check || {};
  const lastAction = ACTION_LABELS[lastCheck.action] || lastCheck.action || "Sin datos";
  const bothConnected = lastCheck.both_connected;

  setText("lastCheckAt", `Última verificación: ${status.last_check_at_local || "—"}`);
  setText(
    "lastCheckMessage",
    lastCheck.message
      ? `${lastAction}: ${lastCheck.message}`
      : "Aún no hay una verificación registrada."
  );

  if (bothConnected === true) {
    setText("bothStatus", "Ambos conectados");
    setBadge("bothBadge", "Alerta", "badge--danger");
  } else if (bothConnected === false) {
    setText("bothStatus", "No están ambos");
    setBadge("bothBadge", "Normal", "badge--success");
  } else {
    setText("bothStatus", "Sin datos");
    setBadge("bothBadge", "Sin datos", "badge--neutral");
  }

  const active = status.active_block;
  if (active) {
    setText("activeBlock", `${active.device_name || "Proyector"} bloqueado`);
    setText("blockDetail", `Fin previsto: ${active.planned_end_at_local || "—"}`);
    setText("blockRemaining", formatRemaining(active.remaining_seconds));
    setBadge("blockBadge", "Activo", "badge--danger");
  } else {
    setText("activeBlock", "Sin bloqueo");
    setText("blockDetail", "No hay ningún bloqueo de MAC activo.");
    setText("blockRemaining", "");
    setBadge("blockBadge", "No", "badge--neutral");
  }

  const suppression = status.suppression;
  if (suppression) {
    setText("suppressionStatus", "Bloqueo levantado");
    setText(
      "suppressionDetail",
      `No se bloqueará automáticamente hasta ${suppression.suppress_until_local}.`
    );
    setText(
      "suppressionActor",
      `Por ${suppression.actor_name || "—"} · ${suppression.created_at_local || ""}`
    );
    setBadge("suppressionBadge", "Sí", "badge--warning");
  } else {
    setText("suppressionStatus", "Sin excepción");
    setText("suppressionDetail", "La automatización sigue activa con normalidad.");
    setText("suppressionActor", "");
    setBadge("suppressionBadge", "No", "badge--neutral");
  }

  const devices = Object.values(status.devices || {});
  const grid = document.getElementById("deviceGrid");
  if (grid) {
    grid.innerHTML = devices
      .map((device) => {
        const online = device.connected === true;
        const unknown = device.connected === null || device.connected === undefined;
        const className = online
          ? "device device--online"
          : unknown
          ? "device"
          : "device device--offline";
        const stateLabel = online ? "Conectado" : unknown ? "Sin datos" : "Desconectado";
        const icon = device.key === "projector" ? "▣" : "▤";
        const metaParts = [device.mac];
        if (device.ip) metaParts.push(device.ip);
        if (device.band) metaParts.push(device.band);
        return `
          <div class="${className}">
            <div class="device__icon" aria-hidden="true">${icon}</div>
            <div class="device__body">
              <div class="device__name">${escapeHtml(device.name)}</div>
              <div class="device__meta">${escapeHtml(metaParts.join(" · "))}</div>
            </div>
            <div class="device__state">${stateLabel}</div>
          </div>
        `;
      })
      .join("");
  }

  setBadge(
    "targetBadge",
    `Objetivo: ${status.automation?.target_name || "—"}`,
    "badge--info"
  );

  const error = status.last_error;
  const errorBanner = document.getElementById("errorBanner");
  if (errorBanner) {
    if (error?.message) {
      errorBanner.textContent = `Último error${
        error.at_local ? ` (${error.at_local})` : ""
      }: ${error.message}`;
      errorBanner.hidden = false;
    } else {
      errorBanner.hidden = true;
    }
  }

  const dryRunBanner = document.getElementById("dryRunBanner");
  if (dryRunBanner) {
    dryRunBanner.hidden = !status.automation?.dry_run;
  }

  setText("statBlocks", String(data.counts?.blocks ?? 0));
  setText("statEvents", String(data.counts?.events ?? 0));

  state.lastLoadedAt = new Date();
  setText(
    "updatedAt",
    `Actualizado ${state.lastLoadedAt.toLocaleTimeString("es-CO", {
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    })}`
  );
}

function chartColors() {
  return {
    block: "#f04438",
    unblock: "#12b76a",
    skip: "#f79009",
    palette: ["#0f766e", "#175cd3", "#7a5af8", "#f79009", "#12b76a", "#f04438", "#667085"],
  };
}

function renderCharts(charts) {
  if (typeof Chart === "undefined") return;
  Chart.defaults.font.family =
    'system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif';
  Chart.defaults.color = "#667085";

  const colors = chartColors();

  const daily = charts.daily || { labels: [], blocks: [], unblocks: [], manual_skips: [] };
  if (state.charts.daily) state.charts.daily.destroy();
  state.charts.daily = new Chart(document.getElementById("dailyChart"), {
    type: "bar",
    data: {
      labels: daily.labels,
      datasets: [
        {
          label: "Bloqueos",
          data: daily.blocks,
          backgroundColor: colors.block,
          borderRadius: 5,
          maxBarThickness: 28,
          stack: "events",
        },
        {
          label: "Desbloqueos",
          data: daily.unblocks,
          backgroundColor: colors.unblock,
          borderRadius: 5,
          maxBarThickness: 28,
          stack: "events",
        },
        {
          label: "Excepciones",
          data: daily.manual_skips,
          backgroundColor: colors.skip,
          borderRadius: 5,
          maxBarThickness: 28,
          stack: "events",
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { position: "bottom", labels: { boxWidth: 10, boxHeight: 10, usePointStyle: true } },
        tooltip: { padding: 10 },
      },
      scales: {
        x: { stacked: true, grid: { display: false }, ticks: { maxRotation: 0, autoSkip: true } },
        y: {
          stacked: true,
          beginAtZero: true,
          ticks: { precision: 0 },
          grid: { color: "#f0f2f5" },
        },
      },
    },
  });

  const reasons = charts.reasons || { labels: [], values: [] };
  const reasonEmpty = !reasons.values || reasons.values.length === 0;
  if (state.charts.reasons) state.charts.reasons.destroy();
  state.charts.reasons = new Chart(document.getElementById("reasonChart"), {
    type: "doughnut",
    data: {
      labels: reasonEmpty ? ["Sin datos"] : reasons.labels,
      datasets: [
        {
          data: reasonEmpty ? [1] : reasons.values,
          backgroundColor: reasonEmpty
            ? ["#e4e7ec"]
            : reasons.values.map((_, index) => colors.palette[index % colors.palette.length]),
          borderWidth: 0,
          hoverOffset: 4,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      cutout: "64%",
      plugins: {
        legend: { position: "bottom", labels: { boxWidth: 10, boxHeight: 10, usePointStyle: true } },
      },
    },
  });

  const actors = charts.actors || { labels: [], values: [] };
  if (state.charts.actors) state.charts.actors.destroy();
  state.charts.actors = new Chart(document.getElementById("actorChart"), {
    type: "bar",
    data: {
      labels: actors.labels.length ? actors.labels : ["Sin datos"],
      datasets: [
        {
          label: "Desbloqueos",
          data: actors.values.length ? actors.values : [0],
          backgroundColor: "#175cd3",
          borderRadius: 5,
          maxBarThickness: 22,
        },
      ],
    },
    options: {
      indexAxis: "y",
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: { display: false },
        tooltip: { padding: 10 },
      },
      scales: {
        x: { beginAtZero: true, ticks: { precision: 0 }, grid: { color: "#f0f2f5" } },
        y: { grid: { display: false } },
      },
    },
  });
}

function renderBlocks(blocks) {
  const body = document.getElementById("blocksBody");
  if (!body) return;
  if (!blocks.length) {
    body.innerHTML = '<tr><td colspan="6" class="empty">Sin bloqueos registrados.</td></tr>';
    return;
  }

  body.innerHTML = blocks
    .map((block) => {
      const active = block.status === "active";
      const statusBadge = active
        ? '<span class="badge badge--danger badge--table">Activo</span>'
        : '<span class="badge badge--success badge--table">Cerrado</span>';
      const reason = block.end_reason
        ? `<div class="cell-stack"><small>${escapeHtml(
            TRIGGER_LABELS[block.end_reason] || block.end_reason
          )}</small></div>`
        : "";
      return `
        <tr>
          <td>${escapeHtml(shortDate(block.started_at_local))}</td>
          <td>${escapeHtml(shortDate(block.planned_end_at_local))}</td>
          <td>${escapeHtml(formatDuration(block.duration_seconds))}</td>
          <td>${statusBadge}</td>
          <td>
            <div class="cell-stack">
              <span>${escapeHtml(TRIGGER_LABELS[block.trigger] || block.trigger)}</span>
              ${reason}
            </div>
          </td>
          <td>${escapeHtml(block.mac)}</td>
        </tr>
      `;
    })
    .join("");
}

function renderEvents(events) {
  const body = document.getElementById("eventsBody");
  if (!body) return;
  if (!events.length) {
    body.innerHTML = '<tr><td colspan="7" class="empty">Sin eventos registrados.</td></tr>';
    return;
  }

  body.innerHTML = events
    .map((event) => {
      const label = EVENT_LABELS[event.event_type] || event.event_type;
      const badge = EVENT_BADGES[event.event_type] || "badge--neutral";
      const actor = event.actor_name || "—";
      const actorMeta = [event.actor_ip, event.actor_mac].filter(Boolean).join(" / ") || "—";
      const device = [event.device_name, event.mac].filter(Boolean).join(" · ") || "—";
      const trigger = TRIGGER_LABELS[event.trigger] || event.trigger || "—";
      return `
        <tr>
          <td>${escapeHtml(fullDate(event.created_at_local))}</td>
          <td><span class="badge ${badge} badge--table">${escapeHtml(label)}</span></td>
          <td>${escapeHtml(device)}</td>
          <td>${escapeHtml(trigger)}</td>
          <td>
            <div class="cell-stack">
              <span>${escapeHtml(actor)}</span>
              <small>${escapeHtml(
                ACTOR_SOURCE_LABELS[event.source] || event.source || ""
              )}</small>
            </div>
          </td>
          <td>${escapeHtml(actorMeta)}</td>
          <td>${escapeHtml(event.message || "")}</td>
        </tr>
      `;
    })
    .join("");
}

async function loadDashboard() {
  if (state.loading) return;
  state.loading = true;
  const refreshBtn = document.getElementById("refreshBtn");
  if (refreshBtn) refreshBtn.disabled = true;

  try {
    const response = await fetch("/api/dashboard", {
      cache: "no-store",
      headers: { Accept: "application/json" },
    });
    if (response.status === 401) {
      window.location.href = "/login";
      return;
    }
    if (!response.ok) {
      throw new Error(`HTTP ${response.status}`);
    }
    const data = await response.json();
    if (!data.ok) throw new Error(data.error || "Respuesta inválida");
    state.data = data;
    renderStatus(data.status, data);
    renderCharts(data.charts);
    renderBlocks(data.recent_blocks || []);
    renderEvents(data.recent_events || []);
  } catch (error) {
    const banner = document.getElementById("errorBanner");
    if (banner) {
      banner.textContent = `No se pudo cargar el dashboard: ${error.message}`;
      banner.hidden = false;
    }
    toast(`No se pudo cargar el dashboard: ${error.message}`, "error");
  } finally {
    state.loading = false;
    if (refreshBtn) refreshBtn.disabled = false;
  }
}

function openDialog() {
  const dialog = document.getElementById("unblockDialog");
  const actorInput = document.getElementById("dialogActor");
  const reasonInput = document.getElementById("dialogReason");
  if (!dialog) return;
  if (actorInput) {
    actorInput.value = state.data?.status?.active_block
      ? localStorage.getItem("actorName") || document.getElementById("actorInput")?.value || ""
      : localStorage.getItem("actorName") || document.getElementById("actorInput")?.value || "";
  }
  if (reasonInput) reasonInput.value = "";
  if (typeof dialog.showModal === "function") {
    dialog.showModal();
    window.setTimeout(() => actorInput?.focus(), 50);
  } else {
    dialog.setAttribute("open", "open");
  }
}

function closeDialog() {
  const dialog = document.getElementById("unblockDialog");
  if (!dialog) return;
  if (typeof dialog.close === "function") dialog.close();
  else dialog.removeAttribute("open");
}

async function submitUnblock(event) {
  event.preventDefault();
  const actor = (document.getElementById("dialogActor")?.value || "").trim();
  const reason = (document.getElementById("dialogReason")?.value || "").trim();
  if (!actor) {
    toast("Debes indicar tu nombre para poder auditar el desbloqueo.", "error");
    return;
  }

  const hasActive = Boolean(state.data?.status?.active_block);
  const confirmation = hasActive
    ? "Se levantará el bloqueo activo y no se volverá a bloquear hasta mañana. ¿Continuar?"
    : "No hay un bloqueo activo. Se omitirán los bloqueos automáticos hasta mañana. ¿Continuar?";
  if (!window.confirm(confirmation)) return;

  const button = document.getElementById("confirmUnblockBtn");
  if (button) {
    button.disabled = true;
    button.textContent = "Procesando…";
  }
  try {
    const response = await fetch("/api/unblock-day", {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ actor, reason: reason || null }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      throw new Error(data.error || `HTTP ${response.status}`);
    }
    localStorage.setItem("actorName", actor);
    const actorField = document.getElementById("actorInput");
    if (actorField) actorField.value = actor;
    closeDialog();
    toast(data.message || "Bloqueo levantado por hoy.", "success");
    await loadDashboard();
  } catch (error) {
    toast(`No se pudo levantar el bloqueo: ${error.message}`, "error");
  } finally {
    if (button) {
      button.disabled = false;
      button.textContent = "Confirmar desbloqueo";
    }
  }
}

function setup() {
  const refreshBtn = document.getElementById("refreshBtn");
  if (refreshBtn) refreshBtn.addEventListener("click", loadDashboard);

  const openBtn = document.getElementById("openUnblockBtn");
  if (openBtn) openBtn.addEventListener("click", openDialog);

  const closeBtn = document.getElementById("closeDialogBtn");
  if (closeBtn) closeBtn.addEventListener("click", closeDialog);

  const cancelBtn = document.getElementById("cancelDialogBtn");
  if (cancelBtn) cancelBtn.addEventListener("click", closeDialog);

  const form = document.getElementById("unblockForm");
  if (form) form.addEventListener("submit", submitUnblock);

  const savedActor = localStorage.getItem("actorName");
  const actorInput = document.getElementById("actorInput");
  if (savedActor && actorInput) actorInput.value = savedActor;

  loadDashboard();
  window.setInterval(loadDashboard, 30000);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", setup);
} else {
  setup();
}
