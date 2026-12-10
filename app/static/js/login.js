const PUBLIC_REFRESH_MS = 30000;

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

function shortDate(value) {
  if (!value) return "—";
  const match = String(value).match(/^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/);
  if (!match) return String(value);
  return `${match[3]}/${match[2]} ${match[4]}:${match[5]}`;
}

function formatCountdown(seconds) {
  const total = Math.max(0, Number(seconds || 0));
  if (total < 60) return "ahora";
  const minutes = Math.floor(total / 60);
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  if (hours > 0) return `en ${hours} h ${rest} min`;
  return `en ${rest} min`;
}

function unblockText(item) {
  if (item.pending_unblock) {
    return "Desbloqueo pendiente en el próximo chequeo";
  }
  if (!item.next_unblock_local) {
    return "Sin hora de desbloqueo definida";
  }
  const when = item.next_unblock_today
    ? `Hoy ${item.next_unblock_time_local || ""}`
    : shortDate(item.next_unblock_local);
  return `Desbloqueo: ${when} (${formatCountdown(item.next_unblock_seconds)})`;
}

function sourcesText(item) {
  return (item.sources || [])
    .map((source) =>
      source.window ? `${source.label} (${source.window})` : source.label
    )
    .filter(Boolean)
    .join(" · ");
}

function renderBlockedDevices(items) {
  const container = document.getElementById("publicBlockedList");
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
          <div class="blocked-item__sources">${escapeHtml(sourcesText(item))}</div>
          <div class="blocked-item__when">${escapeHtml(unblockText(item))}</div>
        </article>
      `
    )
    .join("");
}

function renderUpcoming(items) {
  const container = document.getElementById("publicUpcomingList");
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

function renderPublicSchedule(schedule) {
  const blocked = schedule?.blocked_devices || [];
  const upcoming = schedule?.upcoming || [];

  const blockedBadge = document.getElementById("publicBlockedBadge");
  if (blockedBadge) {
    blockedBadge.textContent = String(blocked.length);
    blockedBadge.className = `badge ${
      blocked.length ? "badge--danger" : "badge--neutral"
    }`;
  }
  const upcomingBadge = document.getElementById("publicUpcomingBadge");
  if (upcomingBadge) {
    upcomingBadge.textContent = String(upcoming.length);
    upcomingBadge.className = `badge ${
      upcoming.length ? "badge--info" : "badge--neutral"
    }`;
  }

  renderBlockedDevices(blocked);
  renderUpcoming(upcoming);

  const updated = document.getElementById("publicUpdatedAt");
  if (updated) {
    const now = new Date().toLocaleTimeString("es-CO", {
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
    const automation = schedule?.automation_enabled
      ? ""
      : " · Automatización deshabilitada";
    updated.textContent = `Actualizado ${now} · Zona horaria: ${
      schedule?.timezone || "—"
    }${automation}`;
  }
}

async function loadPublicSchedule() {
  try {
    const response = await fetch("/api/public-status", {
      cache: "no-store",
      headers: { Accept: "application/json" },
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      throw new Error(data.error || `HTTP ${response.status}`);
    }
    renderPublicSchedule(data.schedule);
  } catch (error) {
    const updated = document.getElementById("publicUpdatedAt");
    if (updated) {
      updated.textContent = "No se pudo consultar el estado. Reintentando…";
    }
  }
}

loadPublicSchedule();
window.setInterval(loadPublicSchedule, PUBLIC_REFRESH_MS);
