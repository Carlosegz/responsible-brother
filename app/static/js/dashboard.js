const state = {
  data: null,
  charts: {},
  loading: false,
  lastLoadedAt: null,
  parental: null,
  mac: null,
  macCandidates: null,
  selectedMac: null,
  ruleEditingId: null,
};

const EVENT_LABELS = {
  block: "Bloqueo",
  unblock: "Desbloqueo",
  manual_skip: "Excepción manual",
  block_edit: "Cambio de bloqueo",
  mac_change: "Cambio de MAC",
};

const EVENT_BADGES = {
  block: "badge--danger",
  unblock: "badge--success",
  manual_skip: "badge--warning",
  block_edit: "badge--info",
  mac_change: "badge--info",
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
  just_unblocked: "Bloqueo programado finalizado",
  disabled: "Deshabilitado",
  error: "Error",
};

const TRIGGER_LABELS = {
  auto: "Automático",
  manual: "Manual",
  auto_expiry: "Expiración programada",
  edited_now: "Terminado manualmente",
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
  const openBlockBtn = document.getElementById("openBlockBtn");
  const blockActions = document.getElementById("blockActions");
  if (blockActions) blockActions.hidden = !active;
  if (active) {
    setText("activeBlock", `${active.device_name || "Proyector"} bloqueado`);
    setText("blockDetail", `Fin previsto: ${active.planned_end_at_local || "—"}`);
    setText("blockRemaining", formatRemaining(active.remaining_seconds));
    setBadge("blockBadge", "Activo", "badge--danger");
    if (openBlockBtn) {
      openBlockBtn.disabled = true;
      openBlockBtn.title = "Ya existe un bloqueo activo.";
    }
  } else {
    setText("activeBlock", "Sin bloqueo");
    setText("blockDetail", "No hay ningún bloqueo de MAC activo.");
    setText("blockRemaining", "");
    setBadge("blockBadge", "No", "badge--neutral");
    if (openBlockBtn) {
      openBlockBtn.disabled = false;
      openBlockBtn.title = "";
    }
  }

  const suppression = status.suppression;
  if (suppression) {
    setText("suppressionStatus", "Automatización pausada");
    setText(
      "suppressionDetail",
      `No se bloqueará automáticamente hasta ${suppression.suppress_until_local}.`
    );
    setText(
      "suppressionActor",
      `Por ${suppression.actor_name || "—"} · ${suppression.created_at_local || ""}`
    );
    setBadge("suppressionBadge", "Activa", "badge--warning");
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

function ruleDaysText(days) {
  if (!days || !days.length) return "Sin días";
  return days.map((day) => DAY_LABELS[Number(day)] || "?").join(", ");
}

function renderParental(data) {
  state.parental = data || {};
  const stats = data?.stats || {};
  setText("parentalRulesCount", String(stats.rules_count ?? 0));
  setText("parentalActiveCount", String(stats.active_now_count ?? 0));
  setText("parentalSkippedCount", String(stats.skipped_today_count ?? 0));
  const blockedNames = (stats.blocked_devices || [])
    .map((key) => state.data?.status?.devices?.[key]?.name || key)
    .join(", ");
  setText("parentalBlockedDevices", blockedNames || "—");

  const container = document.getElementById("parentalRules");
  const rules = data?.rules || [];
  if (container) {
    if (!rules.length) {
      container.innerHTML =
        '<p class="empty">No hay reglas parentales. Crea la primera con “Nueva regla”.</p>';
    } else {
      container.innerHTML = rules
        .map((rule) => {
          const status = RULE_STATUS_LABELS[rule.status] || rule.status;
          const badge = RULE_STATUS_BADGES[rule.status] || "badge--neutral";
          const css =
            rule.status === "active"
              ? " rule-card--active"
              : rule.status === "skipped"
              ? " rule-card--skipped"
              : "";
          const next = rule.next_start_local
            ? `<span>Próxima: ${escapeHtml(rule.next_start_local)}</span>`
            : "";
          const toggleLabel = rule.skipped_today ? "Reactivar hoy" : "Omitir hoy";
          return `
            <article class="rule-card${css}">
              <div>
                <div class="rule-card__head">
                  <strong>${escapeHtml(rule.name)}</strong>
                  <span class="badge ${badge} badge--table">${escapeHtml(status)}</span>
                </div>
                <div class="rule-card__meta">
                  <span><strong>${escapeHtml(rule.device_name)}</strong></span>
                  <span>${escapeHtml(ruleDaysText(rule.days))}</span>
                  <span>${escapeHtml(rule.start_time)} – ${escapeHtml(rule.end_time)}</span>
                  ${next}
                </div>
              </div>
              <div class="rule-card__actions">
                <button class="button button--ghost" type="button"
                  data-rule-skip="${rule.id}" data-skip="${rule.skipped_today ? "false" : "true"}">
                  ${toggleLabel}
                </button>
                <button class="button button--ghost" type="button" data-rule-edit="${rule.id}">Editar</button>
                <button class="button button--ghost" type="button" data-rule-delete="${rule.id}">Eliminar</button>
              </div>
            </article>
          `;
        })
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

function renderMacManagement(data) {
  state.mac = data || {};
  if (!data) return;
  const stats = data.stats || {};
  setText("macDeviceName", data.device_name || "Tablet");
  setText("macCurrent", `MAC actual: ${data.current_mac || "—"}`);
  setText(
    "macConfigHint",
    data.has_override
      ? `Valor inicial en config.yaml: ${data.config_mac || "—"}`
      : "Usando la MAC de config.yaml."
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
    setText("macDetectTitle", "Tablet conectada");
    setText(
      "macDetectText",
      "La detección se usa cuando la tablet está desconectada. Si cambió su MAC, desconéctala y vuelve a buscar."
    );
  } else {
    setText("macDetectTitle", "Buscar “iPad”");
    setText(
      "macDetectText",
      "Consulta el mapa de red del router y muestra los equipos cuyo nombre contiene “ipad”."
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

function switchTab(tabId) {
  document.querySelectorAll(".tab").forEach((tab) => {
    tab.classList.toggle("is-active", tab.dataset.tab === tabId);
  });
  document.querySelectorAll(".tab-panel").forEach((panel) => {
    panel.classList.toggle("is-active", panel.id === tabId);
  });
  localStorage.setItem("dashboardTab", tabId);
  // Chart.js necesita recalcular el tamaño al mostrarse de nuevo.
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
    renderParental(data.parental);
    renderMacManagement(data.mac_management);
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
  const confirm = document.getElementById("confirmBlockBtn");
  const recheck = document.getElementById("recheckConnectivityBtn");
  const box = document.getElementById("blockConnectivity");

  if (badge) {
    badge.textContent = "Verificando…";
    badge.className = "badge badge--neutral";
  }
  if (text) text.textContent = "Consultando el estado de proyector y tablet…";
  if (confirm) confirm.disabled = true;
  if (recheck) recheck.disabled = true;
  if (box) box.className = "connectivity";

  try {
    const response = await fetch("/api/connectivity", {
      cache: "no-store",
      headers: { Accept: "application/json" },
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      throw new Error(data.error || `HTTP ${response.status}`);
    }
    const devices = Object.values(data.devices || {});
    const online = devices.filter((device) => device.connected);
    const missing = devices.filter((device) => !device.connected);
    if (data.both_connected) {
      if (badge) {
        badge.textContent = "Ambos conectados";
        badge.className = "badge badge--success";
      }
      if (text) {
        text.textContent = `${online.map((device) => device.name).join(" y ")} conectados. Puedes bloquear ahora.`;
      }
      if (box) box.className = "connectivity connectivity--ok";
      if (confirm) confirm.disabled = false;
    } else {
      if (badge) {
        badge.textContent = "Falta conectar";
        badge.className = "badge badge--danger";
      }
      if (text) {
        text.textContent = missing.length
          ? `Faltan: ${missing.map((device) => device.name).join(", ")}.`
          : "No están ambos dispositivos conectados.";
      }
      if (box) box.className = "connectivity connectivity--bad";
      if (confirm) confirm.disabled = true;
    }
  } catch (error) {
    if (badge) {
      badge.textContent = "Error";
      badge.className = "badge badge--danger";
    }
    if (text) text.textContent = `No se pudo verificar: ${error.message}`;
    if (box) box.className = "connectivity connectivity--bad";
    if (confirm) confirm.disabled = true;
  } finally {
    if (recheck) recheck.disabled = false;
  }
}

function openBlockDialog() {
  const actor = getSavedActor();
  setActorField("blockActor", actor);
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

function openUnblockDialog() {
  const actor = getSavedActor();
  setActorField("dialogActor", actor);
  const reason = document.getElementById("dialogReason");
  if (reason) reason.value = "";
  const restRadio = document.querySelector('input[name="unblockDurationMode"][value="rest_of_day"]');
  if (restRadio) restRadio.checked = true;
  setDurationInputState("unblockDurationMode", "unblockMinutes");
  setDialogOpen("unblockDialog", true);
  window.setTimeout(() => document.getElementById("dialogActor")?.focus(), 60);
}

function closeUnblockDialog() {
  setDialogOpen("unblockDialog", false);
}

async function submitBlock(event) {
  event.preventDefault();
  const actor = (document.getElementById("blockActor")?.value || "").trim();
  const reason = (document.getElementById("blockReason")?.value || "").trim();
  if (!actor) {
    toast("Debes indicar tu nombre para poder auditar el bloqueo.", "error");
    return;
  }

  let duration;
  try {
    duration = getDurationPayload("blockDurationMode", "blockMinutes");
  } catch (error) {
    toast(error.message, "error");
    return;
  }

  const confirmation = `Se bloqueará el proyector ${durationText(duration)}. ¿Continuar?`;
  if (!window.confirm(confirmation)) return;

  const button = document.getElementById("confirmBlockBtn");
  if (button) {
    button.disabled = true;
    button.textContent = "Procesando…";
  }
  try {
    const response = await fetch("/api/block-now", {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ actor, reason: reason || null, ...duration }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      throw new Error(data.error || `HTTP ${response.status}`);
    }
    localStorage.setItem("actorName", actor);
    closeBlockDialog();
    toast(data.message || "Proyector bloqueado.", "success");
    await loadDashboard();
  } catch (error) {
    toast(`No se pudo bloquear: ${error.message}`, "error");
  } finally {
    if (button) {
      button.disabled = false;
      button.textContent = "Bloquear proyector";
    }
  }
}

async function submitUnblock(event) {
  event.preventDefault();
  const actor = (document.getElementById("dialogActor")?.value || "").trim();
  const reason = (document.getElementById("dialogReason")?.value || "").trim();
  if (!actor) {
    toast("Debes indicar tu nombre para poder auditar el desbloqueo.", "error");
    return;
  }

  let duration;
  try {
    duration = getDurationPayload("unblockDurationMode", "unblockMinutes");
  } catch (error) {
    toast(error.message, "error");
    return;
  }

  const hasActive = Boolean(state.data?.status?.active_block);
  const confirmation = hasActive
    ? `Se levantará el bloqueo activo y la automatización se pausará ${durationText(duration)}. ¿Continuar?`
    : `No hay un bloqueo activo. La automatización se pausará ${durationText(duration)}. ¿Continuar?`;
  if (!window.confirm(confirmation)) return;

  const button = document.getElementById("confirmUnblockBtn");
  if (button) {
    button.disabled = true;
    button.textContent = "Procesando…";
  }
  try {
    const response = await fetch("/api/unblock", {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ actor, reason: reason || null, ...duration }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      throw new Error(data.error || `HTTP ${response.status}`);
    }
    localStorage.setItem("actorName", actor);
    closeUnblockDialog();
    toast(data.message || "Bloqueo levantado.", "success");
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

/* ------------------------------------------------------------------ */
/* Edición del bloqueo activo                                          */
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

function openEditBlockDialog(mode = "minutes") {
  const active = state.data?.status?.active_block;
  if (!active) {
    toast("No hay un bloqueo activo para editar.", "error");
    return;
  }
  setActorField("editBlockActor", getSavedActor());
  const reason = document.getElementById("editBlockReason");
  if (reason) reason.value = "";
  setText(
    "editBlockCurrent",
    `Fin actual: ${active.planned_end_at_local || "—"} · ${formatRemaining(
      active.remaining_seconds
    )}.`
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
  const active = state.data?.status?.active_block;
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
    const response = await fetch(`/api/block/${active.id}/edit`, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      throw new Error(data.error || `HTTP ${response.status}`);
    }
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
/* Reglas parentales                                                   */
/* ------------------------------------------------------------------ */
function getSectionActor(preferredId = "parentalActor") {
  const value = (document.getElementById(preferredId)?.value || "").trim();
  if (value) return value;
  const saved = getSavedActor();
  return saved;
}

function syncActorInputs() {
  const saved = getSavedActor();
  ["parentalActor", "macActor", "ruleActor"].forEach((id) => {
    const field = document.getElementById(id);
    if (field && !field.value) field.value = saved;
  });
}

function rememberSectionActor(id) {
  const value = (document.getElementById(id)?.value || "").trim();
  if (!value) return;
  localStorage.setItem("actorName", value);
  ["parentalActor", "macActor", "ruleActor"].forEach((otherId) => {
    const field = document.getElementById(otherId);
    if (field && !field.value) field.value = value;
  });
}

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

function openRuleDialog(ruleId = null) {
  state.ruleEditingId = ruleId;
  const rule = (state.parental?.rules || []).find(
    (item) => Number(item.id) === Number(ruleId)
  );
  setText("ruleDialogTitle", rule ? "Editar regla" : "Nueva regla");
  const idField = document.getElementById("ruleId");
  if (idField) idField.value = rule ? String(rule.id) : "";
  const name = document.getElementById("ruleName");
  if (name) name.value = rule ? rule.name : "";
  const device = document.getElementById("ruleDevice");
  if (device) {
    const hasTablet = Array.from(device.options).some(
      (option) => option.value === "tablet"
    );
    device.value = rule
      ? rule.device_key
      : hasTablet
      ? "tablet"
      : device.options[0]?.value || "";
  }
  const enabled = document.getElementById("ruleEnabled");
  if (enabled) enabled.checked = rule ? Boolean(rule.enabled) : true;
  document.querySelectorAll('input[name="ruleDay"]').forEach((input) => {
    input.checked = rule ? (rule.days || []).includes(Number(input.value)) : false;
  });
  setRuleRange(
    rule ? Number(rule.start_minute) : 1320,
    rule ? Number(rule.end_minute) : 1380
  );
  const actor = document.getElementById("ruleActor");
  if (actor) actor.value = getSectionActor();
  setDialogOpen("ruleDialog", true);
  window.setTimeout(() => document.getElementById("ruleName")?.focus(), 60);
}

function closeRuleDialog() {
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
  const deviceKey = document.getElementById("ruleDevice")?.value || "";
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
  const payload = {
    actor,
    device_key: deviceKey,
    name,
    days,
    start_minute: start,
    end_minute: end,
    enabled: Boolean(document.getElementById("ruleEnabled")?.checked),
  };
  const button = document.getElementById("saveRuleBtn");
  if (button) {
    button.disabled = true;
    button.textContent = "Guardando…";
  }
  try {
    const editing = state.ruleEditingId;
    const response = await fetch(
      editing ? `/api/parental/rules/${editing}` : "/api/parental/rules",
      {
        method: editing ? "PUT" : "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify(payload),
      }
    );
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      throw new Error(data.error || `HTTP ${response.status}`);
    }
    rememberSectionActor("ruleActor");
    closeRuleDialog();
    if (data.rule?.sync_error) {
      toast(`Regla guardada, pero el router falló: ${data.rule.sync_error}`, "error");
    } else {
      toast(editing ? "Regla actualizada." : "Regla creada.", "success");
    }
    await loadDashboard();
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
    const response = await fetch(`/api/parental/rules/${ruleId}/skip`, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ actor, skip }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      throw new Error(data.error || `HTTP ${response.status}`);
    }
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

async function deleteRule(ruleId) {
  const actor = getSectionActor();
  if (!actor) {
    toast("Escribe tu nombre en el panel parental antes de eliminar una regla.", "error");
    return;
  }
  if (!window.confirm("¿Eliminar esta regla parental? Esta acción no se puede deshacer.")) {
    return;
  }
  try {
    const response = await fetch(`/api/parental/rules/${ruleId}`, {
      method: "DELETE",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ actor }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      throw new Error(data.error || `HTTP ${response.status}`);
    }
    rememberSectionActor("parentalActor");
    if (data.sync_error) {
      toast(`Regla eliminada, pero el router falló: ${data.sync_error}`, "error");
    } else {
      toast("Regla eliminada.", "success");
    }
    await loadDashboard();
  } catch (error) {
    toast(`No se pudo eliminar la regla: ${error.message}`, "error");
  }
}

/* ------------------------------------------------------------------ */
/* Detección y cambio de MAC                                           */
/* ------------------------------------------------------------------ */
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
    if (hint) hint.textContent = "Pulsa “Buscar iPad por nombre” para consultar el mapa de red del router.";
    return;
  }
  if (data.connected) {
    container.innerHTML =
      '<p class="empty">La tablet está conectada con su MAC actual. Desconéctala para buscar una MAC nueva.</p>';
    if (hint) hint.textContent = "La tablet aparece conectada; no se consultó el mapa de red.";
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
                <small>${escapeHtml(candidate.ip || "Sin IP")} · coincide con “iPad”</small>
              </span>
              <code class="candidate__mac">${escapeHtml(candidate.mac)}</code>
            </label>
          `
        )
        .join("")
    );
  } else {
    parts.push(
      '<p class="empty">No se encontró ningún dispositivo cuyo nombre contenga “ipad”.</p>'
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
                    <small>${escapeHtml(device.ip || "Sin IP")}</small>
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
      ? `Se encontraron ${candidates.length} candidato(s) con “iPad” en el nombre. Selecciona uno y confirma.`
      : "No hubo coincidencias por nombre. Puedes abrir “Otros dispositivos” si reconoces la tablet.";
  }
}

async function findMacCandidates() {
  const actor = (document.getElementById("macActor")?.value || "").trim();
  if (actor) rememberSectionActor("macActor");
  const button = document.getElementById("findMacBtn");
  if (button) {
    button.disabled = true;
    button.textContent = "Buscando…";
  }
  try {
    const response = await fetch("/api/devices/tablet/mac-candidates", {
      cache: "no-store",
      headers: { Accept: "application/json" },
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      throw new Error(data.error || `HTTP ${response.status}`);
    }
    renderMacCandidates(data);
    toast(
      data.connected
        ? "La tablet está conectada; desconéctala para buscar otra MAC."
        : "Búsqueda completada.",
      data.connected ? "error" : "success"
    );
  } catch (error) {
    toast(`No se pudo buscar la MAC: ${error.message}`, "error");
  } finally {
    if (button) {
      button.disabled = false;
      button.textContent = "Buscar iPad por nombre";
    }
  }
}

async function applySelectedMac() {
  const selected = document.querySelector('input[name="macCandidate"]:checked');
  if (!selected) {
    toast("Selecciona un candidato de la lista.", "error");
    return;
  }
  const actor = (document.getElementById("macActor")?.value || "").trim();
  if (!actor) {
    toast("Escribe tu nombre para confirmar el cambio de MAC.", "error");
    return;
  }
  const current = state.mac?.current_mac || "—";
  const chosen = selected.value;
  if (!window.confirm(`¿Actualizar la MAC de la tablet de ${current} a ${chosen}?`)) {
    return;
  }
  const button = document.getElementById("applyMacBtn");
  if (button) {
    button.disabled = true;
    button.textContent = "Actualizando…";
  }
  try {
    const response = await fetch("/api/devices/tablet/mac", {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({
        actor,
        mac: chosen,
        detected_name: selected.dataset.name || null,
        detected_ip: selected.dataset.ip || null,
        reason: "Detección manual por nombre iPad",
      }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      throw new Error(data.error || `HTTP ${response.status}`);
    }
    rememberSectionActor("macActor");
    toast(data.message || "MAC actualizada.", "success");
    state.macCandidates = null;
    state.selectedMac = null;
    renderMacCandidates(null);
    await loadDashboard();
  } catch (error) {
    toast(`No se pudo actualizar la MAC: ${error.message}`, "error");
  } finally {
    if (button) {
      button.disabled = !document.querySelector('input[name="macCandidate"]:checked');
      button.textContent = "Confirmar nueva MAC";
    }
  }
}

function setup() {
  const refreshBtn = document.getElementById("refreshBtn");
  if (refreshBtn) refreshBtn.addEventListener("click", loadDashboard);

  document.querySelectorAll(".tab").forEach((tab) => {
    tab.addEventListener("click", () => switchTab(tab.dataset.tab));
  });
  const savedTab = localStorage.getItem("dashboardTab");
  if (savedTab && document.getElementById(savedTab)) switchTab(savedTab);

  syncActorInputs();
  document.getElementById("parentalActor")?.addEventListener("change", () => {
    rememberSectionActor("parentalActor");
  });
  document.getElementById("macActor")?.addEventListener("change", () => {
    rememberSectionActor("macActor");
  });
  document.getElementById("ruleActor")?.addEventListener("change", () => {
    rememberSectionActor("ruleActor");
  });

  document
    .getElementById("openShortenBlockBtn")
    ?.addEventListener("click", () => openEditBlockDialog("minutes"));
  document
    .getElementById("openScheduleBlockBtn")
    ?.addEventListener("click", () => openEditBlockDialog("datetime"));
  document
    .getElementById("closeEditBlockDialogBtn")
    ?.addEventListener("click", closeEditBlockDialog);
  document
    .getElementById("cancelEditBlockBtn")
    ?.addEventListener("click", closeEditBlockDialog);
  document
    .getElementById("editBlockForm")
    ?.addEventListener("submit", submitEditBlock);
  document
    .querySelectorAll('input[name="editBlockMode"]')
    .forEach((radio) => {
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

  document
    .getElementById("newRuleBtn")
    ?.addEventListener("click", () => openRuleDialog(null));
  document
    .getElementById("closeRuleDialogBtn")
    ?.addEventListener("click", closeRuleDialog);
  document
    .getElementById("cancelRuleBtn")
    ?.addEventListener("click", closeRuleDialog);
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
    const edit = event.target.closest("[data-rule-edit]");
    if (edit) {
      openRuleDialog(Number(edit.dataset.ruleEdit));
      return;
    }
    const remove = event.target.closest("[data-rule-delete]");
    if (remove) {
      deleteRule(Number(remove.dataset.ruleDelete));
      return;
    }
    const skip = event.target.closest("[data-rule-skip]");
    if (skip) {
      toggleRuleSkip(Number(skip.dataset.ruleSkip), skip.dataset.skip === "true");
    }
  });
  document.getElementById("findMacBtn")?.addEventListener("click", findMacCandidates);
  document.getElementById("macCandidates")?.addEventListener("change", (event) => {
    if (event.target.name === "macCandidate") {
      const button = document.getElementById("applyMacBtn");
      if (button) button.disabled = false;
    }
  });
  document.getElementById("applyMacBtn")?.addEventListener("click", applySelectedMac);

  const openBlockBtn = document.getElementById("openBlockBtn");
  if (openBlockBtn) openBlockBtn.addEventListener("click", openBlockDialog);

  const openUnblockBtn = document.getElementById("openUnblockBtn");
  if (openUnblockBtn) openUnblockBtn.addEventListener("click", openUnblockDialog);

  const closeBlockBtn = document.getElementById("closeBlockDialogBtn");
  if (closeBlockBtn) closeBlockBtn.addEventListener("click", closeBlockDialog);
  const cancelBlockBtn = document.getElementById("cancelBlockDialogBtn");
  if (cancelBlockBtn) cancelBlockBtn.addEventListener("click", closeBlockDialog);
  const blockForm = document.getElementById("blockForm");
  if (blockForm) blockForm.addEventListener("submit", submitBlock);
  const recheckBtn = document.getElementById("recheckConnectivityBtn");
  if (recheckBtn) recheckBtn.addEventListener("click", refreshConnectivity);

  const closeBtn = document.getElementById("closeDialogBtn");
  if (closeBtn) closeBtn.addEventListener("click", closeUnblockDialog);
  const cancelBtn = document.getElementById("cancelDialogBtn");
  if (cancelBtn) cancelBtn.addEventListener("click", closeUnblockDialog);
  const unblockForm = document.getElementById("unblockForm");
  if (unblockForm) unblockForm.addEventListener("submit", submitUnblock);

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
  loadDashboard();
  window.setInterval(loadDashboard, 30000);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", setup);
} else {
  setup();
}
