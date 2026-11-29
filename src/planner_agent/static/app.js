let currentEvents = [];
let currentCampaigns = [];
let selectedCampaignId = null;
let currentShiftMode = "3_shifts";

function escapeHtml(val) {
  return String(val ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}
let viewMode = "month";
let activeYear = new Date().getFullYear();
let activeMonth = new Date().getMonth(); // 0-indexed
let adminToken = sessionStorage.getItem("adminToken") || "";
let isAdmin = false;

function switchMainTab(tab) {
  const isCal = tab === "calendar";
  document.getElementById("calendarView").classList.toggle("hidden", !isCal);
  document.getElementById("managementView").classList.toggle("hidden", isCal);
  document.getElementById("tabCalendarBtn").classList.toggle("active", isCal);
  document.getElementById("tabManagementBtn").classList.toggle("active", !isCal);
  if (!isCal) refreshAuthState();
}

async function refreshAuthState() {
  let authed = false;
  if (adminToken) {
    try {
      const res = await api("/api/auth/me", { headers: { "X-Admin-Token": adminToken } });
      authed = !!res.authenticated;
    } catch {
      authed = false;
    }
  }
  if (!authed) {
    adminToken = "";
    sessionStorage.removeItem("adminToken");
  }
  isAdmin = authed;
  document.getElementById("calendarActionBar").classList.toggle("hidden", !isAdmin);
  document.getElementById("adminLoginCard").classList.toggle("hidden", isAdmin);
  document.getElementById("adminPanel").classList.toggle("hidden", !isAdmin);
}

async function adminLogin(e) {
  e.preventDefault();
  document.getElementById("adminLoginErr").textContent = "";
  try {
    const res = await api("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        username: document.getElementById("adminUser").value.trim(),
        password: document.getElementById("adminPass").value,
      }),
    });
    adminToken = res.token;
    sessionStorage.setItem("adminToken", adminToken);
    await refreshAuthState();
  } catch {
    document.getElementById("adminLoginErr").textContent = "Invalid username or password.";
  }
}

async function adminLogout() {
  if (adminToken) {
    await api("/api/auth/logout", { method: "POST", headers: { "X-Admin-Token": adminToken } });
  }
  adminToken = "";
  sessionStorage.removeItem("adminToken");
  await refreshAuthState();
}

function setViewMode(mode) {
  viewMode = mode;
  document.getElementById("viewMonthBtn").className = mode === "month" ? "btn primary" : "btn secondary";
  document.getElementById("viewListBtn").className = mode === "list" ? "btn primary" : "btn secondary";
  document.getElementById("viewCampaignsBtn").className = mode === "campaigns" ? "btn primary" : "btn secondary";
  const tz = document.getElementById("tzSelect").value;
  renderCalendar(currentEvents, tz);
}

function shiftMonth(delta) {
  activeMonth += delta;
  if (activeMonth < 0) { activeMonth = 11; activeYear -= 1; }
  if (activeMonth > 11) { activeMonth = 0; activeYear += 1; }
  renderCalendar(currentEvents, document.getElementById("tzSelect").value);
}

function resetMonth() {
  const now = new Date();
  activeYear = now.getFullYear();
  activeMonth = now.getMonth();
  renderCalendar(currentEvents, document.getElementById("tzSelect").value);
}

