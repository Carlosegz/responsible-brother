const state = {
  data: null,
  charts: {},
  loading: false,
  lastLoadedAt: null,
  parental: null,
  mac: null,
  macDeviceKey: null,
  macCandidates: null,
  selectedMac: null,
  ruleEditingId: null,
  ruleEditingGroup: null,
  expandedParentalGroups: new Set(),
  editingBlockId: null,
  selectedDevices: new Set(),
  settings: null,
  discovery: null,
  schedule: null,
  unblockJobId: null,
  unblockRunning: false,
};

const EVENT_LABELS = {
  block: "Bloqueo",
  unblock: "Desbloqueo",
  unblock_denied: "Desbloqueo denegado",
  unblock_error: "Error de desbloqueo",
  manual_skip: "Excepción manual",
  block_edit: "Cambio de bloqueo",
  mac_change: "Cambio de MAC",
  device_add: "Dispositivo agregado",
  device_update: "Dispositivo editado",
  device_delete: "Dispositivo eliminado",
  settings_change: "Configuración",
};

const EVENT_BADGES = {
  block: "badge--danger",
  unblock: "badge--success",
  unblock_denied: "badge--warning",
  unblock_error: "badge--danger",
  manual_skip: "badge--warning",
  block_edit: "badge--info",
  mac_change: "badge--info",
  device_add: "badge--success",
  device_update: "badge--info",
  device_delete: "badge--warning",
  settings_change: "badge--info",
};

const RULE_STATUS_LABELS = {
  active: "Activa ahora",
  scheduled: "Programada",
  skipped: "Omitida hoy",
  disabled: "Deshabilitada",
};

const RULE_STATUS_BADGES = {
  active: "badge--success",
  scheduled: "badge--neutral",
  skipped: "badge--warning",
  disabled: "badge--neutral",
};

const PARENTAL_EVENT_LABELS = {
  created: "Regla creada",
  updated: "Regla actualizada",
  deleted: "Regla eliminada",
  enabled: "Regla habilitada",
  disabled: "Regla deshabilitada",
  skipped: "Omitida hoy",
  unskipped: "Reactivada hoy",
  applied: "Aplicada",
  released: "Liberada",
};

const DAY_LABELS = ["Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom"];

const ACTION_LABELS = {
  blocked: "Bloqueado",
  active_block: "Bloqueo activo",
  suppressed: "Automatización pausada",
  not_both_connected: "No ambos conectados",
  dry_run_block: "Dry-run: bloquearía",
  dry_run_unblock: "Dry-run: desbloquearía",
  just_unblocked: "Bloqueo programado finalizado",
  unblocked_monitored_disconnect: "Bloqueo automático levantado",
  disabled: "Deshabilitado",
  error: "Error",
};

const TRIGGER_LABELS = {
  auto: "Automático",
  manual: "Manual",
  auto_expiry: "Expiración programada",
  auto_monitored_disconnect: "Desconexión de monitoreado",
  edited_now: "Terminado manualmente",
  parental_rule: "Regla parental",
  db_error: "Error de base de datos",
  rule_updated: "Regla actualizada",
  rule_deleted: "Regla eliminada",
  disabled: "Deshabilitada",
  skipped: "Omitida hoy",
  window_end: "Fin de horario",
  mac_change: "Cambio de MAC",
  dashboard: "Dashboard",
  script: "Script",
};

const ACTOR_SOURCE_LABELS = {
  dashboard: "Dashboard",
  script: "Script",
  cli: "CLI",
  scheduler: "Sistema",
};

const ACTOR_FIELDS = [
  "parentalActor",
  "macActor",
  "ruleActor",
  "devicesActor",
  "deviceDialogActor",
  "settingsActor",
];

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
  window.setTimeout(() => item.remove(), 6500);
}

function wait(ms) {
  return new Promise((resolve) => window.setTimeout(resolve, ms));
}

async function apiFetch(url, options = {}) {
  const { headers: extraHeaders, ...rest } = options;
  const response = await fetch(url, {
    cache: "no-store",
    ...rest,
    headers: { Accept: "application/json", ...(extraHeaders || {}) },
  });
  if (response.status === 401) {
    window.location.href = "/login";
    throw new Error("Sesión expirada.");
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok || !data.ok) {
    throw new Error(data.error || `HTTP ${response.status}`);
  }
  return data;
}

/* ------------------------------------------------------------------ */
/* Estado y resumen                                                   */
/* ------------------------------------------------------------------ */
function currentDevices() {
  return Object.values(state.data?.status?.devices || {});
}

function deviceByKey(key) {
  return currentDevices().find((device) => device.key === key) || null;
}

function deviceName(key) {
  return deviceByKey(key)?.name || key || "—";
}

function normalizedMac(value) {
  return String(value || "").toUpperCase();
}