async function api(url, opts = {}) {
  const headers = { ...(opts.headers || {}) };
  if (adminToken && !headers["X-Admin-Token"]) {
    headers["X-Admin-Token"] = adminToken;
  }
  const res = await fetch(url, { ...opts, headers });
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

function showBanner(msg) {
  const el = document.getElementById("statusBanner");
  el.textContent = msg;
  el.classList.remove("hidden");
}

async function loadAll() {
  const tz = document.getElementById("tzSelect").value;
  const region = document.getElementById("regionFilter").value;
  const calUrl = `/api/calendar?timezone=${encodeURIComponent(tz)}${region ? `&region=${region}` : ""}`;
  const [cal, shifts, freezes, memory, campaigns] = await Promise.all([
    api(calUrl),
    api("/api/shifts/coverage"),
    api("/api/freezes"),
    api("/api/memory?limit=6"),
    api("/api/campaigns"),
  ]);
  currentEvents = cal.events;
  currentCampaigns = campaigns;
  currentShiftMode = shifts.shift_mode;
  renderTicker(cal.events, tz);
  renderCalendar(cal.events, tz);
  renderShifts(shifts);
  renderFreezes(freezes, tz);
  renderMemory(memory);
}

function renderTicker(events, tz) {
  const el = document.getElementById("liveTicker");
  if (!el) return;
  const active = events.filter(ev => ev.plan_status !== "cancelled");
  const nowMs = Date.now();

  // 1. Next upcoming plan
  const upcoming = active
    .filter(ev => Date.parse(ev.scheduled_start_utc) >= nowMs)
    .sort((a, b) => Date.parse(a.scheduled_start_utc) - Date.parse(b.scheduled_start_utc));

  let nextHtml = `<span class="ticker-item">📅 <strong>Next Plan:</strong> None scheduled</span>`;
  if (upcoming.length) {
    const nxt = upcoming[0];
    const diffMin = Math.max(0, Math.round((Date.parse(nxt.scheduled_start_utc) - nowMs) / 60000));
    const hrs = Math.floor(diffMin / 60);
    const mins = diffMin % 60;
    const eta = hrs >= 24 ? `in ${Math.floor(hrs / 24)}d ${hrs % 24}h` : `in ${hrs}h ${mins}m`;
    nextHtml = `<span class="ticker-item ticker-ok">🚀 <strong>Next Upcoming:</strong> ${nxt.chg_number} · ${nxt.cluster_name} (${nxt.region}) at ${nxt.start_local.slice(0, 16).replace("T", " ")} ${tz} (${eta})</span>`;
  }

  // 2. Warnings on plans
  const withWarnings = active.filter(ev => (ev.warnings || []).length > 0);
  const blocking = active.filter(ev =>
    ev.plan_status === "blocked" ||
    ev.plan_status === "needs_exception" ||
    (ev.warnings || []).some(w => w.severity === "blocking")
  );
  let warnHtml = `<span class="ticker-item ticker-ok">✅ <strong>Warnings:</strong> 0 active warnings across ${active.length} plan(s)</span>`;
  if (withWarnings.length) {
    const cls = blocking.length ? "ticker-danger" : "ticker-warn";
    warnHtml = `<span class="ticker-item ${cls}">⚠ <strong>Warnings:</strong> ${withWarnings.length} plan(s) flagged (${blocking.length} blocking/exception)</span>`;
  }

  // 3. Deadline compliance
  const withDeadline = active.filter(ev => ev.deadline_utc);
  const missed = withDeadline.filter(ev =>
    Date.parse(ev.scheduled_end_utc) > Date.parse(ev.deadline_utc) ||
    (ev.warnings || []).some(w => w.code === "deadline_missed")
  );
  let deadlineHtml = `<span class="ticker-item">🕒 <strong>Deadlines:</strong> No campaign deadlines set</span>`;
  if (withDeadline.length) {
    deadlineHtml = missed.length
      ? `<span class="ticker-item ticker-danger">⏰ <strong>Deadlines:</strong> ${missed.length} of ${withDeadline.length} plan(s) miss deadline!</span>`
      : `<span class="ticker-item ticker-ok">🎯 <strong>Deadlines:</strong> All ${withDeadline.length} deadline-bound plan(s) on track</span>`;
  }

  el.innerHTML = `${nextHtml}${warnHtml}${deadlineHtml}`;
}

function selectCampaign(id) {
  selectedCampaignId = selectedCampaignId === id ? null : id;
  renderCalendar(currentEvents, document.getElementById("tzSelect").value);
}

function exportSelectedCampaign() {
  if (!selectedCampaignId) return;
  window.location.href = `/api/campaigns/export-excel?campaign_id=${selectedCampaignId}`;
}

async function cancelSelectedCampaign() {
  if (!selectedCampaignId || !isAdmin) return;
  const res = await api(`/api/campaigns/${selectedCampaignId}`, { method: "DELETE" });
  showBanner(`Cancelled campaign #${res.id} (${res.title}) — ${res.cancelled_plans} plan(s) cancelled.`);
  selectedCampaignId = null;
  await loadAll();
}

function renderCalendar(events, tz) {
  const grid = document.getElementById("calendarGrid");
  const monthNames = ["January","February","March","April","May","June","July","August","September","October","November","December"];
  document.getElementById("calMonthTitle").textContent = `${monthNames[activeMonth]} ${activeYear}`;

  const byDay = {};
  for (const ev of events) {
    const day = ev.start_local.slice(0, 10);
    (byDay[day] = byDay[day] || []).push(ev);
  }

  if (viewMode === "campaigns") {
    grid.className = "campaign-list";
    const activeCamps = currentCampaigns.filter(
      c => c.active_planned_count > 0 && c.completed_count < c.active_planned_count
    );
    if (!activeCamps.length) {
      grid.innerHTML = `<div class="day-col"><div class="day-header">No Active Campaigns</div><p class="muted">No active in-progress campaigns.</p></div>`;
      return;
    }
    const hasSel = selectedCampaignId !== null && activeCamps.some(c => c.id === selectedCampaignId);
    if (!hasSel) selectedCampaignId = null;
    const cancelBtn = isAdmin
      ? `<button id="cancelCampaignBtn" class="btn danger" ${hasSel ? "" : "disabled"} onclick="cancelSelectedCampaign()">Cancel Campaign</button>`
      : "";
    const headerBar = `
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;gap:8px;flex-wrap:wrap;">
        <span class="muted">${activeCamps.length} active campaign(s) · Click a campaign to enable Export</span>
        <div style="display:flex;gap:8px;">
          <button id="exportCampaignBtn" class="btn ${hasSel ? "primary" : "secondary"}" ${hasSel ? "" : "disabled"} onclick="exportSelectedCampaign()">Export</button>
          ${cancelBtn}
        </div>
      </div>
    `;
    grid.innerHTML = headerBar + activeCamps.map(c => {
      const regions = (c.target_regions || []).length ? c.target_regions.join(", ") : "Global";
      const isSelected = c.id === selectedCampaignId;
      const deadlineBadge = c.deadline_breached
        ? `<span class="badge danger">⏰ DEADLINE BREACH (${c.deadline_breach_count} plan(s))</span>`
        : (c.deadline_utc
          ? `<span class="badge" style="color:var(--ok);">🎯 On Track (${c.deadline_utc.slice(0, 16)}Z)</span>`
          : `<span class="badge">No Deadline</span>`);
      return `
        <div class="campaign-row ${isSelected ? "selected" : ""}" onclick="selectCampaign(${c.id})">
          <div>
            <div style="font-weight:700;">#${c.id}: ${escapeHtml(c.title)}</div>
            <div class="chg-meta">${escapeHtml(c.component)} (${escapeHtml(c.change_type)}) · Tag: <code>${escapeHtml(c.release_tag || "N/A")}</code> · Regions: ${escapeHtml(regions)}</div>
          </div>
          <div>
            <div class="chg-meta">Progress: <strong>${c.completed_count}/${c.active_planned_count}</strong> (${c.progress_pct}%) · Implementing: ${c.implementing_count}</div>
            <div class="progress-bar"><div class="progress-fill" style="width:${c.progress_pct}%"></div></div>
          </div>
          <div style="text-align:right;">
            ${deadlineBadge}
          </div>
        </div>
      `;
    }).join("");
    return;
  }

  if (viewMode === "list") {
    grid.className = "calendar-grid";
    if (!events.length) {
      grid.innerHTML = `<div class="day-col"><div class="day-header">No Planned Changes</div><p class="muted">No changes scheduled yet. Run scripts/seed_db.py or sign in as Admin to create a campaign.</p></div>`;
      return;
    }
    grid.innerHTML = Object.keys(byDay).sort().map(day => `
      <div class="day-col">
        <div class="day-header" style="cursor:pointer;" onclick="openDayModal('${day}')">${day} (${tz}) — ${byDay[day].length} CHGs (Click for all)</div>
        ${byDay[day].slice(0, 12).map(ev => renderChgCard(ev)).join("")}
      </div>
    `).join("");
    return;
  }

  // Month Grid View for coverage understanding
  grid.className = "month-grid";
  const weekdays = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
  const firstDay = new Date(activeYear, activeMonth, 1);
  const startOffset = (firstDay.getDay() + 6) % 7; // Monday = 0
  const daysInMonth = new Date(activeYear, activeMonth + 1, 0).getDate();
  const todayStr = new Date().toISOString().slice(0, 10);

  let html = weekdays.map(w => `<div class="weekday-hdr">${w}</div>`).join("");
  for (let i = 0; i < startOffset; i++) {
    html += `<div class="month-cell empty"></div>`;
  }
  for (let d = 1; d <= daysInMonth; d++) {
    const dayStr = `${activeYear}-${String(activeMonth + 1).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
    const dayEvents = byDay[dayStr] || [];
    const isToday = dayStr === todayStr;
    if (!dayEvents.length) {
      html += `
        <div class="month-cell ${isToday ? "today" : ""}" onclick="openDayModal('${dayStr}')">
          <div class="cell-top"><span>${d}</span></div>
          <div class="cell-cov">No changes</div>
        </div>`;
      continue;
    }

    const regions = {};
    const engineers = new Set();
    let warnCount = 0, blockCount = 0, lockCount = 0;
    for (const ev of dayEvents) {
      regions[ev.region] = (regions[ev.region] || 0) + 1;
      if (ev.assigned_engineer) engineers.add(ev.assigned_engineer.split(" ")[0]);
      if (ev.human_locked) lockCount++;
      if (ev.plan_status === "blocked" || ev.plan_status === "needs_exception") blockCount++;
      else if (ev.warnings.length) warnCount++;
    }
    const regionSummary = Object.entries(regions).map(([r, c]) => `${r}:${c}`).join(" · ");
    const engSummary = engineers.size ? Array.from(engineers).join(", ") : "Unassigned";

    html += `
      <div class="month-cell ${isToday ? "today" : ""}" onclick="openDayModal('${dayStr}')">
        <div class="cell-top">
          <span>${d}</span>
          <span class="cell-count">${dayEvents.length} CHGs</span>
        </div>
        <div class="cell-cov">${regionSummary}</div>
        <div class="cell-cov">Eng: ${engSummary}</div>
        <div class="cell-pills">
          <span class="pill ok">${dayEvents.length - warnCount - blockCount} OK</span>
          ${warnCount ? `<span class="pill warn">⚠ ${warnCount}</span>` : ""}
          ${blockCount ? `<span class="pill danger">⛔ ${blockCount}</span>` : ""}
          ${lockCount ? `<span class="pill lock">🔒 ${lockCount}</span>` : ""}
        </div>
      </div>`;
  }
  grid.innerHTML = html;
}

function renderChgCard(ev) {
  return `
    <div class="chg-card status-${escapeHtml(ev.plan_status)}" onclick="openDetail(${ev.id})">
      <div class="chg-top">
        <span>${escapeHtml(ev.chg_number)} · ${escapeHtml(ev.cluster_name)}</span>
        <span>${escapeHtml(ev.start_local.slice(11, 16))}–${escapeHtml(ev.end_local.slice(11, 16))}</span>
      </div>
      <div class="chg-meta">${escapeHtml(ev.region)} · ${escapeHtml(ev.component)} (${escapeHtml(ev.change_type)}) · ${escapeHtml(ev.assigned_engineer || "Unassigned")}</div>
      <div class="badges">
        <span class="badge">${escapeHtml(ev.snow_status)}</span>
        ${ev.vm_role !== "none" ? `<span class="badge">VM:${escapeHtml(ev.vm_role)}</span>` : ""}
        ${ev.human_locked ? `<span class="badge lock">🔒 Human Locked</span>` : ""}
        ${(ev.warnings || []).length ? `<span class="badge warn">⚠ ${ev.warnings.length} warning(s)</span>` : ""}
      </div>
    </div>
  `;
}

function openDayModal(dayStr) {
  const tz = document.getElementById("tzSelect").value;
  const dayEvents = currentEvents.filter(ev => ev.start_local.slice(0, 10) === dayStr);
  document.getElementById("modalTitle").textContent = `${dayStr} (${tz}) — ${dayEvents.length} Planned Change(s)`;
  if (!dayEvents.length) {
    document.getElementById("modalBody").innerHTML = `<p class="muted">No changes scheduled on ${dayStr}.</p>`;
    document.getElementById("detailModal").classList.remove("hidden");
    return;
  }
  document.getElementById("modalBody").innerHTML = `
    <input id="dayFilterInput" placeholder="Filter by cluster, CHG, region, component, or engineer..." style="width:100%;" oninput="filterDayEvents('${dayStr}')" />
    <div id="dayEventList" class="day-event-list">
      ${dayEvents.map(ev => renderChgCard(ev)).join("")}
    </div>
  `;
  document.getElementById("detailModal").classList.remove("hidden");
}

function filterDayEvents(dayStr) {
  const q = document.getElementById("dayFilterInput").value.toLowerCase();
  const dayEvents = currentEvents.filter(ev =>
    ev.start_local.slice(0, 10) === dayStr &&
    `${ev.chg_number} ${ev.cluster_name} ${ev.region} ${ev.component} ${ev.assigned_engineer || ""} ${ev.snow_status}`.toLowerCase().includes(q)
  );
  document.getElementById("dayEventList").innerHTML = dayEvents.map(ev => renderChgCard(ev)).join("") || `<p class="muted">No matching events.</p>`;
}

function renderShifts(s) {
  document.getElementById("shiftToggleBtn").textContent =
    s.shift_mode === "general" ? "Switch to 3-Shifts Mode" : "Switch to General Shift";
  const rows = Object.entries(s.shifts).map(([k, v]) =>
    `<div><strong>${k}</strong> (${v.hours_ist}): ${v.engineers.join(", ") || "None"}</div>`
  ).join("");
  const gaps = s.coverage_gaps.map(g => `<div style="color:#fbbf24;margin-top:6px;">⚠ ${g}</div>`).join("");
  document.getElementById("shiftSummary").innerHTML = `<div>Mode: <strong>${s.shift_mode}</strong> (${s.total_engineers} engineers)</div>${rows}${gaps}`;
}

function renderFreezes(freezes) {
  document.getElementById("freezeList").innerHTML = freezes.map(f =>
    `<div style="margin-bottom:8px;"><strong>${escapeHtml(f.freeze_type)}</strong> (${escapeHtml(f.scope)}${f.region ? ":" + escapeHtml(f.region) : ""})<br/>${escapeHtml(f.reason)}<br/><small>${escapeHtml(f.start_utc.slice(0,16))}Z → ${escapeHtml(f.end_utc.slice(0,16))}Z</small></div>`
  ).join("") || "None";
}

function renderMemory(mem) {
  document.getElementById("memoryList").innerHTML = mem.map(m =>
    `<div style="margin-bottom:8px;"><strong>[${escapeHtml(m.memory_type)}]</strong> ${escapeHtml(m.summary)}</div>`
  ).join("") || "No memory yet";
}

async function triggerSampleRun(kind) {
  const tomorrow = new Date(Date.now() + 86400000).toISOString().slice(0, 10);
  const payloads = {
    zero_day: {
      title: "CVE-2026-9910 Zero-Day Patch",
      change_type: "zero_day",
      release_tag: "gitops-v2.14.1-cve",
      component: "k8s-control-plane",
      target_regions: [],
      priority: "critical",
      exceptional_approval: false,
      requires_vm_coordination: true,
      start_date_ist: tomorrow,
    },
    upgrade: {
      title: "EKS 1.31 Control Plane Upgrade",
      change_type: "upgrade",
      release_tag: "gitops-v2.15.0",
      component: "k8s-control-plane",
      target_regions: ["EMEA", "AMER"],
      priority: "high",
      start_date_ist: tomorrow,
    },
    adhoc: {
      title: "MetalLB BGP Rollout (APAC)",
      change_type: "adhoc",
      release_tag: "metallb-v0.14.8",
      component: "metallb",
      target_regions: ["APAC"],
      priority: "medium",
      incompatible_with: ["k8s-control-plane", "upgrade"],
      start_date_ist: tomorrow,
    },
  };
  const res = await api("/api/planner/run", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payloads[kind]),
  });
  showBanner(res.summary);
  await loadAll();
}

async function submitNewCampaign(e) {
  e.preventDefault();
  const regions = Array.from(document.querySelectorAll('input[name="campRegion"]:checked')).map(el => el.value);
  const targetClustersRaw = document.getElementById("campClusters").value.trim();
  const excludedClustersRaw = document.getElementById("campExcluded").value.trim();
  const incompatRaw = document.getElementById("campIncompat").value.trim();
  const deadlineRaw = document.getElementById("campDeadline").value.trim();

  const mcpImpact = document.getElementById("campMcpImpact").value;
  const mcpRolloutExpected = mcpImpact === "yes" ? true : (mcpImpact === "no" ? false : null);

  const payload = {
    title: document.getElementById("campTitle").value.trim(),
    change_type: document.getElementById("campType").value,
    component: document.getElementById("campComponent").value.trim(),
    release_tag: document.getElementById("campTag").value.trim(),
    priority: document.getElementById("campPriority").value,
    target_regions: regions,
    target_clusters: targetClustersRaw ? targetClustersRaw.split(/[\s,]+/).map(s => s.trim()).filter(Boolean) : [],
    excluded_clusters: excludedClustersRaw ? excludedClustersRaw.split(/[\s,]+/).map(s => s.trim()).filter(Boolean) : [],
    incompatible_with: incompatRaw ? incompatRaw.split(",").map(s => s.trim()).filter(Boolean) : [],
    deadline_utc: deadlineRaw ? new Date(deadlineRaw).toISOString() : null,
    exceptional_approval: document.getElementById("campExceptional").checked,
    requires_vm_coordination: mcpRolloutExpected === true,
    mcp_rollout_expected: mcpRolloutExpected,
    source: "manual",
    start_date_ist: document.getElementById("campStartIst").value,
  };

  const res = await api("/api/planner/run", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  showBanner(res.summary);
  closeModal();
  await loadAll();
}

function openNewCampaignModal() {
  const tomorrow = new Date(Date.now() + 86400000).toISOString().slice(0, 10);
  document.getElementById("modalTitle").textContent = "Create New Change Campaign";
  document.getElementById("modalBody").innerHTML = `
    <form onsubmit="submitNewCampaign(event)">
      <div class="form-row"><label>Campaign Title</label><input id="campTitle" required placeholder="e.g. Wiz Operator Install & Config" /></div>
      <div class="form-row">
        <label>Change Type</label>
        <select id="campType">
          <option value="adhoc">Ad-Hoc Campaign</option>
          <option value="zero_day">Zero-Day Vulnerability</option>
          <option value="upgrade">Cluster Upgrade</option>
        </select>
      </div>
      <div class="form-row"><label>Component</label><input id="campComponent" required placeholder="e.g. wiz-operator, metallb, k8s-control-plane" /></div>
      <div class="form-row"><label>GitOps Release Tag (optional)</label><input id="campTag" placeholder="optional, e.g. wiz-v1.18.0" /></div>
      <div class="form-row">
        <label>Node Impact / MCP Rollout</label>
        <select id="campMcpImpact">
          <option value="auto">Auto-detect (from GitOps tag / component)</option>
          <option value="yes">Node Reboot / MCP Rollout + VM Coordination</option>
          <option value="no">Workload / GitOps Only (No Reboot)</option>
        </select>
      </div>
      <div class="form-row">
        <label>Priority</label>
        <select id="campPriority">
          <option value="high">High</option>
          <option value="critical">Critical</option>
          <option value="medium">Medium</option>
        </select>
      </div>
      <div class="form-row">
        <label>Target Regions (leave all unchecked for Global)</label>
        <div style="display:flex;gap:12px;">
          <label><input type="checkbox" name="campRegion" value="APAC" /> APAC (Post 8 PM IST)</label>
          <label><input type="checkbox" name="campRegion" value="EMEA" /> EMEA (Morning IST)</label>
          <label><input type="checkbox" name="campRegion" value="AMER" /> AMER (Morning IST)</label>
        </div>
      </div>
      <div class="form-row"><label>Specific Clusters (optional, comma-separated)</label><input id="campClusters" placeholder="e.g. in-eks-001, uk-eks-002" /></div>
      <div class="form-row"><label>Excluded Clusters (optional, comma/newline-separated, supports * wildcard)</label><textarea id="campExcluded" rows="2" placeholder="e.g. in-eks-003, us-eks-01*"></textarea></div>
      <div class="form-row"><label>Incompatible With (optional, comma-separated)</label><input id="campIncompat" placeholder="e.g. k8s-control-plane, upgrade" /></div>
      <div class="form-row"><label>Start Date (IST)</label><input id="campStartIst" type="date" value="${tomorrow}" required /></div>
      <div class="form-row"><label>Deadline (optional, local datetime)</label><input id="campDeadline" type="datetime-local" /></div>
      <div class="form-row" style="flex-direction:row;gap:16px;">
        <label><input type="checkbox" id="campExceptional" /> Exceptional Approval (override freezes)</label>
      </div>
      <button type="submit" class="btn primary" style="margin-top:8px;">Run LangGraph Planner</button>
    </form>
  `;
  document.getElementById("detailModal").classList.remove("hidden");
}

function openDetail(id) {
  const ev = currentEvents.find(e => e.id === id);
  if (!ev) return;
  document.getElementById("modalTitle").textContent = `${ev.chg_number} · ${ev.cluster_name}`;
  const warnHtml = (ev.warnings || []).map(w =>
    `<div class="badge ${w.severity === 'blocking' ? 'danger' : 'warn'}" style="display:block;margin:4px 0;padding:6px;">[${escapeHtml(w.code)}] ${escapeHtml(w.message)}</div>`
  ).join("");
  const adminControlsHtml = isAdmin
    ? `
    <div class="form-row"><label>Start (UTC ISO)</label><input id="editStart" value="${escapeHtml(ev.scheduled_start_utc)}"/></div>
    <div class="form-row"><label>End (UTC ISO)</label><input id="editEnd" value="${escapeHtml(ev.scheduled_end_utc)}"/></div>
    <div class="form-row"><label>Engineer</label><input id="editEng" value="${escapeHtml(ev.assigned_engineer || '')}"/></div>
    <div class="form-row"><label>Human Notes (Locks schedule from agent overrides)</label><textarea id="editNotes">${escapeHtml(ev.human_notes || '')}</textarea></div>
    <div class="form-row"><label>Postpone To Date (IST, optional — leave blank for next valid day)</label><input id="postponePlanDate" type="date" /></div>
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px;">
      <button class="btn primary" onclick="saveHumanEdit(${ev.id})">Save & Lock Schedule</button>
      <button class="btn secondary" onclick="snowTransition('${escapeHtml(ev.chg_number)}','implement')">Snow: Implement</button>
      <button class="btn secondary" onclick="snowTransition('${escapeHtml(ev.chg_number)}','review')">Snow: Review</button>
      <button class="btn danger" onclick="snowTransition('${escapeHtml(ev.chg_number)}','exception')">Snow: Exception</button>
      <button class="btn secondary" onclick="postponeSinglePlan(${ev.id})">Postpone Plan</button>
    </div>
    `
    : `
    <div class="muted" style="font-size:0.85rem;">
      <p><strong>Start (UTC):</strong> ${escapeHtml(ev.scheduled_start_utc)}</p>
      <p><strong>End (UTC):</strong> ${escapeHtml(ev.scheduled_end_utc)}</p>
      <p><strong>Engineer:</strong> ${escapeHtml(ev.assigned_engineer || 'Unassigned')}</p>
      <p><strong>Notes:</strong> ${escapeHtml(ev.human_notes || 'None')}</p>
      <p><em>Read-only view. Sign in as Admin in the Management tab to edit, lock, or postpone plans.</em></p>
    </div>
    `;
  document.getElementById("modalBody").innerHTML = `
    <p class="muted">${escapeHtml(ev.title)} · Tag: <strong>${escapeHtml(ev.release_tag || 'N/A')}</strong> · Status: <strong>${escapeHtml(ev.snow_status)}</strong></p>
    <p class="muted">IST: ${escapeHtml(ev.start_ist)} → ${escapeHtml(ev.end_ist)}</p>
    ${warnHtml}
    <hr style="border-color:var(--border)"/>
    ${adminControlsHtml}
  `;
  document.getElementById("detailModal").classList.remove("hidden");
}

let _cachedCampaigns = [];

async function openEditCampaignModal() {
  _cachedCampaigns = await api("/api/campaigns");
  if (!_cachedCampaigns.length) {
    showBanner("No campaigns found. Create or run a campaign first.");
    return;
  }
  document.getElementById("modalTitle").textContent = "Edit Campaign Cluster Exclusions";
  const options = _cachedCampaigns
    .map(c => `<option value="${c.id}">#${c.id}: ${c.title} (${c.component}, ${c.active_planned_count} active)</option>`)
    .join("");
  document.getElementById("modalBody").innerHTML = `
    <form onsubmit="submitEditCampaignExclusions(event)">
      <div class="form-row">
        <label>Select Campaign</label>
        <select id="editCampSelect" onchange="onEditCampaignSelectChange()">${options}</select>
      </div>
      <div class="form-row">
        <label>Excluded Clusters / Patterns (comma or newline separated; supports * wildcard e.g. in-eks-01*)</label>
        <textarea id="editCampExcluded" rows="5" placeholder="in-eks-001&#10;in-eks-002&#10;uk-eks-01*"></textarea>
      </div>
      <div class="form-row" style="flex-direction:row;gap:16px;">
        <label><input type="checkbox" id="editCampCancel" checked /> Cancel existing plans for excluded clusters</label>
        <label><input type="checkbox" id="editCampReplan" /> Re-run planner after saving</label>
      </div>
      <button type="submit" class="btn primary" style="margin-top:8px;">Save Exclusions</button>
    </form>
  `;
  onEditCampaignSelectChange();
  document.getElementById("detailModal").classList.remove("hidden");
}

function onEditCampaignSelectChange() {
  const id = Number(document.getElementById("editCampSelect").value);
  const camp = _cachedCampaigns.find(c => c.id === id);
  document.getElementById("editCampExcluded").value = (camp?.excluded_clusters || []).join("\n");
}

async function submitEditCampaignExclusions(e) {
  e.preventDefault();
  const id = Number(document.getElementById("editCampSelect").value);
  const raw = document.getElementById("editCampExcluded").value;
  const excluded = raw.split(/[\s,]+/).map(s => s.trim()).filter(Boolean);
  const res = await api(`/api/campaigns/${id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      excluded_clusters: excluded,
      cancel_existing_plans: document.getElementById("editCampCancel").checked,
      replan: document.getElementById("editCampReplan").checked,
    }),
  });
  showBanner(
    `Updated campaign #${res.id} exclusions (${res.excluded_clusters.length} pattern(s)); cancelled ${res.cancelled_count} plan(s).`
  );
  closeModal();
  await loadAll();
}

function closeModal() {
  document.getElementById("detailModal").classList.add("hidden");
}

async function openRosterModal() {
  const roster = await api("/api/shifts/roster");
  const rows = roster.map(e => `
    <div style="border:1px solid #334155;border-radius:6px;padding:8px;margin-bottom:8px;">
      <strong>${e.name}</strong> (${e.email}) — <em>${e.category}</em> | Shift: <code>${e.assigned_shift}</code> (${e.shift_mode}) | Max: ${e.max_concurrent_clusters}
      <div style="margin-top:6px;display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
        <select id="cat_${e.id}">
          ${["general", "migration", "platform", "automation", "releases"].map(c => `<option value="${c}" ${e.category === c ? "selected" : ""}>${c}</option>`).join("")}
        </select>
        <select id="sh_${e.id}">
          ${["general", "shift_1", "shift_2", "shift_3"].map(s => `<option value="${s}" ${e.assigned_shift === s ? "selected" : ""}>${s}</option>`).join("")}
        </select>
        <input id="off_${e.id}" value="${(e.unavailable_dates || []).join(", ")}" placeholder="Off dates YYYY-MM-DD" style="width:180px;" />
        <button class="btn secondary" onclick="saveRosterRow(${e.id})">Save</button>
      </div>
    </div>
  `).join("");
  document.getElementById("modalTitle").textContent = "Manage Engineer Roster & Categories";
  document.getElementById("modalBody").innerHTML = `
    <div>${rows || "No engineers"}</div>
    <hr style="border-color:#334155;margin:12px 0;" />
    <h4 style="margin:0 0 8px 0;">Add Engineer</h4>
    <form onsubmit="addRosterEngineer(event)" style="display:flex;gap:8px;flex-wrap:wrap;">
      <input id="newEngName" required placeholder="Name" />
      <input id="newEngEmail" required placeholder="Email" />
      <select id="newEngCat">
        <option value="migration">migration</option>
        <option value="platform">platform</option>
        <option value="automation">automation</option>
        <option value="releases">releases</option>
        <option value="general">general</option>
      </select>
      <select id="newEngShift">
        <option value="shift_1">shift_1 (06-14 IST)</option>
        <option value="shift_2">shift_2 (14-22 IST)</option>
        <option value="shift_3">shift_3 (22-06 IST)</option>
        <option value="general">general (09-18 IST)</option>
      </select>
      <button type="submit" class="btn primary">Add</button>
    </form>
  `;
  document.getElementById("detailModal").classList.remove("hidden");
}

async function saveRosterRow(id) {
  const offRaw = document.getElementById(`off_${id}`).value.trim();
  const offDates = offRaw ? offRaw.split(/[\s,]+/).filter(Boolean) : [];
  await api(`/api/shifts/roster/${id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      category: document.getElementById(`cat_${id}`).value,
      assigned_shift: document.getElementById(`sh_${id}`).value,
      unavailable_dates: offDates,
    }),
  });
  showBanner("Updated engineer shift & category.");
  await loadAll();
}

async function addRosterEngineer(e) {
  e.preventDefault();
  await api("/api/shifts/roster", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      name: document.getElementById("newEngName").value.trim(),
      email: document.getElementById("newEngEmail").value.trim(),
      category: document.getElementById("newEngCat").value,
      shift_mode: currentShiftMode,
      assigned_shift: document.getElementById("newEngShift").value,
    }),
  });
  showBanner("Added engineer to roster.");
  await openRosterModal();
  await loadAll();
}

function openPostponeDayModal() {
  const tomorrow = new Date(Date.now() + 86400000).toISOString().slice(0, 10);
  document.getElementById("modalTitle").textContent = "Postpone Day Plan";
  document.getElementById("modalBody").innerHTML = `
    <form onsubmit="submitPostponeDay(event)">
      <div class="form-row"><label>Date to Postpone (IST)</label><input id="postponeDate" type="date" value="${tomorrow}" required /></div>
      <div class="form-row">
        <label>Region (optional)</label>
        <select id="postponeRegion">
          <option value="">All Regions</option>
          <option value="APAC">APAC</option>
          <option value="EMEA">EMEA</option>
          <option value="AMER">AMER</option>
        </select>
      </div>
      <div class="form-row"><label>Minimum Days Forward</label><input id="postponeDays" type="number" min="1" max="30" value="1" /></div>
      <button type="submit" class="btn primary" style="margin-top:8px;">Postpone to Next Valid Window</button>
    </form>
  `;
  document.getElementById("detailModal").classList.remove("hidden");
}

async function submitPostponeDay(e) {
  e.preventDefault();
  const res = await api("/api/plans/postpone-day", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      date_ist: document.getElementById("postponeDate").value,
      region: document.getElementById("postponeRegion").value || null,
      min_days_forward: Number(document.getElementById("postponeDays").value || 1),
    }),
  });
  showBanner(`Postponed ${res.postponed_count} plan(s) from ${res.source_date_ist}; unmovable: ${res.unmovable_count}.`);
  closeModal();
  await loadAll();
}

async function saveHumanEdit(id) {
  const res = await api(`/api/plans/${id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      scheduled_start_utc: document.getElementById("editStart").value,
      scheduled_end_utc: document.getElementById("editEnd").value,
      assigned_engineer: document.getElementById("editEng").value,
      human_notes: document.getElementById("editNotes").value,
      human_locked: true,
    }),
  });
  showBanner(`Locked ${res.chg_number} (warnings: ${res.warnings.length})`);
  closeModal();
  await loadAll();
}

async function postponeSinglePlan(id) {
  const targetDate = document.getElementById("postponePlanDate").value || null;
  try {
    const res = await api(`/api/plans/${id}/postpone`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ target_date_ist: targetDate, min_days_forward: 1 }),
    });
    showBanner(`Postponed ${res.chg_number} (${res.cluster_name}) to ${res.new_date_ist} IST (Engineer: ${res.assigned_engineer}).`);
    closeModal();
    await loadAll();
  } catch (err) {
    showBanner(`Postpone failed: ${err.message}`);
    closeModal();
  }
}

async function snowTransition(chg, status) {
  await api("/api/snowbridge/webhook", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ chg_number: chg, new_status: status }),
  });
  showBanner(`Snowbridge updated ${chg} -> ${status}`);
  closeModal();
  await loadAll();
}

document.getElementById("tzSelect").addEventListener("change", loadAll);
document.getElementById("regionFilter").addEventListener("change", loadAll);
document.getElementById("shiftToggleBtn").addEventListener("click", async () => {
  const next = currentShiftMode === "general" ? "3_shifts" : "general";
  await api("/api/shifts/mode", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ shift_mode: next }),
  });
  showBanner(`Switched engineer roster to ${next}`);
  await loadAll();
});
document.getElementById("excelInput").addEventListener("change", async (e) => {
  const file = e.target.files[0];
  if (!file) return;
  const fd = new FormData();
  fd.append("file", file);
  const res = await api("/api/freezes/upload-excel", { method: "POST", body: fd });
  showBanner(`Imported ${res.imported} freeze window(s) from Excel.`);
  await loadAll();
});
document.getElementById("migrationExcelInput").addEventListener("change", async (e) => {
  const file = e.target.files[0];
  if (!file) return;
  const fd = new FormData();
  fd.append("file", file);
  const res = await api("/api/migrations/upload-excel", { method: "POST", body: fd });
  showBanner(`Imported ${res.imported} VMware->OpenShift Virtualization migration window(s) from Excel.`);
  await loadAll();
});

refreshAuthState();
loadAll();