function activeBlockForDevice(device) {
  if (!device) return null;
  const mac = normalizedMac(device.mac);
  return (state.data?.status?.active_blocks || []).find(
    (block) => normalizedMac(block.mac) === mac
  );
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

  const activeBlocks = status.active_blocks || (status.active_block ? [status.active_block] : []);
  if (activeBlocks.length) {
    setText(
      "activeBlock",
      `${activeBlocks.length} dispositivo${activeBlocks.length === 1 ? "" : "s"} bloqueado${
        activeBlocks.length === 1 ? "" : "s"
      }`
    );
    setText(
      "blockDetail",
      activeBlocks
        .map((block) => `${block.device_name || "Dispositivo"}: ${shortDate(block.planned_end_at_local)}`)
        .join(" · ")
    );
    const soonest = activeBlocks
      .slice()
      .sort((a, b) => Number(a.remaining_seconds) - Number(b.remaining_seconds))[0];
    setText("blockRemaining", formatRemaining(soonest?.remaining_seconds || 0));
    setBadge("blockBadge", String(activeBlocks.length), "badge--danger");
    renderActiveBlocks(activeBlocks);
  } else {
    setText("activeBlock", "Sin bloqueo");
    setText("blockDetail", "No hay ningún bloqueo de MAC activo.");
    setText("blockRemaining", "");
    setBadge("blockBadge", "0", "badge--neutral");
    renderActiveBlocks([]);
  }

  const suppressions = status.suppressions || (status.suppression ? [status.suppression] : []);
  if (suppressions.length) {
    setText("suppressionStatus", "Automatización pausada");
    setText(
      "suppressionDetail",
      suppressions
        .map(
          (item) =>
            `${item.device_name || "Todos"}: hasta ${shortDate(item.suppress_until_local)}`
        )
        .join(" · ")
    );
    setText(
      "suppressionActor",
      `Por ${suppressions[0].actor_name || "—"} · ${suppressions[0].created_at_local || ""}`
    );
    setBadge("suppressionBadge", String(suppressions.length), "badge--warning");
  } else {
    setText("suppressionStatus", "Sin excepción");
    setText("suppressionDetail", "La automatización sigue activa con normalidad.");
    setText("suppressionActor", "");
    setBadge("suppressionBadge", "0", "badge--neutral");
  }

  const devices = Object.values(status.devices || {});
  const parentalActive = new Set(
    (data.parental?.rules || [])
      .filter((rule) => rule.active_now)
      .map((rule) => rule.device_key)
  );
  const manualBlockedMacs = new Set(
    (status.active_blocks || []).map((block) => normalizedMac(block.mac))
  );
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
        const connectionLabel = online ? "Conectado" : unknown ? "Sin datos" : "Desconectado";
        const manuallyBlocked = manualBlockedMacs.has(normalizedMac(device.mac));
        const stateLabel = manuallyBlocked
          ? "Bloqueado"
          : parentalActive.has(device.key)
          ? "Parental"
          : connectionLabel;
        const icon = device.key === "projector" ? "▣" : "▤";
        const metaParts = [device.mac];
        if (device.ip) metaParts.push(device.ip);
        if (device.band) metaParts.push(device.band);
        const blockBadge = manuallyBlocked
          ? '<span class="badge badge--danger badge--table">Bloqueado</span>'
          : parentalActive.has(device.key)
          ? '<span class="badge badge--info badge--table">Parental</span>'
          : "";
        return `
          <div class="${className}">
            <div class="device__icon" aria-hidden="true">${icon}</div>
            <div class="device__body">
              <div class="device__name">${escapeHtml(device.name)} ${blockBadge}</div>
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
    `Objetivo automático: ${status.automation?.target_name || "—"}`,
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

function renderActiveBlocks(blocks) {
  const container = document.getElementById("activeBlocksList");
  if (!container) return;
  if (!blocks.length) {
    container.innerHTML = "";
    return;
  }
  container.innerHTML = blocks
    .map(
      (block) => `
        <div class="active-block-row">
          <div class="active-block-row__body">
            <strong>${escapeHtml(block.device_name || "Dispositivo")}</strong>
            <small>Fin: ${escapeHtml(shortDate(block.planned_end_at_local))} · ${escapeHtml(
        formatRemaining(block.remaining_seconds)
      )}</small>
          </div>
          <div class="active-block-row__actions">
            <button class="button button--ghost" type="button"
              data-block-edit="${block.id}" data-mode="minutes">Acotar</button>
            <button class="button button--ghost" type="button"
              data-block-edit="${block.id}" data-mode="datetime">Programar</button>
            <button class="button button--ghost" type="button"
              data-block-edit="${block.id}" data-mode="now">Terminar</button>
          </div>
        </div>
      `
    )
    .join("");
}

/* ------------------------------------------------------------------ */
/* Bloqueados y agenda del día                                        */
/* ------------------------------------------------------------------ */
function formatCountdown(seconds) {
  const total = Math.max(0, Number(seconds || 0));
  if (total < 60) return "ahora";
  const minutes = Math.floor(total / 60);
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  if (hours > 0) return `en ${hours} h ${rest} min`;
  return `en ${rest} min`;
}

function scheduleSourcesText(item) {
  return (item.sources || [])
    .map((source) =>
      source.window ? `${source.label} (${source.window})` : source.label
    )
    .filter(Boolean)
    .join(" · ");
}

function scheduleUnblockText(item) {
  if (item.pending_unblock) {
    return "Desbloqueo pendiente en el próximo chequeo";
  }
  if (!item.next_unblock_local) {
    return "Sin hora de desbloqueo definida";
  }
  const when = item.next_unblock_today
    ? `Hoy ${item.next_unblock_time_local || ""}`
    : shortDate(item.next_unblock_local);
  return `Desbloqueo: ${when} · ${formatCountdown(item.next_unblock_seconds)}`;
}

function renderBlockedSchedule(items) {
  const container = document.getElementById("scheduleBlockedList");
  if (!container) return;
  if (!items.length) {
    container.innerHTML =
      '<p class="empty">No hay dispositivos bloqueados en este momento.</p>';
    return;
  }
  container.innerHTML = items
    .map(
      (item) => `
        <article class="blocked-item">
          <div class="blocked-item__head">
            <strong>${escapeHtml(item.device_name || "Dispositivo")}</strong>
            <span class="badge ${
              item.pending_unblock ? "badge--warning" : "badge--danger"
            } badge--table">Bloqueado</span>
          </div>
          <div class="blocked-item__sources">${escapeHtml(
            scheduleSourcesText(item)
          )}</div>
          <div class="blocked-item__when">${escapeHtml(
            scheduleUnblockText(item)
          )}</div>
        </article>
      `
    )
    .join("");
}

function renderUpcomingSchedule(items) {
  const container = document.getElementById("scheduleUpcomingList");
  if (!container) return;
  if (!items.length) {
    container.innerHTML =
      '<p class="empty">No hay más bloqueos o desbloqueos programados hoy.</p>';
    return;
  }
  container.innerHTML = items
    .map((item) => {
      const isBlock = item.kind === "block";
      const badge = isBlock ? "badge--danger" : "badge--success";
      const label = isBlock ? "Bloqueo" : "Desbloqueo";
      const detail = item.detail ? ` · ${item.detail}` : "";
      return `
        <article class="agenda-item agenda-item--${isBlock ? "block" : "unblock"}">
          <span class="agenda-item__time">${escapeHtml(item.time_local || "—")}</span>
          <div class="agenda-item__body">
            <strong>${escapeHtml(item.device_name || "Dispositivo")}</strong>
            <small>${escapeHtml(
              `${item.source_label || ""}${detail}`
            )}</small>
          </div>
          <div class="agenda-item__meta">
            <span class="badge ${badge} badge--table">${label}</span>
            <small>${escapeHtml(formatCountdown(item.seconds_until))}</small>
          </div>
        </article>
      `;
    })
    .join("");
}

function renderSchedule(schedule) {
  state.schedule = schedule || null;
  const blocked = schedule?.blocked_devices || [];
  const upcoming = schedule?.upcoming || [];

  const blockedBadge = document.getElementById("scheduleBlockedBadge");
  if (blockedBadge) {
    blockedBadge.textContent = String(blocked.length);
    blockedBadge.className = `badge ${
      blocked.length ? "badge--danger" : "badge--neutral"
    }`;
  }
  const upcomingBadge = document.getElementById("scheduleUpcomingBadge");
  if (upcomingBadge) {
    upcomingBadge.textContent = String(upcoming.length);
    upcomingBadge.className = `badge ${
      upcoming.length ? "badge--info" : "badge--neutral"
    }`;
  }

  renderBlockedSchedule(blocked);
  renderUpcomingSchedule(upcoming);
  setText("statBlockedNow", String(schedule?.blocked_count ?? blocked.length));
}

/* ------------------------------------------------------------------ */
/* Gráficos                                                           */
/* ------------------------------------------------------------------ */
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
              <span>${escapeHtml(block.device_name || "—")}</span>
              <small>${escapeHtml(TRIGGER_LABELS[block.trigger] || block.trigger)}</small>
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

function renderParentalChart(chart) {
  if (typeof Chart === "undefined") return;
  const canvas = document.getElementById("parentalChart");
  if (!canvas) return;
  const colors = chartColors();
  if (state.charts.parental) state.charts.parental.destroy();
  const datasets = (chart?.datasets || []).map((dataset, index) => ({
    label: dataset.label,
    data: dataset.values,
    backgroundColor: colors.palette[index % colors.palette.length],
    borderRadius: 5,
    maxBarThickness: 28,
    stack: "minutes",
  }));
  state.charts.parental = new Chart(canvas, {
    type: "bar",
    data: {
      labels: chart?.labels || [],
      datasets: datasets.length
        ? datasets
        : [{ label: "Sin datos", data: [], backgroundColor: "#e4e7ec" }],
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
          title: { display: true, text: "minutos" },
          grid: { color: "#f0f2f5" },
        },
      },
    },
  });
}

function renderMacChart(chart) {
  if (typeof Chart === "undefined") return;
  const canvas = document.getElementById("macChart");
  if (!canvas) return;
  if (state.charts.mac) state.charts.mac.destroy();
  state.charts.mac = new Chart(canvas, {
    type: "bar",
    data: {
      labels: chart?.labels || [],
      datasets: [
        {
          label: "Cambios de MAC",
          data: chart?.values || [],
          backgroundColor: "#175cd3",
          borderRadius: 5,
          maxBarThickness: 26,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: { legend: { display: false }, tooltip: { padding: 10 } },
      scales: {
        x: { grid: { display: false } },
        y: { beginAtZero: true, ticks: { precision: 0 }, grid: { color: "#f0f2f5" } },
      },
    },
  });
}

/* ------------------------------------------------------------------ */
/* Control parental                                                   */
/* ------------------------------------------------------------------ */
function ruleDaysText(days) {
  if (!days || !days.length) return "Sin días";
  return days.map((day) => DAY_LABELS[Number(day)] || "?").join(", ");
}

function groupParentalRules(rules) {
  const grouped = new Map();
  rules.forEach((rule) => {
    const key = rule.group_key || `legacy-${rule.id}`;
    if (!grouped.has(key)) grouped.set(key, []);
    grouped.get(key).push(rule);
  });
  return [...grouped.entries()].map(([groupKey, groupRules]) => {
    const ordered = [...groupRules].sort((a, b) =>
      String(a.device_name).localeCompare(String(b.device_name), "es")
    );
    const enabledRules = ordered.filter((rule) => rule.enabled);
    const skippedRules = enabledRules.filter((rule) => rule.skipped_today);
    const activeRules = enabledRules.filter((rule) => rule.active_now);
    const first = ordered[0];
    let status = "scheduled";
    if (!enabledRules.length) status = "disabled";
    else if (skippedRules.length === enabledRules.length) status = "skipped";
    else if (activeRules.length) status = "active";
    const nextStarts = enabledRules
      .map((rule) => rule.next_start_local)
      .filter(Boolean)
      .sort();
    return {
      group_key: groupKey,
      name: first.name,
      days: first.days,
      start_time: first.start_time,
      end_time: first.end_time,
      start_minute: first.start_minute,
      end_minute: first.end_minute,
      enabled: enabledRules.length > 0,
      status,
      skipped_today:
        enabledRules.length > 0 &&
        skippedRules.length === enabledRules.length,
      any_skipped: skippedRules.length > 0,
      skipped_count: skippedRules.length,
      active_count: activeRules.length,
      device_count: ordered.length,
      next_start_local: nextStarts.length ? nextStarts[0] : null,
      rules: ordered,
    };
  });
}

function renderParentalDeviceRow(rule) {
  const status = RULE_STATUS_LABELS[rule.status] || rule.status;
  const badge = RULE_STATUS_BADGES[rule.status] || "badge--neutral";
  const toggleLabel = rule.skipped_today ? "Reactivar hoy" : "Omitir hoy";
  const next = rule.next_start_local
    ? `<span class="tiny">Próxima: ${escapeHtml(rule.next_start_local)}</span>`
    : "";
  return `
    <div class="rule-device">
      <div class="rule-device__info">
        <strong>${escapeHtml(rule.device_name)}</strong>
        <span class="badge ${badge} badge--table">${escapeHtml(status)}</span>
        ${next}
      </div>
      <button class="button button--ghost rule-device__action" type="button"
        data-rule-skip="${rule.id}" data-skip="${rule.skipped_today ? "false" : "true"}">
        ${toggleLabel}
      </button>
    </div>
  `;
}

function renderParentalGroup(group, index) {
  const status = RULE_STATUS_LABELS[group.status] || group.status;
  const badge = RULE_STATUS_BADGES[group.status] || "badge--neutral";
  const css =
    group.status === "active"
      ? " rule-card--active"
      : group.status === "skipped"
      ? " rule-card--skipped"
      : "";
  const expanded = state.expandedParentalGroups.has(group.group_key);
  const allSkipped = Boolean(group.skipped_today);
  const groupToggleLabel = allSkipped
    ? group.device_count > 1
      ? "Reactivar todos hoy"
      : "Reactivar hoy"
    : group.device_count > 1
    ? "Omitir todos hoy"
    : "Omitir hoy";
  const next = group.next_start_local
    ? `<span>Próxima: ${escapeHtml(group.next_start_local)}</span>`
    : "";
  const deviceWord = group.device_count === 1 ? "dispositivo" : "dispositivos";
  const skippedNote =
    group.any_skipped && !allSkipped
      ? `<span class="badge badge--warning badge--table">${group.skipped_count}/${group.device_count} omitidos</span>`
      : "";
  const bodyId = `ruleGroupBody${index}`;
  const singleDevice =
    group.device_count === 1 && group.rules.length
      ? `<span><strong>${escapeHtml(group.rules[0].device_name)}</strong></span>`
      : "";
  return `
    <article class="rule-card rule-card--group${css}">
      <div class="rule-card__summary">
        <div class="rule-card__head">
          <button class="rule-toggle" type="button"
            data-rule-group-toggle="${escapeHtml(group.group_key)}"
            aria-expanded="${expanded ? "true" : "false"}" aria-controls="${bodyId}">
            <span class="rule-toggle__chevron" aria-hidden="true">▸</span>
            <strong>${escapeHtml(group.name)}</strong>
          </button>
          <span class="badge ${badge} badge--table">${escapeHtml(status)}</span>
          <span class="badge badge--info badge--table">${group.device_count} ${deviceWord}</span>
          ${skippedNote}
        </div>
        <div class="rule-card__meta">
          ${singleDevice}
          <span>${escapeHtml(ruleDaysText(group.days))}</span>
          <span>${escapeHtml(group.start_time)} – ${escapeHtml(group.end_time)}</span>
          ${next}
        </div>
      </div>
      <div class="rule-card__actions rule-card__actions--group">
        <button class="button button--ghost" type="button"
          data-rule-group-skip="${escapeHtml(group.group_key)}"
          data-skip="${allSkipped ? "false" : "true"}">
          ${groupToggleLabel}
        </button>
        <button class="button button--ghost" type="button"
          data-rule-group-edit="${escapeHtml(group.group_key)}">Editar</button>
        <button class="button button--ghost" type="button"
          data-rule-group-delete="${escapeHtml(group.group_key)}">Eliminar</button>
      </div>
      <div class="rule-card__devices" id="${bodyId}" ${expanded ? "" : "hidden"}>
        <div class="rule-card__devices-head">
          <strong>Dispositivos</strong>
          <span class="tiny">Las omisiones son independientes por equipo</span>
        </div>
        ${(group.rules || []).map(renderParentalDeviceRow).join("")}
      </div>
    </article>
  `;
}

function toggleParentalGroup(button) {
  const groupKey = button.dataset.ruleGroupToggle;
  const article = button.closest(".rule-card--group");
  const body = article?.querySelector(".rule-card__devices");
  if (!groupKey || !body) return;
  const expanded = button.getAttribute("aria-expanded") !== "true";
  button.setAttribute("aria-expanded", expanded ? "true" : "false");
  body.hidden = !expanded;
  if (expanded) state.expandedParentalGroups.add(groupKey);
  else state.expandedParentalGroups.delete(groupKey);
}

function renderParental(data) {
  state.parental = data || {};
  const stats = data?.stats || {};
  const rules = data?.rules || [];
  const groups =
    Array.isArray(data?.groups) && data.groups.length
      ? data.groups
      : groupParentalRules(rules);
  if (!Array.isArray(state.parental.groups)) {
    state.parental.groups = groups;
  }
  const activeGroups = groups.filter((group) => group.status === "active").length;
  const skippedGroups = groups.filter((group) => group.status === "skipped").length;
  setText(
    "parentalRulesCount",
    String(stats.groups_count ?? groups.length)
  );
  setText(
    "parentalActiveCount",
    String(stats.groups_active_now_count ?? activeGroups)
  );
  setText(
    "parentalSkippedCount",
    String(stats.groups_skipped_today_count ?? skippedGroups)
  );
  const blockedNames = (stats.blocked_devices || [])
    .map((key) => deviceName(key))
    .join(", ");
  setText("parentalBlockedDevices", blockedNames || "—");

  const container = document.getElementById("parentalRules");
  if (container) {
    if (!groups.length) {
      container.innerHTML =
        '<p class="empty">No hay reglas parentales. Crea la primera con “Nueva regla”.</p>';
    } else {
      container.innerHTML = groups
        .map((group, index) => renderParentalGroup(group, index))
        .join("");
    }
  }

  const body = document.getElementById("parentalEventsBody");
  const events = data?.recent_events || [];
  if (body) {
    if (!events.length) {
      body.innerHTML = '<tr><td colspan="5" class="empty">Sin eventos parentales.</td></tr>';
    } else {
      body.innerHTML = events
        .map((event) => {
          const label = PARENTAL_EVENT_LABELS[event.event_type] || event.event_type;
          const actor = event.actor_name || "—";
          return `
            <tr>
              <td>${escapeHtml(fullDate(event.created_at_local))}</td>
              <td><span class="badge badge--info badge--table">${escapeHtml(label)}</span></td>
              <td>${escapeHtml(event.device_name || "—")}</td>
              <td>${escapeHtml(actor)}</td>
              <td>${escapeHtml(event.message || "")}</td>
            </tr>
          `;
        })
        .join("");
    }
  }
  renderParentalChart(data?.chart);
}

/* ------------------------------------------------------------------ */
/* Dispositivos                                                       */
/* ------------------------------------------------------------------ */
function syncMacDeviceSelect(devices) {
  const select = document.getElementById("macDeviceSelect");
  if (!select) return;
  const keys = devices.map((device) => device.key);
  if (!keys.length) {
    select.innerHTML = "";
    return;
  }
  if (select.dataset.keys !== keys.join("|")) {
    select.innerHTML = devices
      .map(
        (device) =>
          `<option value="${escapeHtml(device.key)}">${escapeHtml(device.name)}</option>`
      )
      .join("");
    select.dataset.keys = keys.join("|");
  }
  if (!state.macDeviceKey || !keys.includes(state.macDeviceKey)) {
    state.macDeviceKey = keys.includes("tablet") ? "tablet" : keys[0];
  }
  select.value = state.macDeviceKey;
}

function renderDevicesTab(data) {
  const devices = Object.values(data.status?.devices || {});
  const rules = data.parental?.rules || [];
  const ruleGroups =
    Array.isArray(data.parental?.groups) && data.parental.groups.length
      ? data.parental.groups
      : groupParentalRules(rules);
  const scheduleByKey = {};
  (data.schedule?.blocked_devices || []).forEach((item) => {
    scheduleByKey[item.device_key] = item;
  });

  setText("deviceTotal", String(devices.length));
  setText("deviceOnline", String(devices.filter((device) => device.connected).length));
  setText("deviceBlocked", String(Object.keys(scheduleByKey).length));
  setText("deviceRuleCount", String(ruleGroups.length));

  state.selectedDevices = new Set(
    [...state.selectedDevices].filter((key) => devices.some((device) => device.key === key))
  );

  const body = document.getElementById("devicesBody");
  if (body) {
    if (!devices.length) {
      body.innerHTML =
        '<tr><td colspan="7" class="empty">No hay dispositivos registrados.</td></tr>';
    } else {
      body.innerHTML = devices
        .map((device) => {
          const active = activeBlockForDevice(device);
          const scheduleInfo = scheduleByKey[device.key];
          const ruleCount = rules.filter((rule) => rule.device_key === device.key).length;
          const online = device.connected === true;
          const unknown = device.connected === null || device.connected === undefined;
          const connection = online
            ? '<span class="badge badge--success badge--table">Conectado</span>'
            : unknown
            ? '<span class="badge badge--neutral badge--table">Sin datos</span>'
            : '<span class="badge badge--warning badge--table">Desconectado</span>';
          const unblockHint = scheduleInfo
            ? scheduleInfo.pending_unblock
              ? "Desbloqueo pendiente"
              : scheduleInfo.next_unblock_local
              ? `Hasta ${
                  scheduleInfo.next_unblock_today
                    ? scheduleInfo.next_unblock_time_local
                    : shortDate(scheduleInfo.next_unblock_local)
                }`
              : ""
            : "";
          const block = active
            ? `<div class="cell-stack"><span class="badge badge--danger badge--table">Bloqueado</span>${
                unblockHint ? `<small>${escapeHtml(unblockHint)}</small>` : ""
              }</div>`
            : scheduleInfo
            ? `<div class="cell-stack"><span class="badge badge--info badge--table">Parental</span>${
                unblockHint ? `<small>${escapeHtml(unblockHint)}</small>` : ""
              }</div>`
            : '<span class="badge badge--neutral badge--table">Libre</span>';
          return `
            <tr>
              <td class="cell-check">
                <input type="checkbox" data-device-select="${escapeHtml(device.key)}"
                  ${state.selectedDevices.has(device.key) ? "checked" : ""}
                  aria-label="Seleccionar ${escapeHtml(device.name)}">
              </td>
              <td>
                <div class="cell-stack">
                  <strong>${escapeHtml(device.name)}</strong>
                  <small>${escapeHtml(device.key)}</small>
                </div>
              </td>
              <td><code>${escapeHtml(device.mac)}</code></td>
              <td>${connection}</td>
              <td>${ruleCount}</td>
              <td>${block}</td>
              <td>
                <div class="row-actions">
                  ${
                    active
                      ? `<button class="button button--ghost" type="button" data-device-unblock="${escapeHtml(
                          device.key
                        )}">Desbloquear</button>`
                      : `<button class="button button--ghost" type="button" data-device-block="${escapeHtml(
                          device.key
                        )}">Bloquear</button>`
                  }
                  <button class="button button--ghost" type="button" data-device-rule="${escapeHtml(
                    device.key
                  )}">Regla</button>
                  <button class="button button--ghost" type="button" data-device-mac="${escapeHtml(
                    device.key
                  )}">MAC</button>
                  <button class="button button--ghost" type="button" data-device-edit="${escapeHtml(
                    device.key
                  )}">Editar</button>
                  <button class="button button--ghost" type="button" data-device-delete="${escapeHtml(
                    device.key
                  )}">Eliminar</button>
                </div>
              </td>
            </tr>
          `;
        })
        .join("");
    }
  }

  const selectAll = document.getElementById("deviceSelectAll");
  if (selectAll) {
    selectAll.checked =
      devices.length > 0 && state.selectedDevices.size === devices.length;
    selectAll.indeterminate =
      state.selectedDevices.size > 0 && state.selectedDevices.size < devices.length;
  }
  const hasSelection = state.selectedDevices.size > 0;
  [
    "blockSelectedDevicesBtn",
    "unblockSelectedDevicesBtn",
    "parentalSelectedDevicesBtn",
  ].forEach((id) => {
    const button = document.getElementById(id);
    if (button) button.disabled = !hasSelection;
  });
  syncMacDeviceSelect(devices);
}

function selectedDeviceKeys() {
  return [...state.selectedDevices];
}

function requireSelectedDevices() {
  const keys = selectedDeviceKeys();
  if (!keys.length) {
    toast("Selecciona al menos un dispositivo en la tabla.", "error");
    return null;
  }
  return keys;
}

/* ------------------------------------------------------------------ */
/* Diálogos genéricos de dispositivos                                 */
/* ------------------------------------------------------------------ */
function deviceCheckHtml(device, { checked = false, disabled = false, extra = "" } = {}) {
  return `
    <label class="device-check${disabled ? " device-check--disabled" : ""}">
      <input type="checkbox" name="deviceCheck" value="${escapeHtml(device.key)}"
        ${checked ? "checked" : ""} ${disabled ? "disabled" : ""}>
      <span class="device-check__body">
        <strong>${escapeHtml(device.name)}</strong>
        <small>${escapeHtml(device.mac)}${extra ? ` · ${escapeHtml(extra)}` : ""}</small>
      </span>
    </label>
  `;
}

function renderDeviceCheckGrid(containerId, { selected = [], only = "all" } = {}) {
  const container = document.getElementById(containerId);
  if (!container) return;
  const selectedSet = new Set(selected);
  const devices = currentDevices();
  const rows = devices
    .filter((device) => {
      if (only === "free") return !activeBlockForDevice(device);
      if (only === "active") return Boolean(activeBlockForDevice(device));
      return true;
    })
    .map((device) => {
      const block = activeBlockForDevice(device);
      const disabled = only === "all" && containerId === "blockDeviceGrid" && Boolean(block);
      const extraParts = [];
      if (device.connected === true) extraParts.push("Conectado");
      else if (device.connected === false) extraParts.push("Desconectado");
      if (block) extraParts.push("Ya bloqueado");
      return deviceCheckHtml(device, {
        checked: selectedSet.has(device.key),
        disabled,
        extra: extraParts.join(" · "),
      });
    });
  container.innerHTML =
    rows.join("") || '<p class="empty">No hay dispositivos para esta selección.</p>';
}

function getCheckedDeviceKeys(containerId) {
  const container = document.getElementById(containerId);
  if (!container) return [];
  return [...container.querySelectorAll('input[type="checkbox"]:checked:not(:disabled)')].map(
    (input) => input.value
  );
}

/* ------------------------------------------------------------------ */
/* Descubrimiento y CRUD de dispositivos                              */
/* ------------------------------------------------------------------ */
function openDeviceDialog(deviceKey = null) {
  const device = deviceKey ? deviceByKey(deviceKey) : null;
  setText("deviceDialogTitle", device ? "Editar dispositivo" : "Agregar dispositivo");
  const keyField = document.getElementById("deviceEditKey");
  if (keyField) keyField.value = device ? device.key : "";
  const name = document.getElementById("deviceName");
  if (name) name.value = device ? device.name : "";
  const mac = document.getElementById("deviceMac");
  if (mac) {
    mac.value = device ? device.mac : "";
    mac.disabled = Boolean(device);
  }
  setText(
    "deviceEditHint",
    device
      ? "La MAC se cambia desde “MAC e historial” para conservar el registro de cambios."
      : "La MAC se guarda en la base de dispositivos. También puedes agregarla desde el descubrimiento del router."
  );
  setActorField("deviceDialogActor", getSavedActor());
  const saveButton = document.getElementById("saveDeviceBtn");
  if (saveButton) {
    saveButton.textContent = device ? "Guardar cambios" : "Agregar dispositivo";
  }
  setDialogOpen("deviceDialog", true);
  window.setTimeout(() => document.getElementById("deviceName")?.focus(), 60);
}

async function submitDevice(event) {
  event.preventDefault();
  const actor = (document.getElementById("deviceDialogActor")?.value || "").trim();
  const name = (document.getElementById("deviceName")?.value || "").trim();
  const mac = (document.getElementById("deviceMac")?.value || "").trim();
  const editKey = document.getElementById("deviceEditKey")?.value || "";
  if (!actor) {
    toast("Debes indicar tu nombre para auditar el cambio.", "error");
    return;
  }
  if (!name) {
    toast("El nombre del dispositivo no puede estar vacío.", "error");
    return;
  }
  if (!editKey && !mac) {
    toast("Indica la dirección MAC del dispositivo.", "error");
    return;
  }
  const button = document.getElementById("saveDeviceBtn");
  if (button) {
    button.disabled = true;
    button.textContent = "Guardando…";
  }
  try {
    const data = await apiFetch(
      editKey ? `/api/devices/${encodeURIComponent(editKey)}` : "/api/devices",
      {
        method: editKey ? "PUT" : "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(editKey ? { actor, name } : { actor, name, mac }),
      }
    );
    rememberSectionActor("deviceDialogActor");
    setDialogOpen("deviceDialog", false);
    toast(data.message || "Dispositivo guardado.", "success");
    await loadDashboard();
    await loadSettings();
    if (state.discovery) await loadDiscovery();
  } catch (error) {
    toast(`No se pudo guardar el dispositivo: ${error.message}`, "error");
  } finally {
    if (button) {
      button.disabled = false;
      button.textContent = editKey ? "Guardar cambios" : "Agregar dispositivo";
    }
  }
}

async function deleteDevice(deviceKey) {
  const device = deviceByKey(deviceKey);
  const actor = getSectionActor("devicesActor");
  if (!actor) {
    toast("Escribe tu nombre en la pestaña Dispositivos para eliminar.", "error");
    return;
  }
  if (
    !window.confirm(
      `¿Eliminar ${device?.name || deviceKey} del registro? Las reglas y el historial no se borran automáticamente.`
    )
  ) {
    return;
  }
  try {
    const data = await apiFetch(`/api/devices/${encodeURIComponent(deviceKey)}`, {
      method: "DELETE",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ actor }),
    });
    rememberSectionActor("devicesActor");
    toast(data.message || "Dispositivo eliminado.", "success");
    state.selectedDevices.delete(deviceKey);
    await loadDashboard();
    await loadSettings();
    if (state.discovery) await loadDiscovery();
  } catch (error) {
    toast(`No se pudo eliminar el dispositivo: ${error.message}`, "error");
  }
}

function openDiscoverDialog() {
  setDialogOpen("discoverDialog", true);
  loadDiscovery();
}

async function loadDiscovery() {
  const container = document.getElementById("discoverResults");
  if (container) {
    container.innerHTML = '<p class="empty">Consultando el router…</p>';
  }
  try {
    const data = await apiFetch("/api/devices/discover");
    state.discovery = data;
    renderDiscovery();
  } catch (error) {
    if (container) {
      container.innerHTML = `<p class="empty">No se pudo consultar: ${escapeHtml(
        error.message
      )}</p>`;
    }
    toast(`No se pudo buscar dispositivos: ${error.message}`, "error");
  }
}

function renderDiscovery() {
  const container = document.getElementById("discoverResults");
  if (!container) return;
  const data = state.discovery;
  if (!data) {
    container.innerHTML = '<p class="empty">Sin búsqueda realizada.</p>';
    return;
  }
  const filter = (document.getElementById("discoverSearch")?.value || "")
    .trim()
    .toLowerCase();
  const matches = (item) =>
    !filter ||
    [item.name, item.ip, item.mac, item.registered_name]
      .filter(Boolean)
      .some((value) => String(value).toLowerCase().includes(filter));

  const itemHtml = (item) => `
    <div class="candidate discover-item">
      <span class="candidate__body">
        <strong>${escapeHtml(item.name || item.mac)}</strong>
        <small>${escapeHtml(item.ip || "Sin IP")} · ${
    item.connected ? "Conectado" : "No conectado"
  }${item.band ? ` · ${escapeHtml(item.band)}` : ""}</small>
      </span>
      <code class="candidate__mac">${escapeHtml(item.mac)}</code>
      ${
        item.already_added
          ? `<span class="badge badge--neutral badge--table">Ya registrado como ${escapeHtml(
              item.registered_name || item.device_key
            )}</span>`
          : `<button class="button button--primary" type="button"
              data-discover-add="${escapeHtml(item.mac)}"
              data-discover-name="${escapeHtml(item.name || item.mac)}">Agregar</button>`
      }
    </div>
  `;

  const connected = (data.connected || []).filter(matches);
  const network = (data.network || []).filter(matches);
  const parts = [];
  if (connected.length) {
    parts.push('<p class="discover-title">Conectados ahora</p>');
    parts.push(connected.map(itemHtml).join(""));
  }
  if (network.length) {
    parts.push('<p class="discover-title">Otros equipos del mapa de red</p>');
    parts.push(network.map(itemHtml).join(""));
  }
  container.innerHTML =
    parts.join("") ||
    '<p class="empty">No se encontraron equipos con ese filtro.</p>';
}

async function addDiscoveredDevice(button) {
  const actor = getSectionActor("devicesActor");
  if (!actor) {
    toast("Escribe tu nombre en la pestaña Dispositivos para agregar equipos.", "error");
    document.getElementById("devicesActor")?.focus();
    return;
  }
  const mac = button.dataset.discoverAdd;
  const name = button.dataset.discoverName;
  button.disabled = true;
  button.textContent = "Agregando…";
  try {
    const data = await apiFetch("/api/devices", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ actor, name, mac }),
    });
    rememberSectionActor("devicesActor");
    toast(data.message || "Dispositivo agregado.", "success");
    await loadDiscovery();
    await loadDashboard();
    await loadSettings();
  } catch (error) {
    toast(`No se pudo agregar: ${error.message}`, "error");
    button.disabled = false;
    button.textContent = "Agregar";
  }
}

/* ------------------------------------------------------------------ */
/* MAC e historial                                                    */
/* ------------------------------------------------------------------ */
function renderMacManagement(data) {
  state.mac = data || {};
  if (!data) return;
  state.macDeviceKey = data.device_key;
  const select = document.getElementById("macDeviceSelect");
  if (select) select.value = data.device_key;
  const stats = data.stats || {};
  setText("macDeviceName", data.device_name || "Dispositivo");
  setText("macCurrent", `MAC actual: ${data.current_mac || "—"}`);
  setText(
    "macConfigHint",
    data.has_override
      ? `Valor inicial en config.yaml: ${data.config_mac || "—"}`
      : "Origen: registro inicial de dispositivos."
  );
  const badge = document.getElementById("macDeviceBadge");
  if (badge) {
    if (data.connected === true) {
      badge.textContent = "Conectado";
      badge.className = "badge badge--success";
    } else if (data.connected === false) {
      badge.textContent = "Desconectado";
      badge.className = "badge badge--warning";
    } else {
      badge.textContent = "Sin datos";
      badge.className = "badge badge--neutral";
    }
  }
  setText("macChangesBadge", String(stats.total_changes ?? 0));
  setText("macChangesTotal", `${stats.total_changes ?? 0} cambios`);
  setText(
    "macAverage",
    stats.average_days === null || stats.average_days === undefined
      ? "Promedio: —"
      : `Promedio: ${stats.average_days} días entre cambios`
  );
  setText(
    "macLastChange",
    stats.last_change_local
      ? `Último cambio: ${stats.last_change_local}`
      : "Último cambio: —"
  );
  if (data.connected === true) {
    setText("macDetectTitle", "Dispositivo conectado");
    setText(
      "macDetectText",
      "La detección se usa cuando el equipo está desconectado. Si cambió su MAC, desconéctalo y vuelve a buscar."
    );
  } else {
    setText("macDetectTitle", "Buscar MAC nueva");
    setText(
      "macDetectText",
      "Consulta el mapa de red del router y muestra equipos cuyo nombre coincida con el dispositivo o contenga “ipad” o “johan”."
    );
  }

  const body = document.getElementById("macChangesBody");
  const changes = data.recent_changes || [];
  if (body) {
    if (!changes.length) {
      body.innerHTML = '<tr><td colspan="5" class="empty">Sin cambios registrados.</td></tr>';
    } else {
      body.innerHTML = changes
        .map(
          (change) => `
            <tr>
              <td>${escapeHtml(fullDate(change.created_at_local))}</td>
              <td><code>${escapeHtml(change.old_mac || "—")}</code></td>
              <td><code>${escapeHtml(change.new_mac || "—")}</code></td>
              <td>${escapeHtml(change.detected_name || "—")}</td>
              <td>${escapeHtml(change.actor_name || "—")}</td>
            </tr>
          `
        )
        .join("");
    }
  }
  renderMacChart(data.chart);
}

async function loadMacManagement(deviceKey, { silent = false } = {}) {
  if (!deviceKey) return;
  try {
    const data = await apiFetch(`/api/devices/${encodeURIComponent(deviceKey)}/mac`);
    renderMacManagement(data);
  } catch (error) {
    if (!silent) toast(`No se pudo cargar el historial: ${error.message}`, "error");
  }
}

function renderMacCandidates(data) {
  const container = document.getElementById("macCandidates");
  const hint = document.getElementById("macCandidatesHint");
  const apply = document.getElementById("applyMacBtn");
  state.macCandidates = data || null;
  state.selectedMac = null;
  if (apply) apply.disabled = true;
  if (!container) return;

  if (!data) {
    container.innerHTML = '<p class="empty">Sin búsqueda realizada.</p>';
    if (hint) hint.textContent = "Pulsa “Buscar MAC en el router” para consultar el mapa de red.";
    return;
  }
  if (data.connected) {
    container.innerHTML = `<p class="empty">${escapeHtml(
      data.device_name
    )} está conectado con su MAC actual. Desconéctalo para buscar una MAC nueva.</p>`;
    if (hint) hint.textContent = "El dispositivo aparece conectado; no se consultó el mapa de red.";
    return;
  }

  const candidates = data.candidates || [];
  const others = (data.devices || []).filter(
    (device) =>
      !device.is_current &&
      !candidates.some((candidate) => candidate.mac === device.mac)
  );
  const parts = [];
  if (candidates.length) {
    parts.push(
      candidates
        .map(
          (candidate) => `
            <label class="candidate">
              <input type="radio" name="macCandidate" value="${escapeHtml(candidate.mac)}"
                data-name="${escapeHtml(candidate.name)}" data-ip="${escapeHtml(candidate.ip || "")}">
              <span class="candidate__body">
                <strong>${escapeHtml(candidate.name)}</strong>
                <small>${escapeHtml(candidate.ip || "Sin IP")} · coincide con el nombre</small>
              </span>
              <code class="candidate__mac">${escapeHtml(candidate.mac)}</code>
            </label>
          `
        )
        .join("")
    );
  } else {
    parts.push(
      '<p class="empty">No se encontró ningún equipo con un nombre parecido. Puedes abrir “Otros dispositivos”.</p>'
    );
  }
  if (others.length) {
    parts.push(`
      <details class="candidate-others">
        <summary>Ver otros dispositivos detectados (${others.length})</summary>
        <div class="candidate-list">
          ${others
            .map(
              (device) => `
                <label class="candidate">
                  <input type="radio" name="macCandidate" value="${escapeHtml(device.mac)}"
                    data-name="${escapeHtml(device.name)}" data-ip="${escapeHtml(device.ip || "")}">
                  <span class="candidate__body">
                    <strong>${escapeHtml(device.name)}</strong>
                    <small>${escapeHtml(device.ip || "Sin IP")}${
                device.registered_as
                  ? ` · ya registrado como ${escapeHtml(device.registered_as)}`
                  : ""
              }</small>
                  </span>
                  <code class="candidate__mac">${escapeHtml(device.mac)}</code>
                </label>
              `
            )
            .join("")}
        </div>
      </details>
    `);
  }
  container.innerHTML = parts.join("");
  if (hint) {
    hint.textContent = candidates.length
      ? `Se encontraron ${candidates.length} candidato(s). Selecciona uno y confirma.`
      : "No hubo coincidencias por nombre. Puedes abrir “Otros dispositivos”.";
  }
}

async function findMacCandidates() {
  const deviceKey = state.macDeviceKey || document.getElementById("macDeviceSelect")?.value;
  if (!deviceKey) {
    toast("Selecciona un dispositivo.", "error");
    return;
  }
  const actor = (document.getElementById("macActor")?.value || "").trim();
  if (actor) rememberSectionActor("macActor");
  const button = document.getElementById("findMacBtn");
  if (button) {
    button.disabled = true;
    button.textContent = "Buscando…";
  }
  try {
    const data = await apiFetch(
      `/api/devices/${encodeURIComponent(deviceKey)}/mac-candidates`
    );
    renderMacCandidates(data);
    toast(
      data.connected
        ? "El dispositivo está conectado; desconéctalo para buscar otra MAC."
        : "Búsqueda completada.",
      data.connected ? "error" : "success"
    );
  } catch (error) {
    toast(`No se pudo buscar la MAC: ${error.message}`, "error");
  } finally {
    if (button) {
      button.disabled = false;
      button.textContent = "Buscar MAC en el router";
    }
  }
}

async function applySelectedMac() {
  const selected = document.querySelector('input[name="macCandidate"]:checked');
  if (!selected) {
    toast("Selecciona un candidato de la lista.", "error");
    return;
  }
  const deviceKey = state.macDeviceKey;
  if (!deviceKey) {
    toast("Selecciona un dispositivo.", "error");
    return;
  }
  const actor = (document.getElementById("macActor")?.value || "").trim();
  if (!actor) {
    toast("Escribe tu nombre para confirmar el cambio de MAC.", "error");
    return;
  }
  const current = state.mac?.current_mac || "—";
  const chosen = selected.value;
  if (!window.confirm(`¿Actualizar la MAC de ${deviceName(deviceKey)} de ${current} a ${chosen}?`)) {
    return;
  }
  const button = document.getElementById("applyMacBtn");
  if (button) {
    button.disabled = true;
    button.textContent = "Actualizando…";
  }
  try {
    const data = await apiFetch(`/api/devices/${encodeURIComponent(deviceKey)}/mac`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        actor,
        mac: chosen,
        detected_name: selected.dataset.name || null,
        detected_ip: selected.dataset.ip || null,
        reason: "Detección manual desde el mapa de red",
      }),
    });
    rememberSectionActor("macActor");
    toast(data.message || "MAC actualizada.", "success");
    state.macCandidates = null;
    state.selectedMac = null;
    renderMacCandidates(null);
    await loadDashboard();
    await loadMacManagement(deviceKey, { silent: true });
  } catch (error) {
    toast(`No se pudo actualizar la MAC: ${error.message}`, "error");
  } finally {
    if (button) {
      button.disabled = !document.querySelector('input[name="macCandidate"]:checked');
      button.textContent = "Confirmar nueva MAC";
    }
  }
}

/* ------------------------------------------------------------------ */
/* Configuración                                                      */
/* ------------------------------------------------------------------ */
function renderSettings(settings) {
  state.settings = settings || null;
  if (!settings) return;
  const values = settings.values || {};
  const setChecked = (id, checked) => {
    const field = document.getElementById(id);
    if (field) field.checked = Boolean(checked);
  };
  const setValue = (id, value) => {
    const field = document.getElementById(id);
    if (field) field.value = value ?? "";
  };

  setChecked("settingsAutomationEnabled", values.automation_enabled);
  setChecked("settingsDryRun", values.automation_dry_run);
  setValue("settingsInterval", values.check_interval_minutes);
  setValue("settingsDuration", values.block_duration_hours);
  setValue("settingsTimezone", values.timezone);
  setValue("settingsRouterUrl", values.router_base_url);
  setValue("settingsRouterTimeout", values.router_timeout_seconds);
  setChecked("settingsRouterVerify", values.router_verify_tls);

  const ssid = document.getElementById("settingsSsid");
  if (ssid) ssid.value = String(values.mac_auth_ssid_index ?? 0);

  const devices = settings.devices || [];
  const target = document.getElementById("settingsTarget");
  if (target) {
    target.innerHTML = devices
      .map(
        (device) =>
          `<option value="${escapeHtml(device.key)}">${escapeHtml(device.name)}</option>`
      )
      .join("");
    target.value = values.target_device;
  }

  const monitored = document.getElementById("settingsMonitored");
  if (monitored) {
    const selected = new Set(values.monitored_devices || []);
    monitored.innerHTML = devices
      .map(
        (device) => `
          <label class="device-check">
            <input type="checkbox" name="settingsMonitoredCheck" value="${escapeHtml(
              device.key
            )}" ${selected.has(device.key) ? "checked" : ""}>
            <span class="device-check__body">
              <strong>${escapeHtml(device.name)}</strong>
              <small>${escapeHtml(device.mac)}</small>
            </span>
          </label>
        `
      )
      .join("");
  }

  const readonly = settings.readonly || {};
  const labels = {
    web_host: "Host web",
    web_port: "Puerto web",
    database_path: "Base de datos SQLite",
    log_path: "Archivo de logs",
    log_level: "Nivel de logs",
    dashboard_pin_enabled: "PIN del dashboard",
    router_password_configured: "Contraseña del router",
  };
  const dl = document.getElementById("settingsReadonly");
  if (dl) {
    dl.innerHTML = Object.entries(labels)
      .map(([key, label]) => {
        let value = readonly[key];
        if (typeof value === "boolean") value = value ? "Configurado" : "No configurado";
        return `<div><dt>${escapeHtml(label)}</dt><dd>${escapeHtml(value ?? "—")}</dd></div>`;
      })
      .join("");
  }
  setText(
    "settingsStatus",
    settings.meta?.using_sqlite_overrides
      ? "Usando overrides guardados en SQLite."
      : "Usando los valores iniciales de config.yaml."
  );
}

async function loadSettings() {
  try {
    const data = await apiFetch("/api/settings");
    renderSettings(data.settings);
  } catch (error) {
    toast(`No se pudo cargar la configuración: ${error.message}`, "error");
  }
}

function collectSettingsValues() {
  const target = document.getElementById("settingsTarget")?.value || "";
  const monitored = [
    ...document.querySelectorAll('input[name="settingsMonitoredCheck"]:checked'),
  ].map((input) => input.value);
  if (target && !monitored.includes(target)) monitored.unshift(target);
  if (!monitored.length) {
    throw new Error("Selecciona al menos un dispositivo monitoreado.");
  }
  const interval = Number(document.getElementById("settingsInterval")?.value);
  if (!Number.isInteger(interval) || interval < 1 || interval > 1440) {
    throw new Error("La verificación debe ser un entero entre 1 y 1440 minutos.");
  }
  const duration = Number(document.getElementById("settingsDuration")?.value);
  if (!Number.isFinite(duration) || duration < 0.1 || duration > 168) {
    throw new Error("La duración debe estar entre 0.1 y 168 horas.");
  }
  const timeout = Number(document.getElementById("settingsRouterTimeout")?.value);
  if (!Number.isFinite(timeout) || timeout < 5 || timeout > 120) {
    throw new Error("El timeout debe estar entre 5 y 120 segundos.");
  }
  const timezone = (document.getElementById("settingsTimezone")?.value || "").trim();
  if (!timezone) throw new Error("Indica la zona horaria IANA.");
  return {
    automation_enabled: Boolean(document.getElementById("settingsAutomationEnabled")?.checked),
    automation_dry_run: Boolean(document.getElementById("settingsDryRun")?.checked),
    check_interval_minutes: interval,
    block_duration_hours: duration,
    target_device: target,
    monitored_devices: monitored,
    timezone,
    mac_auth_ssid_index: Number(document.getElementById("settingsSsid")?.value || 0),
    router_base_url: (document.getElementById("settingsRouterUrl")?.value || "").trim(),
    router_verify_tls: Boolean(document.getElementById("settingsRouterVerify")?.checked),
    router_timeout_seconds: timeout,
  };
}

async function saveSettings() {
  const actor = (document.getElementById("settingsActor")?.value || "").trim();
  if (!actor) {
    toast("Debes indicar tu nombre para auditar la configuración.", "error");
    return;
  }
  let values;
  try {
    values = collectSettingsValues();
  } catch (error) {
    toast(error.message, "error");
    return;
  }
  const button = document.getElementById("saveSettingsBtn");
  if (button) {
    button.disabled = true;
    button.textContent = "Guardando…";
  }
  try {
    const data = await apiFetch("/api/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ actor, values }),
    });
    rememberSectionActor("settingsActor");
    renderSettings(data.settings);
    toast(data.message || "Configuración guardada.", "success");
    setText(
      "settingsStatus",
      data.changed?.length
        ? `Aplicado: ${data.changed.join(", ")}`
        : "Sin cambios efectivos."
    );
    await loadDashboard();
  } catch (error) {
    toast(`No se pudo guardar la configuración: ${error.message}`, "error");
  } finally {
    if (button) {
      button.disabled = false;
      button.textContent = "Guardar y aplicar";
    }
  }
}

async function resetSettings() {
  const actor = (document.getElementById("settingsActor")?.value || "").trim();
  if (!actor) {
    toast("Debes indicar tu nombre para auditar el restablecimiento.", "error");
    return;
  }
  if (
    !window.confirm(
      "Se descartarán los cambios guardados en SQLite y se usarán los valores de config.yaml. ¿Continuar?"
    )
  ) {
    return;
  }
  const button = document.getElementById("resetSettingsBtn");
  if (button) {
    button.disabled = true;
    button.textContent = "Restableciendo…";
  }
  try {
    const data = await apiFetch("/api/settings", {
      method: "DELETE",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ actor }),
    });
    rememberSectionActor("settingsActor");
    renderSettings(data.settings);
    toast(data.message || "Configuración restablecida.", "success");
    await loadDashboard();
  } catch (error) {
    toast(`No se pudo restablecer la configuración: ${error.message}`, "error");
  } finally {
    if (button) {
      button.disabled = false;
      button.textContent = "Restablecer config.yaml";
    }
  }
}

/* ------------------------------------------------------------------ */
/* Bloqueos y desbloqueos                                             */
/* ------------------------------------------------------------------ */
function switchTab(tabId) {
  document.querySelectorAll(".tab").forEach((tab) => {
    tab.classList.toggle("is-active", tab.dataset.tab === tabId);
  });
  document.querySelectorAll(".tab-panel").forEach((panel) => {
    panel.classList.toggle("is-active", panel.id === tabId);
  });
  localStorage.setItem("dashboardTab", tabId);
  if (tabId === "tab-configuracion") loadSettings();
  if (tabId === "tab-tablet" && state.macDeviceKey) {
    loadMacManagement(state.macDeviceKey, { silent: true });
  }
  window.setTimeout(() => {
    Object.values(state.charts).forEach((chart) => {
      try {
        chart.resize();
      } catch (error) {
        /* noop */
      }
    });
  }, 30);
}

function setDialogOpen(dialogId, open) {
  const dialog = document.getElementById(dialogId);
  if (!dialog) return;
  if (open) {
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.setAttribute("open", "open");
  } else if (typeof dialog.close === "function") {
    dialog.close();
  } else {
    dialog.removeAttribute("open");
  }
}

function setActorField(id, value) {
  const field = document.getElementById(id);
  if (field) field.value = value || "";
}

function getSavedActor() {
  return localStorage.getItem("actorName") || "";
}

function getSectionActor(preferredId = "parentalActor") {
  const value = (document.getElementById(preferredId)?.value || "").trim();
  return value || getSavedActor();
}

function syncActorInputs() {
  const saved = getSavedActor();
  ACTOR_FIELDS.forEach((id) => {
    const field = document.getElementById(id);
    if (field && !field.value) field.value = saved;
  });
}

function rememberSectionActor(id) {
  const value = (document.getElementById(id)?.value || "").trim();
  if (!value) return;
  localStorage.setItem("actorName", value);
  ACTOR_FIELDS.forEach((otherId) => {
    const field = document.getElementById(otherId);
    if (field && !field.value) field.value = value;
  });
}

function setDurationInputState(radioName, inputId) {
  const selected = document.querySelector(`input[name="${radioName}"]:checked`);
  const input = document.getElementById(inputId);
  if (input) input.disabled = !selected || selected.value === "rest_of_day";
}

function getDurationPayload(radioName, inputId) {
  const selected = document.querySelector(`input[name="${radioName}"]:checked`);
  const mode = selected ? selected.value : "minutes";
  if (mode === "rest_of_day") return { duration_mode: "rest_of_day" };
  const raw = document.getElementById(inputId)?.value;
  const minutes = Number(raw);
  if (!Number.isInteger(minutes) || minutes < 1 || minutes > 1440) {
    throw new Error("Los minutos deben ser un número entero entre 1 y 1440.");
  }
  return { duration_mode: "minutes", minutes };
}

function durationText(payload) {
  return payload.duration_mode === "rest_of_day"
    ? "por el resto del día"
    : `por ${payload.minutes} minutos`;
}

async function refreshConnectivity() {
  const badge = document.getElementById("blockConnectivityBadge");
  const text = document.getElementById("blockConnectivityText");
  const recheck = document.getElementById("recheckConnectivityBtn");
  const box = document.getElementById("blockConnectivity");

  if (badge) {
    badge.textContent = "Verificando…";
    badge.className = "badge badge--neutral";
  }
  if (text) text.textContent = "Consultando el estado de los dispositivos…";
  if (recheck) recheck.disabled = true;
  if (box) box.className = "connectivity";

  try {
    const data = await apiFetch("/api/connectivity");
    const devices = Object.values(data.devices || {});
    const online = devices.filter((device) => device.connected);
    const offline = devices.filter((device) => !device.connected);
    if (badge) {
      badge.textContent = `${online.length}/${devices.length} conectados`;
      badge.className = data.both_connected ? "badge badge--success" : "badge badge--warning";
    }
    if (text) {
      const onlineText = online.length
        ? `Conectados: ${online.map((device) => device.name).join(", ")}.`
        : "Ningún dispositivo registrado está conectado.";
      const offlineText = offline.length
        ? ` Sin conexión: ${offline.map((device) => device.name).join(", ")}.`
        : "";
      text.textContent = `${onlineText}${offlineText} Puedes bloquear de todos modos.`;
    }
    if (box) {
      box.className = data.both_connected
        ? "connectivity connectivity--ok"
        : "connectivity";
    }
  } catch (error) {
    if (badge) {
      badge.textContent = "Error";
      badge.className = "badge badge--danger";
    }
    if (text) text.textContent = `No se pudo verificar: ${error.message}`;
    if (box) box.className = "connectivity connectivity--bad";
  } finally {
    if (recheck) recheck.disabled = false;
  }
}

function openBlockDialog(deviceKeys = null) {
  if (!state.data) {
    toast("Espera a que cargue el dashboard.", "error");
    return;
  }
  let preselected = Array.isArray(deviceKeys) ? deviceKeys : [];
  if (!preselected.length) {
    const target = state.data.status?.automation?.target_device;
    if (target && !activeBlockForDevice(deviceByKey(target))) preselected = [target];
  }
  renderDeviceCheckGrid("blockDeviceGrid", { selected: preselected, only: "all" });
  setActorField("blockActor", getSavedActor());
  const reason = document.getElementById("blockReason");
  if (reason) reason.value = "";
  const minutes = document.getElementById("blockMinutes");
  const defaultMinutes = state.data?.meta?.block_duration_minutes || 120;
  if (minutes) minutes.value = defaultMinutes;
  const minuteRadio = document.querySelector('input[name="blockDurationMode"][value="minutes"]');
  if (minuteRadio) minuteRadio.checked = true;
  setDurationInputState("blockDurationMode", "blockMinutes");
  setDialogOpen("blockDialog", true);
  refreshConnectivity();
  window.setTimeout(() => document.getElementById("blockActor")?.focus(), 60);
}

function closeBlockDialog() {
  setDialogOpen("blockDialog", false);
}

async function submitBlock(event) {
  event.preventDefault();
  const actor = (document.getElementById("blockActor")?.value || "").trim();
  const reason = (document.getElementById("blockReason")?.value || "").trim();
  if (!actor) {
    toast("Debes indicar tu nombre para poder auditar el bloqueo.", "error");
    return;
  }
  const deviceKeys = getCheckedDeviceKeys("blockDeviceGrid");
  if (!deviceKeys.length) {
    toast("Selecciona al menos un dispositivo para bloquear.", "error");
    return;
  }
  let duration;
  try {
    duration = getDurationPayload("blockDurationMode", "blockMinutes");
  } catch (error) {
    toast(error.message, "error");
    return;
  }
  const names = deviceKeys.map((key) => deviceName(key)).join(", ");
  if (!window.confirm(`Se bloqueará ${names} ${durationText(duration)}. ¿Continuar?`)) return;

  const button = document.getElementById("confirmBlockBtn");
  if (button) {
    button.disabled = true;
    button.textContent = "Procesando…";
  }
  try {
    const data = await apiFetch("/api/block-now", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ actor, reason: reason || null, device_keys: deviceKeys, ...duration }),
    });
    localStorage.setItem("actorName", actor);
    closeBlockDialog();
    toast(data.message || "Dispositivos bloqueados.", "success");
    await loadDashboard();
  } catch (error) {
    toast(`No se pudo bloquear: ${error.message}`, "error");
  } finally {
    if (button) {
      button.disabled = false;
      button.textContent = "Bloquear seleccionados";
    }
  }
}

const UNBLOCK_BAND_LABELS = {
  pending: "Pendiente",
  working: "Procesando…",
  verifying: "Verificando…",
  retrying: "Reintentando…",
  verified: "Verificado",
  error: "Error",
  router: "Error del router",
  "validación": "Error de validación",
};

function renderUnblockBands(bands) {
  const ids = {
    "2.4G": "unblockBand24",
    "5G": "unblockBand5",
    auditoria: "unblockBandAudit",
  };
  Object.entries(ids).forEach(([band, id]) => {
    const label = document.getElementById(id);
    const item = label?.closest("li");
    const value = bands?.[band] || "pending";
    if (item) item.dataset.state = value;
    if (label) label.textContent = UNBLOCK_BAND_LABELS[value] || value;
  });
}

function setUnblockFormRunning(running) {
  state.unblockRunning = running;
  const form = document.getElementById("unblockForm");
  if (form) {
    form.querySelectorAll("input, textarea, select, button").forEach((element) => {
      element.disabled = running;
    });
  }
  if (!running) {
    setDurationInputState("unblockDurationMode", "unblockMinutes");
  }
  const button = document.getElementById("confirmUnblockBtn");
  if (button) {
    button.disabled = running;
    button.textContent = running ? "Desbloqueando…" : "Confirmar desbloqueo";
  }
}

function resetUnblockProgress() {
  state.unblockJobId = null;
  const panel = document.getElementById("unblockProgress");
  const fill = document.getElementById("unblockProgressFill");
  const percent = document.getElementById("unblockProgressPercent");
  const title = document.getElementById("unblockProgressTitle");
  const bar = document.getElementById("unblockProgressBar");
  const steps = document.getElementById("unblockProgressSteps");
  const error = document.getElementById("unblockProgressError");
  if (panel) {
    panel.hidden = true;
    panel.classList.remove("unblock-progress--error", "unblock-progress--success");
  }
  if (fill) fill.style.width = "0%";
  if (percent) percent.textContent = "0%";
  if (title) title.textContent = "Iniciando desbloqueo verificado…";
  if (bar) bar.setAttribute("aria-valuenow", "0");
  if (steps) steps.innerHTML = "";
  if (error) {
    error.hidden = true;
    error.textContent = "";
  }
  renderUnblockBands({});
  setUnblockFormRunning(false);
}

function renderUnblockJob(job) {
  const panel = document.getElementById("unblockProgress");
  if (!panel || !job) return;
  panel.hidden = false;
  const percentValue = Math.max(0, Math.min(100, Number(job.percent) || 0));
  const fill = document.getElementById("unblockProgressFill");
  const percent = document.getElementById("unblockProgressPercent");
  const title = document.getElementById("unblockProgressTitle");
  const bar = document.getElementById("unblockProgressBar");
  const steps = document.getElementById("unblockProgressSteps");
  const error = document.getElementById("unblockProgressError");
  if (fill) fill.style.width = `${percentValue}%`;
  if (percent) percent.textContent = `${percentValue}%`;
  if (bar) bar.setAttribute("aria-valuenow", String(percentValue));
  if (title) title.textContent = job.message || "Desbloqueo en curso…";
  renderUnblockBands(job.bands);
  if (steps) {
    steps.innerHTML = (job.steps || [])
      .slice(-9)
      .map((step) => `<li>${escapeHtml(step.message || "")}</li>`)
      .join("");
  }
  const errorText = job.status === "error" ? job.error || job.message || "Error" : "";
  panel.classList.toggle("unblock-progress--error", job.status === "error");
  panel.classList.toggle("unblock-progress--success", job.status === "success");
  if (error) {
    error.hidden = !errorText;
    error.textContent = errorText;
  }
}

async function followUnblockJob(jobId) {
  for (let attempt = 0; attempt < 1000; attempt += 1) {
    const data = await apiFetch(`/api/unblock/jobs/${encodeURIComponent(jobId)}`);
    const job = data.job;
    renderUnblockJob(job);
    if (job.status !== "running") return job;
    await wait(600);
  }
  throw new Error(
    "El desbloqueo tardó más de 10 minutos. Revisa el estado del router antes de reintentar."
  );
}

function openUnblockDialog(deviceKeys = null) {
  if (state.unblockRunning) {
    toast("Hay un desbloqueo en curso; espera a que termine.", "error");
    return;
  }
  if (!state.data) {
    toast("Espera a que cargue el dashboard.", "error");
    return;
  }
  let preselected = Array.isArray(deviceKeys) ? deviceKeys : [];
  if (!preselected.length) {
    preselected = (state.data.status?.active_blocks || [])
      .map((block) => block.mac)
      .map(
        (mac) =>
          currentDevices().find((device) => normalizedMac(device.mac) === normalizedMac(mac))
            ?.key
      )
      .filter(Boolean);
  }
  if (!preselected.length) {
    const target = state.data.status?.automation?.target_device;
    if (target) preselected = [target];
  }
  renderDeviceCheckGrid("unblockDeviceGrid", { selected: preselected, only: "all" });
  setActorField("dialogActor", getSavedActor());
  const reason = document.getElementById("dialogReason");
  if (reason) reason.value = "";
  const restRadio = document.querySelector('input[name="unblockDurationMode"][value="rest_of_day"]');
  if (restRadio) restRadio.checked = true;
  resetUnblockProgress();
  setDialogOpen("unblockDialog", true);
  window.setTimeout(() => document.getElementById("dialogActor")?.focus(), 60);
}

function closeUnblockDialog() {
  if (state.unblockRunning) {
    toast("El desbloqueo está en curso; espera a que termine.", "error");
    return;
  }
  setDialogOpen("unblockDialog", false);
}

async function submitUnblock(event) {
  event.preventDefault();
  if (state.unblockRunning) return;
  const actor = (document.getElementById("dialogActor")?.value || "").trim();
  const reason = (document.getElementById("dialogReason")?.value || "").trim();
  if (!actor) {
    toast("Debes indicar tu nombre para poder auditar el desbloqueo.", "error");
    return;
  }
  const deviceKeys = getCheckedDeviceKeys("unblockDeviceGrid");
  if (!deviceKeys.length) {
    toast("Selecciona al menos un dispositivo para desbloquear.", "error");
    return;
  }
  let duration;
  try {
    duration = getDurationPayload("unblockDurationMode", "unblockMinutes");
  } catch (error) {
    toast(error.message, "error");
    return;
  }
  const names = deviceKeys.map((key) => deviceName(key)).join(", ");
  if (
    !window.confirm(
      `Se levantará el bloqueo de ${names} y la automatización se pausará ${durationText(
        duration
      )}. El desbloqueo se verificará en 2.4 GHz y 5 GHz. ¿Continuar?`
    )
  ) {
    return;
  }

  resetUnblockProgress();
  const panel = document.getElementById("unblockProgress");
  if (panel) {
    panel.hidden = false;
    panel.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }
  setUnblockFormRunning(true);
  renderUnblockJob({
    status: "running",
    percent: 2,
    message: "Iniciando desbloqueo verificado…",
    bands: { "2.4G": "pending", "5G": "pending", auditoria: "pending" },
    steps: [{ percent: 2, message: "Iniciando desbloqueo verificado…" }],
  });

  try {
    const data = await apiFetch("/api/unblock", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        actor,
        reason: reason || null,
        device_keys: deviceKeys,
        async: true,
        ...duration,
      }),
    });
    const started = data.job;
    state.unblockJobId = started?.job_id || null;
    if (started) renderUnblockJob(started);
    if (!state.unblockJobId) {
      throw new Error("El servidor no devolvió un identificador de desbloqueo.");
    }
    const finalJob = await followUnblockJob(state.unblockJobId);
    renderUnblockJob(finalJob);
    localStorage.setItem("actorName", actor);
    if (finalJob.status === "success") {
      setUnblockFormRunning(false);
      await wait(650);
      setDialogOpen("unblockDialog", false);
      toast(
        finalJob.result?.message ||
          "Desbloqueo completado y verificado en 2.4 GHz y 5 GHz.",
        "success"
      );
      await loadDashboard();
      return;
    }
    setUnblockFormRunning(false);
    toast(
      `No se pudo desbloquear: ${finalJob.error || finalJob.message || "error desconocido"}`,
      "error"
    );
  } catch (error) {
    setUnblockFormRunning(false);
    const currentPanel = document.getElementById("unblockProgress");
    const errorBox = document.getElementById("unblockProgressError");
    const title = document.getElementById("unblockProgressTitle");
    const percent = document.getElementById("unblockProgressPercent");
    const bar = document.getElementById("unblockProgressBar");
    const fill = document.getElementById("unblockProgressFill");
    if (currentPanel) {
      currentPanel.hidden = false;
      currentPanel.classList.add("unblock-progress--error");
    }
    if (title) title.textContent = "No se pudo completar el desbloqueo";
    if (percent) percent.textContent = "100%";
    if (bar) bar.setAttribute("aria-valuenow", "100");
    if (fill) fill.style.width = "100%";
    if (errorBox) {
      errorBox.hidden = false;
      errorBox.textContent = error.message;
    }
    toast(`No se pudo desbloquear: ${error.message}`, "error");
  }
}

/* ------------------------------------------------------------------ */
/* Edición del bloqueo activo                                         */
/* ------------------------------------------------------------------ */
function toDatetimeLocalValue(value) {
  const match = String(value || "").match(
    /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/
  );
  return match ? `${match[1]}-${match[2]}-${match[3]}T${match[4]}:${match[5]}` : "";
}

function updateEditBlockModeState() {
  const selected = document.querySelector('input[name="editBlockMode"]:checked');
  const mode = selected ? selected.value : "minutes";
  const minutes = document.getElementById("editBlockMinutes");
  const datetime = document.getElementById("editBlockDateTime");
  if (minutes) minutes.disabled = mode !== "minutes";
  if (datetime) datetime.disabled = mode !== "datetime";
}

function openEditBlockDialog(mode = "minutes", blockId = null) {
  const blocks = state.data?.status?.active_blocks || [];
  const active =
    (blockId && blocks.find((block) => Number(block.id) === Number(blockId))) ||
    state.data?.status?.active_block;
  if (!active) {
    toast("No hay un bloqueo activo para editar.", "error");
    return;
  }
  state.editingBlockId = Number(active.id);
  setActorField("editBlockActor", getSavedActor());
  const reason = document.getElementById("editBlockReason");
  if (reason) reason.value = "";
  setText(
    "editBlockCurrent",
    `${active.device_name || "Dispositivo"} · fin actual: ${
      active.planned_end_at_local || "—"
    } · ${formatRemaining(active.remaining_seconds)}.`
  );
  const radio = document.querySelector(
    `input[name="editBlockMode"][value="${mode}"]`
  );
  if (radio) radio.checked = true;
  const datetime = document.getElementById("editBlockDateTime");
  if (datetime) datetime.value = toDatetimeLocalValue(active.planned_end_at_local);
  updateEditBlockModeState();
  setDialogOpen("editBlockDialog", true);
  window.setTimeout(() => document.getElementById("editBlockActor")?.focus(), 60);
}

function closeEditBlockDialog() {
  setDialogOpen("editBlockDialog", false);
}

async function submitEditBlock(event) {
  event.preventDefault();
  const blocks = state.data?.status?.active_blocks || [];
  const active =
    blocks.find((block) => Number(block.id) === Number(state.editingBlockId)) ||
    state.data?.status?.active_block;
  if (!active) {
    toast("No hay un bloqueo activo para editar.", "error");
    closeEditBlockDialog();
    return;
  }
  const actor = (document.getElementById("editBlockActor")?.value || "").trim();
  const reason = (document.getElementById("editBlockReason")?.value || "").trim();
  if (!actor) {
    toast("Debes indicar tu nombre para auditar el cambio.", "error");
    return;
  }
  const selected = document.querySelector('input[name="editBlockMode"]:checked');
  const mode = selected ? selected.value : "minutes";
  const payload = { actor, reason: reason || null, mode };
  if (mode === "minutes") {
    const minutes = Number(document.getElementById("editBlockMinutes")?.value);
    if (!Number.isInteger(minutes) || minutes < 1 || minutes > 10080) {
      toast("Los minutos deben ser un entero entre 1 y 10080.", "error");
      return;
    }
    payload.minutes = minutes;
  } else if (mode === "datetime") {
    const raw = document.getElementById("editBlockDateTime")?.value || "";
    if (!raw) {
      toast("Debes elegir la fecha y hora de desbloqueo.", "error");
      return;
    }
    payload.end_at_local = raw;
  }
  const confirmation =
    mode === "now"
      ? "Se terminará el bloqueo ahora y se aplicará el cooldown normal. ¿Continuar?"
      : "Se cambiará la hora de fin del bloqueo. ¿Continuar?";
  if (!window.confirm(confirmation)) return;

  const button = document.getElementById("confirmEditBlockBtn");
  if (button) {
    button.disabled = true;
    button.textContent = "Aplicando…";
  }
  try {
    const data = await apiFetch(`/api/block/${active.id}/edit`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    localStorage.setItem("actorName", actor);
    closeEditBlockDialog();
    toast(data.message || "Bloqueo actualizado.", "success");
    await loadDashboard();
  } catch (error) {
    toast(`No se pudo actualizar el bloqueo: ${error.message}`, "error");
  } finally {
    if (button) {
      button.disabled = false;
      button.textContent = "Aplicar cambio";
    }
  }
}

/* ------------------------------------------------------------------ */
/* Reglas parentales                                                  */
/* ------------------------------------------------------------------ */
function parseTimeInput(value) {
  const raw = String(value || "").trim();
  if (!raw) return null;
  if (raw === "24:00") return 1440;
  const match = raw.match(/^(\d{1,2}):(\d{2})$/);
  if (!match) return null;
  const hour = Number(match[1]);
  const minute = Number(match[2]);
  if (hour < 0 || hour > 23 || minute < 0 || minute > 59) return null;
  return hour * 60 + minute;
}

function minuteToTime(value, allow24 = false) {
  const minute = Math.max(0, Math.min(allow24 ? 1440 : 1439, Number(value) || 0));
  if (allow24 && minute >= 1440) return "24:00";
  return `${String(Math.floor(minute / 60)).padStart(2, "0")}:${String(
    minute % 60
  ).padStart(2, "0")}`;
}

function updateRuleRangeHint() {
  const start = parseTimeInput(document.getElementById("ruleStartTime")?.value);
  const end = parseTimeInput(document.getElementById("ruleEndTime")?.value);
  const hint = document.getElementById("ruleRangeHint");
  if (!hint) return;
  if (start === null || end === null) {
    hint.textContent = "Escribe una hora válida, por ejemplo 22:00.";
    return;
  }
  if (start === end) {
    hint.textContent = "El inicio y el fin no pueden ser iguales.";
    return;
  }
  if (start < end) {
    hint.textContent = `La regla se aplica de ${minuteToTime(start)} a ${minuteToTime(
      end,
      true
    )}.`;
  } else {
    hint.textContent = `La regla cruza medianoche: de ${minuteToTime(
      start
    )} a ${minuteToTime(end, true)} del día siguiente.`;
  }
}

function setRuleRange(start, end) {
  const startRange = document.getElementById("ruleStartRange");
  const endRange = document.getElementById("ruleEndRange");
  const startInput = document.getElementById("ruleStartTime");
  const endInput = document.getElementById("ruleEndTime");
  if (startRange) startRange.value = String(start);
  if (endRange) endRange.value = String(end);
  if (startInput) startInput.value = minuteToTime(start);
  if (endInput) endInput.value = minuteToTime(end, true);
  updateRuleRangeHint();
}

function renderRuleDevices(selectedKeys, lockedKeys = [], hintText = null) {
  const container = document.getElementById("ruleDevices");
  if (!container) return;
  const selected = new Set(selectedKeys);
  const locked = new Set(lockedKeys);
  const devices = currentDevices();
  container.innerHTML =
    devices
      .map((device) =>
        deviceCheckHtml(device, {
          checked: selected.has(device.key),
          disabled: locked.has(device.key),
        })
      )
      .join("") || '<p class="empty">No hay dispositivos registrados.</p>';
  const hint = document.getElementById("ruleDeviceHint");
  if (hint) {
    hint.textContent =
      hintText ||
      (locked.size
        ? "Los dispositivos de una regla existente no se cambian al editar. Para otro equipo, crea una regla nueva."
        : "Puedes seleccionar varios dispositivos: se crearán y agruparán en una sola regla parental.");
  }
}

function openRuleDialog(ruleId = null, preselectedKeys = null, groupKey = null) {
  const groups = state.parental?.groups || [];
  const group = groupKey
    ? groups.find((item) => item.group_key === groupKey) || null
    : null;
  const rule = group
    ? null
    : (state.parental?.rules || []).find(
        (item) => Number(item.id) === Number(ruleId)
      );
  state.ruleEditingId = rule ? Number(rule.id) : null;
  state.ruleEditingGroup = group ? group.group_key : null;
  const base = group || rule;
  const deviceCount = group ? group.device_count : rule ? 1 : 0;
  setText(
    "ruleDialogTitle",
    base
      ? group && deviceCount > 1
        ? `Editar regla (${deviceCount} dispositivos)`
        : "Editar regla"
      : "Nueva regla"
  );
  const idField = document.getElementById("ruleId");
  if (idField) idField.value = rule ? String(rule.id) : "";
  const name = document.getElementById("ruleName");
  if (name) name.value = base ? base.name : "";
  const enabled = document.getElementById("ruleEnabled");
  if (enabled) enabled.checked = base ? Boolean(base.enabled) : true;
  const selected = group
    ? (group.rules || []).map((item) => item.device_key)
    : rule
    ? [rule.device_key]
    : Array.isArray(preselectedKeys)
    ? preselectedKeys
    : [];
  const locked = group
    ? []
    : rule
    ? [rule.device_key]
    : [];
  const hint = group
    ? `Esta regla agrupa ${group.device_count} dispositivo(s). Puedes agregar o quitar dispositivos; el nombre, los días, el horario y el estado se aplican a todos. Las omisiones se gestionan por equipo en el desplegable.`
    : rule
    ? "Al editar, el dispositivo de la regla no se cambia. Para otro equipo, crea una regla nueva."
    : null;
  renderRuleDevices(selected, locked, hint);
  document.querySelectorAll('input[name="ruleDay"]').forEach((input) => {
    input.checked = base ? (base.days || []).includes(Number(input.value)) : false;
  });
  setRuleRange(
    base ? Number(base.start_minute) : 1320,
    base ? Number(base.end_minute) : 1380
  );
  const actor = document.getElementById("ruleActor");
  if (actor) actor.value = getSectionActor();
  setDialogOpen("ruleDialog", true);
  window.setTimeout(() => document.getElementById("ruleName")?.focus(), 60);
}

function closeRuleDialog() {
  state.ruleEditingId = null;
  state.ruleEditingGroup = null;
  setDialogOpen("ruleDialog", false);
}

async function submitRule(event) {
  event.preventDefault();
  const actor = (document.getElementById("ruleActor")?.value || "").trim();
  if (!actor) {
    toast("Debes indicar tu nombre para auditar la regla.", "error");
    return;
  }
  const name = (document.getElementById("ruleName")?.value || "").trim();
  if (!name) {
    toast("El nombre de la regla no puede estar vacío.", "error");
    return;
  }
  const deviceKeys = [
    ...document.querySelectorAll('#ruleDevices input[type="checkbox"]:checked'),
  ].map((input) => input.value);
  if (!deviceKeys.length) {
    toast("Selecciona al menos un dispositivo.", "error");
    return;
  }
  const days = Array.from(
    document.querySelectorAll('input[name="ruleDay"]:checked')
  ).map((input) => Number(input.value));
  if (!days.length) {
    toast("Selecciona al menos un día.", "error");
    return;
  }
  const start = parseTimeInput(document.getElementById("ruleStartTime")?.value);
  const end = parseTimeInput(document.getElementById("ruleEndTime")?.value);
  if (start === null || end === null) {
    toast("Las horas deben tener formato HH:MM; para medianoche usa 24:00.", "error");
    return;
  }
  if (start === end) {
    toast("La hora de inicio y fin no pueden ser iguales.", "error");
    return;
  }
  const editing = state.ruleEditingId;
  const editingGroup = state.ruleEditingGroup;
  const payload = {
    actor,
    name,
    days,
    start_minute: start,
    end_minute: end,
    enabled: Boolean(document.getElementById("ruleEnabled")?.checked),
  };
  if (editingGroup) {
    payload.device_keys = deviceKeys;
  } else if (editing) {
    payload.device_key = deviceKeys[0];
  } else {
    payload.device_keys = deviceKeys;
  }

  const button = document.getElementById("saveRuleBtn");
  if (button) {
    button.disabled = true;
    button.textContent = "Guardando…";
  }
  try {
    const data = await apiFetch(
      editingGroup
        ? `/api/parental/groups/${encodeURIComponent(editingGroup)}`
        : editing
        ? `/api/parental/rules/${editing}`
        : "/api/parental/rules",
      {
        method: editingGroup || editing ? "PUT" : "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      }
    );
    rememberSectionActor("ruleActor");
    closeRuleDialog();
    const syncError = data.sync_error ?? data.rule?.sync_error;
    if (syncError) {
      toast(`Regla guardada, pero el router falló: ${syncError}`, "error");
    } else if (editingGroup) {
      toast(
        `Regla actualizada para ${data.count || deviceKeys.length} dispositivo(s).`,
        "success"
      );
    } else if (editing) {
      toast("Regla actualizada.", "success");
    } else {
      toast(
        `Regla creada para ${data.count || deviceKeys.length} dispositivo(s).`,
        "success"
      );
    }
    await loadDashboard();
    await loadSettings();
  } catch (error) {
    toast(`No se pudo guardar la regla: ${error.message}`, "error");
  } finally {
    if (button) {
      button.disabled = false;
      button.textContent = "Guardar regla";
    }
  }
}

async function toggleRuleSkip(ruleId, skip) {
  const actor = getSectionActor();
  if (!actor) {
    toast("Escribe tu nombre en el panel parental antes de cambiar una regla.", "error");
    return;
  }
  try {
    const data = await apiFetch(`/api/parental/rules/${ruleId}/skip`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ actor, skip }),
    });
    rememberSectionActor("parentalActor");
    if (data.rule?.sync_error) {
      toast(`Regla guardada, pero el router falló: ${data.rule.sync_error}`, "error");
    } else {
      toast(skip ? "Regla omitida por hoy." : "Regla reactivada por hoy.", "success");
    }
    await loadDashboard();
  } catch (error) {
    toast(`No se pudo actualizar la regla: ${error.message}`, "error");
  }
}

function findParentalGroup(groupKey) {
  return (state.parental?.groups || []).find(
    (group) => group.group_key === groupKey
  );
}

async function toggleGroupSkip(groupKey, skip) {
  const actor = getSectionActor();
  if (!actor) {
    toast("Escribe tu nombre en el panel parental antes de cambiar una regla.", "error");
    return;
  }
  try {
    const data = await apiFetch(
      `/api/parental/groups/${encodeURIComponent(groupKey)}/skip`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ actor, skip }),
      }
    );
    rememberSectionActor("parentalActor");
    if (data.sync_error) {
      toast(`Regla guardada, pero el router falló: ${data.sync_error}`, "error");
    } else {
      toast(
        skip
          ? "Regla omitida hoy para todos sus dispositivos."
          : "Regla reactivada hoy para todos sus dispositivos.",
        "success"
      );
    }
    await loadDashboard();
  } catch (error) {
    toast(`No se pudo actualizar la regla: ${error.message}`, "error");
  }
}

async function deleteRuleGroup(groupKey) {
  const actor = getSectionActor();
  if (!actor) {
    toast("Escribe tu nombre en el panel parental antes de eliminar una regla.", "error");
    return;
  }
  const group = findParentalGroup(groupKey);
  const detail = group
    ? `“${group.name}” (${group.device_count} dispositivo(s))`
    : "esta regla parental";
  if (
    !window.confirm(
      `¿Eliminar ${detail}? Esta acción no se puede deshacer.`
    )
  ) {
    return;
  }
  try {
    const data = await apiFetch(
      `/api/parental/groups/${encodeURIComponent(groupKey)}`,
      {
        method: "DELETE",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ actor }),
      }
    );
    rememberSectionActor("parentalActor");
    state.expandedParentalGroups.delete(groupKey);
    if (data.sync_error) {
      toast(`Regla eliminada, pero el router falló: ${data.sync_error}`, "error");
    } else {
      toast("Regla eliminada.", "success");
    }
    await loadDashboard();
    await loadSettings();
  } catch (error) {
    toast(`No se pudo eliminar la regla: ${error.message}`, "error");
  }
}

/* ------------------------------------------------------------------ */
/* Carga principal                                                    */
/* ------------------------------------------------------------------ */
async function loadDashboard() {
  if (state.loading) return;
  state.loading = true;
  const refreshBtn = document.getElementById("refreshBtn");
  if (refreshBtn) refreshBtn.disabled = true;

  try {
    const data = await apiFetch("/api/dashboard");
    state.data = data;
    renderStatus(data.status, data);
    renderSchedule(data.schedule);
    renderCharts(data.charts);
    renderBlocks(data.recent_blocks || []);
    renderEvents(data.recent_events || []);
    renderParental(data.parental);
    renderDevicesTab(data);

    const devices = Object.values(data.status?.devices || {});
    syncMacDeviceSelect(devices);
    if (data.mac_management && data.mac_management.device_key === state.macDeviceKey) {
      renderMacManagement(data.mac_management);
    } else if (state.macDeviceKey) {
      loadMacManagement(state.macDeviceKey, { silent: true });
    }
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

/* ------------------------------------------------------------------ */
/* Eventos                                                            */
/* ------------------------------------------------------------------ */
function setup() {
  const refreshBtn = document.getElementById("refreshBtn");
  if (refreshBtn) refreshBtn.addEventListener("click", loadDashboard);

  document.querySelectorAll(".tab").forEach((tab) => {
    tab.addEventListener("click", () => switchTab(tab.dataset.tab));
  });
  const savedTab = localStorage.getItem("dashboardTab");
  if (savedTab && document.getElementById(savedTab)) switchTab(savedTab);

  syncActorInputs();
  ACTOR_FIELDS.forEach((id) => {
    document.getElementById(id)?.addEventListener("change", () => {
      rememberSectionActor(id);
    });
  });

  /* Bloques activos */
  document.getElementById("activeBlocksList")?.addEventListener("click", (event) => {
    const edit = event.target.closest("[data-block-edit]");
    if (edit) {
      openEditBlockDialog(edit.dataset.mode || "minutes", Number(edit.dataset.blockEdit));
    }
  });

  document
    .getElementById("closeEditBlockDialogBtn")
    ?.addEventListener("click", closeEditBlockDialog);
  document
    .getElementById("cancelEditBlockBtn")
    ?.addEventListener("click", closeEditBlockDialog);
  document
    .getElementById("editBlockForm")
    ?.addEventListener("submit", submitEditBlock);
  document.querySelectorAll('input[name="editBlockMode"]').forEach((radio) => {
    radio.addEventListener("change", updateEditBlockModeState);
  });
  document.getElementById("editBlockMinutes")?.addEventListener("focus", () => {
    const radio = document.querySelector('input[name="editBlockMode"][value="minutes"]');
    if (radio) radio.checked = true;
    updateEditBlockModeState();
  });
  document.getElementById("editBlockDateTime")?.addEventListener("focus", () => {
    const radio = document.querySelector('input[name="editBlockMode"][value="datetime"]');
    if (radio) radio.checked = true;
    updateEditBlockModeState();
  });
  updateEditBlockModeState();

  /* Bloquear / desbloquear */
  document.getElementById("openBlockBtn")?.addEventListener("click", () => openBlockDialog());
  document.getElementById("openUnblockBtn")?.addEventListener("click", () => openUnblockDialog());
  document.getElementById("closeBlockDialogBtn")?.addEventListener("click", closeBlockDialog);
  document.getElementById("cancelBlockDialogBtn")?.addEventListener("click", closeBlockDialog);
  document.getElementById("blockForm")?.addEventListener("submit", submitBlock);
  document.getElementById("recheckConnectivityBtn")?.addEventListener("click", refreshConnectivity);
  document.getElementById("closeDialogBtn")?.addEventListener("click", closeUnblockDialog);
  document.getElementById("cancelDialogBtn")?.addEventListener("click", closeUnblockDialog);
  document.getElementById("unblockForm")?.addEventListener("submit", submitUnblock);

  document
    .querySelectorAll('input[name="blockDurationMode"], input[name="unblockDurationMode"]')
    .forEach((radio) => {
      radio.addEventListener("change", () => {
        setDurationInputState("blockDurationMode", "blockMinutes");
        setDurationInputState("unblockDurationMode", "unblockMinutes");
      });
    });
  document.getElementById("blockMinutes")?.addEventListener("focus", () => {
    const radio = document.querySelector('input[name="blockDurationMode"][value="minutes"]');
    if (radio) {
      radio.checked = true;
      setDurationInputState("blockDurationMode", "blockMinutes");
    }
  });
  document.getElementById("unblockMinutes")?.addEventListener("focus", () => {
    const radio = document.querySelector('input[name="unblockDurationMode"][value="minutes"]');
    if (radio) {
      radio.checked = true;
      setDurationInputState("unblockDurationMode", "unblockMinutes");
    }
  });
  setDurationInputState("blockDurationMode", "blockMinutes");
  setDurationInputState("unblockDurationMode", "unblockMinutes");

  /* Dispositivos */
  document.getElementById("discoverDevicesBtn")?.addEventListener("click", openDiscoverDialog);
  document.getElementById("addDeviceBtn")?.addEventListener("click", () => openDeviceDialog());
  document.getElementById("closeDiscoverDialogBtn")?.addEventListener("click", () => {
    setDialogOpen("discoverDialog", false);
  });
  document.getElementById("reloadDiscoverBtn")?.addEventListener("click", loadDiscovery);
  document.getElementById("discoverSearch")?.addEventListener("input", renderDiscovery);
  document.getElementById("discoverResults")?.addEventListener("click", (event) => {
    const button = event.target.closest("[data-discover-add]");
    if (button) addDiscoveredDevice(button);
  });

  document.getElementById("closeDeviceDialogBtn")?.addEventListener("click", () => {
    setDialogOpen("deviceDialog", false);
  });
  document.getElementById("cancelDeviceDialogBtn")?.addEventListener("click", () => {
    setDialogOpen("deviceDialog", false);
  });
  document.getElementById("deviceForm")?.addEventListener("submit", submitDevice);

  document.getElementById("deviceSelectAll")?.addEventListener("change", (event) => {
    const checked = event.target.checked;
    const devices = currentDevices();
    state.selectedDevices = checked
      ? new Set(devices.map((device) => device.key))
      : new Set();
    renderDevicesTab(state.data);
  });

  document.getElementById("devicesBody")?.addEventListener("change", (event) => {
    if (event.target.matches("[data-device-select]")) {
      const key = event.target.dataset.deviceSelect;
      if (event.target.checked) state.selectedDevices.add(key);
      else state.selectedDevices.delete(key);
      renderDevicesTab(state.data);
    }
  });

  document.getElementById("devicesBody")?.addEventListener("click", (event) => {
    const block = event.target.closest("[data-device-block]");
    if (block) {
      openBlockDialog([block.dataset.deviceBlock]);
      return;
    }
    const unblock = event.target.closest("[data-device-unblock]");
    if (unblock) {
      openUnblockDialog([unblock.dataset.deviceUnblock]);
      return;
    }
    const rule = event.target.closest("[data-device-rule]");
    if (rule) {
      openRuleDialog(null, [rule.dataset.deviceRule]);
      return;
    }
    const mac = event.target.closest("[data-device-mac]");
    if (mac) {
      state.macDeviceKey = mac.dataset.deviceMac;
      const select = document.getElementById("macDeviceSelect");
      if (select) select.value = state.macDeviceKey;
      switchTab("tab-tablet");
      return;
    }
    const edit = event.target.closest("[data-device-edit]");
    if (edit) {
      openDeviceDialog(edit.dataset.deviceEdit);
      return;
    }
    const remove = event.target.closest("[data-device-delete]");
    if (remove) deleteDevice(remove.dataset.deviceDelete);
  });

  document.getElementById("blockSelectedDevicesBtn")?.addEventListener("click", () => {
    const keys = requireSelectedDevices();
    if (keys) openBlockDialog(keys);
  });
  document.getElementById("unblockSelectedDevicesBtn")?.addEventListener("click", () => {
    const keys = requireSelectedDevices();
    if (keys) openUnblockDialog(keys);
  });
  document.getElementById("parentalSelectedDevicesBtn")?.addEventListener("click", () => {
    const keys = requireSelectedDevices();
    if (keys) openRuleDialog(null, keys);
  });

  /* Parental */
  document.getElementById("newRuleBtn")?.addEventListener("click", () => openRuleDialog(null));
  document.getElementById("closeRuleDialogBtn")?.addEventListener("click", closeRuleDialog);
  document.getElementById("cancelRuleBtn")?.addEventListener("click", closeRuleDialog);
  document.getElementById("ruleForm")?.addEventListener("submit", submitRule);
  document.getElementById("ruleStartRange")?.addEventListener("input", (event) => {
    const value = Number(event.target.value);
    const input = document.getElementById("ruleStartTime");
    if (input) input.value = minuteToTime(value);
    updateRuleRangeHint();
  });
  document.getElementById("ruleEndRange")?.addEventListener("input", (event) => {
    const value = Number(event.target.value);
    const input = document.getElementById("ruleEndTime");
    if (input) input.value = minuteToTime(value, true);
    updateRuleRangeHint();
  });
  document.getElementById("ruleStartTime")?.addEventListener("input", (event) => {
    const value = parseTimeInput(event.target.value);
    if (value !== null) {
      const range = document.getElementById("ruleStartRange");
      if (range) range.value = String(value);
    }
    updateRuleRangeHint();
  });
  document.getElementById("ruleEndTime")?.addEventListener("input", (event) => {
    const value = parseTimeInput(event.target.value);
    if (value !== null) {
      const range = document.getElementById("ruleEndRange");
      if (range) range.value = String(value);
    }
    updateRuleRangeHint();
  });
  document.getElementById("parentalRules")?.addEventListener("click", (event) => {
    const toggle = event.target.closest("[data-rule-group-toggle]");
    if (toggle) {
      toggleParentalGroup(toggle);
      return;
    }
    const edit = event.target.closest("[data-rule-group-edit]");
    if (edit) {
      openRuleDialog(null, null, edit.dataset.ruleGroupEdit);
      return;
    }
    const remove = event.target.closest("[data-rule-group-delete]");
    if (remove) {
      deleteRuleGroup(remove.dataset.ruleGroupDelete);
      return;
    }
    const groupSkip = event.target.closest("[data-rule-group-skip]");
    if (groupSkip) {
      toggleGroupSkip(
        groupSkip.dataset.ruleGroupSkip,
        groupSkip.dataset.skip === "true"
      );
      return;
    }
    const skip = event.target.closest("[data-rule-skip]");
    if (skip) {
      toggleRuleSkip(Number(skip.dataset.ruleSkip), skip.dataset.skip === "true");
    }
  });

  /* MAC */
  document.getElementById("macDeviceSelect")?.addEventListener("change", (event) => {
    state.macDeviceKey = event.target.value;
    state.macCandidates = null;
    renderMacCandidates(null);
    loadMacManagement(state.macDeviceKey);
  });
  document.getElementById("findMacBtn")?.addEventListener("click", findMacCandidates);
  document.getElementById("macCandidates")?.addEventListener("change", (event) => {
    if (event.target.name === "macCandidate") {
      const button = document.getElementById("applyMacBtn");
      if (button) button.disabled = false;
    }
  });
  document.getElementById("applyMacBtn")?.addEventListener("click", applySelectedMac);

  /* Configuración */
  document.getElementById("saveSettingsBtn")?.addEventListener("click", saveSettings);
  document.getElementById("resetSettingsBtn")?.addEventListener("click", resetSettings);
  document.getElementById("settingsTarget")?.addEventListener("change", (event) => {
    const checkbox = document.querySelector(
      `input[name="settingsMonitoredCheck"][value="${event.target.value}"]`
    );
    if (checkbox) checkbox.checked = true;
  });

  loadSettings();
  loadDashboard();
  window.setInterval(loadDashboard, 30000);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", setup);
} else {
  setup();
}
