(() => {
  "use strict";

  const state = {
    activeTab: "customer",
    principal: null,
    selectedRequestId: null,
    dispatcherRequests: [],
    partners: [],
    assistantHistory: [],
    selectedIncidentIds: [],
    sse: null,
  };

  const LIFECYCLE_STEPS = ["OPEN", "ASSIGNED", "EN_ROUTE", "ARRIVED", "COMPLETED"];

  function esc(value) {
    if (value === null || value === undefined) return "";
    return String(value)
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function generateKey() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return `rsa-${window.crypto.randomUUID()}`;
    }
    return `rsa-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`;
  }

  function formatTime(isoString) {
    if (!isoString) return "-";
    try {
      const d = new Date(isoString);
      return d.toLocaleString(undefined, {
        month: "short",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      });
    } catch {
      return isoString;
    }
  }

  function showToast(message, tone = "info") {
    const region = document.getElementById("toast-region");
    const el = document.createElement("div");
    el.className = `toast ${tone}`;
    el.textContent = message;
    region.appendChild(el);
    window.setTimeout(() => {
      el.remove();
    }, 4200);
  }

  async function apiRequest(path, options = {}) {
    const headers = { ...(options.headers || {}) };
    const accessToken = sessionStorage.getItem("rsa_access_token");
    if (accessToken) headers.Authorization = `Bearer ${accessToken}`;
    if (options.body !== undefined) {
      headers["Content-Type"] = "application/json";
    }
    const resp = await fetch(path, {
      ...options,
      headers,
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
      credentials: "same-origin",
      cache: "no-store",
      redirect: "error",
    });
    const text = await resp.text();
    let data = {};
    try {
      data = text ? JSON.parse(text) : {};
    } catch {
      data = { error: { code: "INVALID_RESPONSE", message: "Unexpected non-JSON server response." } };
    }
    return {
      ok: resp.ok,
      status: resp.status,
      headers: resp.headers,
      data,
    };
  }

  function renderStepper(status) {
    if (status === "CANCELLED") {
      return `<div class="stepper"><span class="step-pill cancelled">CANCELLED</span></div>`;
    }
    const currentIdx = LIFECYCLE_STEPS.indexOf(status);
    return `<div class="stepper">${LIFECYCLE_STEPS.map((step, idx) => {
      let cls = "step-pill";
      if (idx < currentIdx) cls += " done";
      else if (idx === currentIdx) cls += " current";
      return `<span class="${cls}">${esc(step.replace("_", " "))}</span>`;
    }).join("")}</div>`;
  }

  function renderTimeline(history) {
    if (!history || history.length === 0) {
      return `<p class="muted">No status transitions recorded.</p>`;
    }
    return `<ul class="timeline">${history
      .map((item) => {
        const transition = item.previous_status
          ? `${esc(item.previous_status)} &rarr; ${esc(item.new_status)}`
          : `CREATED &rarr; ${esc(item.new_status)}`;
        return `
          <li class="timeline-item">
            <div class="timeline-top">
              <span>${transition}</span>
              <span class="timeline-time">${esc(formatTime(item.changed_at))}</span>
            </div>
            <div class="muted">By <strong>${esc(item.changed_by)}</strong>${item.note ? ` &mdash; ${esc(item.note)}` : ""}</div>
          </li>
        `;
      })
      .join("")}</ul>`;
  }

  // ==================== HEALTH & RESET ====================

  async function checkHealth() {
    const pill = document.getElementById("health-pill");
    try {
      const res = await apiRequest("/api/v1/health");
      pill.textContent = res.ok && res.data.status === "alive" ? "API Available" : "API Unavailable";
      pill.className = res.ok && res.data.status === "alive" ? "health-pill ok" : "health-pill err";
    } catch {
      pill.textContent = "API Offline";
      pill.className = "health-pill err";
    }
  }

  function applyWorkspaceAccess(session) {
    state.principal = session;
    const allowed = new Set(session.workspaces || []);
    document.querySelectorAll(".tab-btn").forEach((button) => {
      const visible = allowed.has(button.getAttribute("data-tab"));
      button.hidden = !visible;
      button.setAttribute("aria-hidden", String(!visible));
    });
    document.getElementById("workspace-tabs").hidden = allowed.size === 0;
    document.getElementById("auth-gate").hidden = allowed.size > 0;
    document.getElementById("hero-shell").hidden = !allowed.has("customer") || state.activeTab !== "customer";
    document.getElementById("btn-save-token").textContent = "Reconnect";
    document.getElementById("btn-disconnect").hidden = false;
    document.getElementById("btn-reset-demo").hidden = !session.demo_reset_enabled;
    document.getElementById("btn-test-replay").hidden = !session.demo_tools_enabled;
    const analyticsMode = document.getElementById("analytics-data-mode");
    if (analyticsMode) {
      const demoOption = analyticsMode.querySelector('option[value="demo"]');
      if (demoOption) {
        demoOption.hidden = !session.demo_tools_enabled;
        demoOption.disabled = !session.demo_tools_enabled;
      }
      analyticsMode.value = session.demo_tools_enabled ? "demo" : "live";
    }
    document.querySelectorAll(".demo-only").forEach((element) => { element.hidden = !session.demo_tools_enabled; });
    document.getElementById("idempotency-box").hidden = !session.demo_tools_enabled;
    const sessionPill = document.getElementById("session-pill");
    sessionPill.textContent = session.role.toUpperCase() + " · CONNECTED";
    sessionPill.className = "health-pill ok";
    const policyInput = document.getElementById("input-policy-id");
    if (session.role === "customer" && session.policy_id) {
      policyInput.value = session.policy_id;
      policyInput.readOnly = true;
      document.getElementById("customer-filter-policy").value = session.policy_id;
    } else {
      policyInput.readOnly = false;
    }
  }

  async function refreshSession() {
    const response = await apiRequest("/api/v1/session");
    if (!response.ok) {
      state.principal = null;
      document.getElementById("workspace-tabs").hidden = true;
      document.getElementById("auth-gate").hidden = false;
      document.getElementById("hero-shell").hidden = true;
      document.querySelectorAll(".workspace").forEach((workspace) => workspace.classList.remove("active"));
      document.getElementById("btn-disconnect").hidden = true;
      document.getElementById("btn-reset-demo").hidden = true;
      document.getElementById("sse-pill").hidden = true;
      const sessionPill = document.getElementById("session-pill");
      sessionPill.textContent = "Locked";
      sessionPill.className = "health-pill";
      return false;
    }
    applyWorkspaceAccess(response.data);
    const firstTab = (response.data.workspaces || [])[0];
    if (firstTab) switchTab(firstTab);
    return true;
  }

  async function disconnectSession() {
    if (state.sse) state.sse.close();
    state.sse = null;
    sessionStorage.removeItem("rsa_access_token");
    document.getElementById("access-token").value = "";
    state.assistantHistory = [];
    state.selectedIncidentIds = [];
    await refreshSession();
    document.getElementById("btn-save-token").textContent = "Connect";
    showToast("Disconnected. The session token was cleared from this tab.", "info");
  }

  async function resetDemoData() {
    const confirmed = window.confirm(
      "Reset all assistance requests and restore canonical seed policies (RSA-101, BASIC-202, EXPIRED-303) and partners (P-01, P-02, P-03)?"
    );
    if (!confirmed) return;

    const res = await apiRequest("/api/v1/admin/reset", { method: "POST", body: {} });
    if (res.ok) {
      state.selectedRequestId = null;
      document.getElementById("input-idempotency-key").value = generateKey();
      document.getElementById("submission-result").classList.add("hidden");
      showToast("Database restored to canonical seed data.", "ok");
      await Promise.all([loadCustomerRequests(), loadDispatcherData()]);
    } else {
      showToast(res.data?.error?.message || "Reset failed.", "err");
    }
  }

  // ==================== CUSTOMER WORKSPACE ====================

  function readCustomerForm() {
    return {
      payload: {
        policy_id: document.getElementById("input-policy-id").value,
        vehicle_registration: document.getElementById("input-vehicle").value,
        contact_name: document.getElementById("input-contact-name").value,
        contact_phone: document.getElementById("input-contact-phone").value,
        issue_type: document.getElementById("input-issue-type").value,
        pincode: document.getElementById("input-pincode").value,
        location_note: document.getElementById("input-location-note").value,
      },
      idempotencyKey: document.getElementById("input-idempotency-key").value.trim(),
    };
  }

  async function submitCustomerRequest() {
    const btn = document.getElementById("btn-submit-request");
    const banner = document.getElementById("submission-result");
    const { payload, idempotencyKey } = readCustomerForm();

    btn.disabled = true;
    try {
      const headers = {};
      if (idempotencyKey) {
        headers["Idempotency-Key"] = idempotencyKey;
      }
      const res = await apiRequest("/api/v1/requests", {
        method: "POST",
        headers,
        body: payload,
      });

      banner.classList.remove("hidden", "ok", "replay", "err");

      if (res.ok) {
        const req = res.data.request;
        const replayed = Boolean(res.data.idempotent_replay);
        banner.classList.add(replayed ? "replay" : "ok");
        banner.innerHTML = `
          <strong>${replayed ? "Idempotent Replay (200 OK — No Duplicate Created)" : "Request Accepted (201 Created)"}</strong><br />
          Request ID: <code>${esc(req.request_id)}</code> &bull; Status: <strong>${esc(req.status)}</strong> &bull; Policy: <strong>${esc(req.policy_id)}</strong><br />
          ${
            replayed
              ? "Repeated submission matched the original Idempotency-Key and payload."
              : "Click 'Test Idempotent Replay' to confirm zero duplicates, change a field with the same key to verify 409 Conflict, or generate a fresh key for a new request."
          }
          <div class="banner-actions">
            <button type="button" class="btn btn-secondary btn-sm" id="btn-banner-fresh-key">Start New Request (Fresh Key)</button>
          </div>
        `;
        const freshBtn = document.getElementById("btn-banner-fresh-key");
        if (freshBtn) {
          freshBtn.addEventListener("click", () => {
            document.getElementById("input-idempotency-key").value = generateKey();
            banner.classList.add("hidden");
            showToast("Generated a fresh Idempotency-Key for a new request.", "info");
          });
        }
        document.getElementById("customer-filter-policy").value = req.policy_id;
        showToast(
          replayed
            ? `Replayed existing request ${req.request_id}.`
            : `Request ${req.request_id} accepted.`,
          "ok"
        );
        await Promise.all([loadCustomerRequests(), loadDispatcherData()]);
      } else {
        const err = res.data?.error || {};
        banner.classList.add("err");
        banner.innerHTML = `
          <strong>Request Rejected (${esc(res.status)} &bull; ${esc(err.code || "ERROR")})</strong><br />
          ${esc(err.message || "Unable to submit request.")}
        `;
        showToast(`${err.code || "Error"}: ${err.message || "Request rejected."}`, "err");
      }
    } finally {
      btn.disabled = false;
    }
  }

  async function loadCustomerRequests() {
    const container = document.getElementById("customer-requests-list");
    const policyFilter = document.getElementById("customer-filter-policy").value.trim();
    const qs = policyFilter ? `?policy_id=${encodeURIComponent(policyFilter)}` : "";

    const res = await apiRequest(`/api/v1/requests${qs}`);
    if (!res.ok) {
      container.innerHTML = `<div class="empty-state">${esc(res.data?.error?.message || "Failed to load requests.")}</div>`;
      return;
    }

    const requests = res.data.requests || [];
    if (requests.length === 0) {
      container.innerHTML = `<div class="empty-state">No requests found${policyFilter ? ` for policy <strong>${esc(policyFilter)}</strong>` : ""}. Submit a request on the left to begin.</div>`;
      return;
    }

    const detailed = await Promise.all(
      requests.map(async (item) => {
        const detailRes = await apiRequest(`/api/v1/requests/${encodeURIComponent(item.request_id)}`);
        return detailRes.ok ? detailRes.data.request : item;
      })
    );

    container.innerHTML = detailed
      .map((req) => {
        const canCancel = req.allowed_transitions && req.allowed_transitions.includes("CANCELLED");
        const partnerText = req.assigned_partner
          ? `${esc(req.assigned_partner.partner_id)} — ${esc(req.assigned_partner.name)} (${esc(req.assigned_partner.contact_phone)})`
          : "Awaiting dispatcher assignment";
        return `
          <article class="request-card">
            <div class="request-card-head">
              <div>
                <span class="req-id">${esc(req.request_id)}</span>
                <div class="muted">${esc(req.policy_id)} &bull; ${esc(req.vehicle_registration)}</div>
              </div>
              <span class="badge badge-${esc(req.status)}">${esc(req.status)}</span>
            </div>

            ${renderStepper(req.status)}

            <div class="meta-row">
              <span><strong>Issue:</strong> ${esc(req.issue_type)}</span>
              <span><strong>Pincode:</strong> ${esc(req.pincode)}</span>
              <span><strong>Contact:</strong> ${esc(req.contact_name)} (${esc(req.contact_phone)})</span>
            </div>
            <div class="meta-row">
              <span><strong>Assigned Partner:</strong> ${partnerText}</span>
            </div>
            ${req.location_note ? `<div class="meta-row"><span><strong>Location:</strong> ${esc(req.location_note)}</span></div>` : ""}

            <div class="form-actions" style="margin-bottom: 10px;">
              ${
                canCancel
                  ? `<button type="button" class="btn btn-danger btn-sm" data-cancel-req="${esc(req.request_id)}">Cancel Request</button>`
                  : `<span class="muted">Cancellation unavailable in status <strong>${esc(req.status)}</strong>.</span>`
              }
            </div>

            <details>
              <summary style="cursor:pointer;font-size:12.5px;font-weight:600;color:#1e40af;">
                Status History (${(req.status_history || []).length})
              </summary>
              <div style="margin-top:8px;">
                ${renderTimeline(req.status_history || [])}
              </div>
            </details>
          </article>
        `;
      })
      .join("");

    container.querySelectorAll("[data-cancel-req]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const reqId = btn.getAttribute("data-cancel-req");
        const reason = window.prompt(`Cancel request ${reqId}? Optional cancellation reason:`, "Customer resolved issue");
        if (reason === null) return;
        const cancelRes = await apiRequest(`/api/v1/requests/${encodeURIComponent(reqId)}/cancel`, {
          method: "POST",
          body: { actor: "customer", reason: reason.trim() },
        });
        if (cancelRes.ok) {
          showToast(`Request ${reqId} cancelled.`, "ok");
          await Promise.all([loadCustomerRequests(), loadDispatcherData()]);
        } else {
          showToast(cancelRes.data?.error?.message || "Could not cancel request.", "err");
        }
      });
    });
  }

  // ==================== DISPATCHER WORKSPACE ====================

  async function loadDispatcherData() {
    const status = document.getElementById("filter-status").value;
    const issue = document.getElementById("filter-issue").value;
    const pincode = document.getElementById("filter-pincode").value.trim();

    const params = new URLSearchParams();
    if (status) params.set("status", status);
    if (issue) params.set("issue_type", issue);
    if (pincode.length === 6) params.set("pincode", pincode);

    const [allRes, filteredRes, partnersRes] = await Promise.all([
      apiRequest("/api/v1/requests"),
      apiRequest(`/api/v1/requests${params.toString() ? `?${params.toString()}` : ""}`),
      apiRequest("/api/v1/partners"),
    ]);

    if (allRes.ok && partnersRes.ok) {
      updateKPIs(allRes.data.requests || [], partnersRes.data.partners || []);
    }
    if (partnersRes.ok) {
      state.partners = partnersRes.data.partners || [];
      renderPartnersTable(state.partners);
    }
    if (filteredRes.ok) {
      state.dispatcherRequests = filteredRes.data.requests || [];
      renderDispatcherQueue(state.dispatcherRequests);
    }

    if (state.selectedRequestId) {
      const stillExists = (allRes.data?.requests || []).some(
        (r) => r.request_id === state.selectedRequestId
      );
      if (stillExists) {
        await loadDispatcherRequestDetail(state.selectedRequestId);
        return;
      }
      state.selectedRequestId = null;
    }

    if (state.dispatcherRequests.length > 0) {
      state.selectedRequestId = state.dispatcherRequests[0].request_id;
      renderDispatcherQueue(state.dispatcherRequests);
      await loadDispatcherRequestDetail(state.selectedRequestId);
    } else {
      document.getElementById("dispatcher-detail-panel").innerHTML = `
        <div class="empty-state">
          No requests in the queue yet. Submit a breakdown request from the Customer Portal to begin dispatching.
        </div>
      `;
    }
  }

  function updateKPIs(allRequests, partners) {
    let open = 0;
    let active = 0;
    let completed = 0;
    let cancelled = 0;
    for (const r of allRequests) {
      if (r.status === "OPEN") open += 1;
      else if (r.status === "COMPLETED") completed += 1;
      else if (r.status === "CANCELLED") cancelled += 1;
      else active += 1;
    }
    const totalCap = partners.reduce((acc, p) => acc + p.capacity, 0);
    const availCap = partners.reduce((acc, p) => acc + p.available_capacity, 0);

    document.getElementById("kpi-open").textContent = String(open);
    document.getElementById("kpi-active").textContent = String(active);
    document.getElementById("kpi-completed").textContent = String(completed);
    document.getElementById("kpi-cancelled").textContent = String(cancelled);
    document.getElementById("kpi-capacity").textContent = `${availCap} / ${totalCap}`;
  }

  function renderDispatcherQueue(requests) {
    const tbody = document.getElementById("dispatcher-queue-body");
    if (!requests || requests.length === 0) {
      tbody.innerHTML = `<tr><td colspan="5" class="empty-cell">No matching assistance requests.</td></tr>`;
      return;
    }
    tbody.innerHTML = requests
      .map((req) => {
        const selectedCls = req.request_id === state.selectedRequestId ? "selected" : "";
        return `
          <tr class="clickable ${selectedCls}" data-select-req="${esc(req.request_id)}">
            <td>
              <div class="req-id">${esc(req.request_id)}</div>
              <div class="muted">${esc(formatTime(req.created_at))}</div>
            </td>
            <td>
              <div><strong>${esc(req.policy_id)}</strong></div>
              <div class="muted">${esc(req.vehicle_registration)}</div>
            </td>
            <td>
              <div><strong>${esc(req.issue_type)}</strong></div>
              <div class="muted">Pincode ${esc(req.pincode)}</div>
            </td>
            <td>${req.assigned_partner_id ? `<strong>${esc(req.assigned_partner_id)}</strong>` : `<span class="muted">Unassigned</span>`}</td>
            <td><span class="badge badge-${esc(req.status)}">${esc(req.status)}</span></td>
          </tr>
        `;
      })
      .join("");

    tbody.querySelectorAll("[data-select-req]").forEach((row) => {
      row.addEventListener("click", async () => {
        state.selectedRequestId = row.getAttribute("data-select-req");
        renderDispatcherQueue(state.dispatcherRequests);
        await loadDispatcherRequestDetail(state.selectedRequestId);
      });
    });
  }

  async function loadDispatcherRequestDetail(requestId) {
    const panel = document.getElementById("dispatcher-detail-panel");
    const [reqRes, eligRes] = await Promise.all([
      apiRequest(`/api/v1/requests/${encodeURIComponent(requestId)}`),
      apiRequest(`/api/v1/requests/${encodeURIComponent(requestId)}/eligible-partners?include_ineligible=true`),
    ]);

    if (!reqRes.ok) {
      panel.innerHTML = `<div class="empty-state">${esc(reqRes.data?.error?.message || "Request not found.")}</div>`;
      return;
    }

    const req = reqRes.data.request;
    const eligible = eligRes.ok ? eligRes.data.eligible_partners || [] : [];
    const ineligible = eligRes.ok ? eligRes.data.ineligible_partners || [] : [];
    const canAssign = req.status === "OPEN";
    const nextStatuses = (req.allowed_transitions || []).filter((s) => s !== "ASSIGNED");

    const actionLabels = {
      EN_ROUTE: { label: "Mark En Route", cls: "btn-primary" },
      ARRIVED: { label: "Mark Arrived", cls: "btn-primary" },
      COMPLETED: { label: "Mark Completed", cls: "btn-success" },
      CANCELLED: { label: "Cancel Request", cls: "btn-danger" },
    };

    panel.innerHTML = `
      <div class="card-header" style="margin-bottom:10px;">
        <div>
          <h2 class="req-id" style="font-size:17px;">${esc(req.request_id)}</h2>
          <p class="muted">Created ${esc(formatTime(req.created_at))} &bull; Version ${esc(req.version)}</p>
        </div>
        <span class="badge badge-${esc(req.status)}">${esc(req.status)}</span>
      </div>

      ${renderStepper(req.status)}

      <div class="kv-grid">
        <div><span class="kv-label">Policy</span><strong>${esc(req.policy_id)}</strong> (${esc(req.policy_holder_name)})</div>
        <div><span class="kv-label">Vehicle</span><strong>${esc(req.vehicle_registration)}</strong></div>
        <div><span class="kv-label">Customer Contact</span>${esc(req.contact_name)} &bull; ${esc(req.contact_phone)}</div>
        <div><span class="kv-label">Issue &amp; Pincode</span><strong>${esc(req.issue_type)}</strong> &bull; ${esc(req.pincode)}</div>
        <div><span class="kv-label">Assigned Partner</span>${
          req.assigned_partner
            ? `<strong>${esc(req.assigned_partner.partner_id)}</strong> — ${esc(req.assigned_partner.name)}`
            : `<span class="muted">None</span>`
        }</div>
        <div><span class="kv-label">Location Note</span>${esc(req.location_note || "—")}</div>
      </div>

      ${
        canAssign
          ? `
        <div class="detail-section">
          <h3>Eligible Service Partners (${eligible.length})</h3>
          ${
            eligible.length > 0
              ? eligible
                  .map(
                    (p) => `
                <div class="partner-option">
                  <div>
                    <strong>${esc(p.partner_id)} — ${esc(p.name)}</strong>
                    <div class="muted">
                      Available capacity: <strong>${esc(p.available_capacity)}/${esc(p.capacity)}</strong> &bull;
                      Services: ${esc(p.supported_services.join(", "))}
                    </div>
                  </div>
                  <button type="button" class="btn btn-primary btn-sm" data-assign-partner="${esc(p.partner_id)}">
                    Assign Partner
                  </button>
                </div>
              `
                  )
                  .join("")
              : `<div class="result-banner err" style="margin-top:0;">No eligible service partners currently have capacity for <strong>${esc(req.issue_type)}</strong> in pincode <strong>${esc(req.pincode)}</strong>.</div>`
          }

          ${
            ineligible.length > 0
              ? `
            <details style="margin-top:10px;">
              <summary style="cursor:pointer;font-size:12.5px;color:#475569;font-weight:600;">
                Ineligible Partners (${ineligible.length}) — Why excluded?
              </summary>
              <div style="margin-top:8px;">
                ${ineligible
                  .map(
                    (p) => `
                  <div class="partner-option ineligible">
                    <div>
                      <strong>${esc(p.partner_id)} — ${esc(p.name)}</strong>
                      <ul class="reason-list">
                        ${(p.ineligibility_reasons || []).map((r) => `<li>${esc(r)}</li>`).join("")}
                      </ul>
                    </div>
                  </div>
                `
                  )
                  .join("")}
              </div>
            </details>
          `
              : ""
          }
        </div>
      `
          : ""
      }

      <div class="detail-section">
        <h3>Update Service Status</h3>
        ${
          nextStatuses.length > 0
            ? `
          <div class="field" style="margin-bottom:10px;">
            <label for="dispatcher-status-note">Optional Transition Note</label>
            <input id="dispatcher-status-note" type="text" placeholder="e.g. Partner departed HSR hub, ETA 18 mins" />
          </div>
          <div class="form-actions">
            ${nextStatuses
              .map((st) => {
                const cfg = actionLabels[st] || { label: st, cls: "btn-secondary" };
                return `<button type="button" class="btn ${cfg.cls} btn-sm" data-transition-status="${esc(st)}">${esc(cfg.label)}</button>`;
              })
              .join("")}
          </div>
        `
            : `<p class="muted">Request is in terminal status <strong>${esc(req.status)}</strong> and cannot be reopened or modified.</p>`
        }
      </div>

      <div class="detail-section">
        <h3>Complete Audit History (${(req.status_history || []).length})</h3>
        ${renderTimeline(req.status_history || [])}
      </div>
    `;

    panel.querySelectorAll("[data-assign-partner]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const partnerId = btn.getAttribute("data-assign-partner");
        btn.disabled = true;
        try {
          const res = await apiRequest(`/api/v1/requests/${encodeURIComponent(req.request_id)}/assign`, {
            method: "POST",
            body: { partner_id: partnerId, actor: "dispatcher:ops" },
          });
          if (res.ok) {
            showToast(`Assigned ${partnerId} to ${req.request_id}.`, "ok");
            await Promise.all([loadDispatcherData(), loadCustomerRequests()]);
          } else {
            showToast(res.data?.error?.message || "Assignment failed.", "err");
            await loadDispatcherData();
          }
        } finally {
          btn.disabled = false;
        }
      });
    });

    panel.querySelectorAll("[data-transition-status]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const nextStatus = btn.getAttribute("data-transition-status");
        const noteEl = document.getElementById("dispatcher-status-note");
        const note = noteEl ? noteEl.value.trim() : "";
        btn.disabled = true;
        try {
          const res = await apiRequest(`/api/v1/requests/${encodeURIComponent(req.request_id)}/status`, {
            method: "PATCH",
            body: { status: nextStatus, actor: "dispatcher:ops", note },
          });
          if (res.ok) {
            showToast(`Updated ${req.request_id} to ${nextStatus}.`, "ok");
            await Promise.all([loadDispatcherData(), loadCustomerRequests()]);
          } else {
            showToast(res.data?.error?.message || "Status update failed.", "err");
          }
        } finally {
          btn.disabled = false;
        }
      });
    });
  }

  function renderPartnersTable(partners) {
    const tbody = document.getElementById("partners-table-body");
    if (!partners || partners.length === 0) {
      tbody.innerHTML = `<tr><td colspan="5" class="empty-cell">No service partners configured.</td></tr>`;
      return;
    }
    tbody.innerHTML = partners
      .map((p) => {
        const pct = Math.min(100, Math.round((p.active_assignments / p.capacity) * 100));
        const isFull = p.available_capacity === 0;
        return `
          <tr>
            <td>
              <strong>${esc(p.partner_id)}</strong> &mdash; ${esc(p.name)}
              <div class="muted">${esc(p.contact_phone)}</div>
            </td>
            <td>${esc(p.supported_pincodes.join(", "))}</td>
            <td>${esc(p.supported_services.join(", "))}</td>
            <td>
              <span class="cap-bar"><span class="cap-fill ${isFull ? "full" : ""}" style="width:${pct}%"></span></span>
              <strong>${esc(p.active_assignments)} / ${esc(p.capacity)}</strong> active
            </td>
            <td>
              <span class="badge ${isFull ? "badge-CANCELLED" : "badge-COMPLETED"}">
                ${isFull ? "FULL (0)" : `${esc(p.available_capacity)} FREE`}
              </span>
            </td>
          </tr>
        `;
      })
      .join("");
  }

  async function loadAnalytics() {
    const ids=["analytics-kpis","analytics-trends","analytics-issues","analytics-pincodes","analytics-partners","analytics-coverage","analytics-forecast"];
    const targets=Object.fromEntries(ids.map(id=>[id,document.getElementById(id)]));
    targets["analytics-kpis"].innerHTML='<div class="empty-state">Loading analytics...</div>';
    const mode=document.getElementById("analytics-data-mode")?.value||"demo";
    const params=new URLSearchParams(),from=document.getElementById("analytics-date-from").value,to=document.getElementById("analytics-date-to").value;
    if(mode==="live"&&from)params.set("date_from",from);if(mode==="live"&&to)params.set("date_to",to);
    const query=params.toString()?`?${params}`:"";
    let overview,trends,issues,pincodes,partners,coverage,forecast;
    if(mode==="demo"){
      const res=await apiRequest("/api/v1/analytics/demo");
      if(!res.ok){const msg=res.data?.error?.message||"Unable to load synthetic analytics.";ids.forEach(id=>targets[id].innerHTML=`<div class="empty-state">${esc(msg)}</div>`);return;}
      const d=res.data;overview={ok:true,data:d.overview};trends={ok:true,data:d.trends};issues={ok:true,data:d.issues};pincodes={ok:true,data:d.pincodes};partners={ok:true,data:d.partners};coverage={ok:true,data:d.coverage};forecast={ok:true,data:d.forecast};
      document.getElementById("analytics-as-of").textContent=`${d.data_label} · ${d.window_days}-day generated dataset · Refreshed ${formatTime(d.generated_at)}`;
    }else{
      [overview,trends,issues,pincodes,partners,coverage,forecast]=await Promise.all([
        apiRequest("/api/v1/analytics/overview"),apiRequest(`/api/v1/analytics/demand/trends${query}`),
        apiRequest(`/api/v1/analytics/demand/issues${query}`),apiRequest(`/api/v1/analytics/demand/pincodes${query}`),
        apiRequest("/api/v1/analytics/partners/workload"),apiRequest("/api/v1/analytics/coverage"),
        apiRequest(`/api/v1/analytics/forecast${to?`?date_to=${encodeURIComponent(to)}`:""}`)]);
      const failed=[overview,trends,issues,pincodes,partners,coverage,forecast].find(x=>!x.ok);
      if(failed){const msg=failed.data?.error?.message||"Unable to load live analytics. Check your dispatcher/admin token and API health.";ids.forEach(id=>targets[id].innerHTML=`<div class="empty-state">${esc(msg)}</div>`);return;}
      document.getElementById("analytics-as-of").textContent=`LIVE OPERATIONAL DATA · PostgreSQL · Snapshot: ${formatTime(overview.data.as_of)}`;
    }
    const o=overview.data,kpis=[["Requests today",o.requests_today],["Requests this week",o.requests_this_week],["Completed (history)",o.completed_requests],["Currently open",o.open_requests],["Average completion",o.average_completion_seconds==null?"Not available":`${Math.round(o.average_completion_seconds/60)} min`],["Peak pincode",o.peak_demand_pincode?`${o.peak_demand_pincode.pincode} · ${o.peak_demand_pincode.request_count}`:"No data"]];
    targets["analytics-kpis"].innerHTML=kpis.map(([l,v])=>`<div class="analytics-kpi"><span class="muted">${esc(l)}</span><strong>${esc(v??0)}</strong></div>`).join("");
    const trend=trends.data.items||[],max=Math.max(1,...trend.map(x=>x.request_count));
    targets["analytics-trends"].innerHTML=trend.length?trend.map(x=>`<div class="analytics-bar-row"><span class="analytics-bar-label">${esc(new Date(x.period).toLocaleDateString(undefined,{month:"short",day:"numeric"}))}</span><span class="analytics-bar-track"><span class="analytics-bar-fill" style="width:${Math.max(1,x.request_count/max*100)}%"></span></span><strong>${esc(x.request_count)}</strong></div>`).join(""):'<div class="empty-state">No requests exist in this date range.</div>';
    const issue=issues.data.items||[];
    targets["analytics-issues"].innerHTML=issue.length?`<table class="data-table analytics-table"><thead><tr><th>Issue</th><th>Requests</th><th>Completed</th><th>Cancelled</th></tr></thead><tbody>${issue.map(x=>`<tr><td>${esc(x.issue_type)}</td><td>${esc(x.request_count)}</td><td>${esc(x.completed)}</td><td>${esc(x.cancelled)}</td></tr>`).join("")}</tbody></table>`:'<div class="empty-state">No issue-category data for this period.</div>';
    const pin=pincodes.data.items||[];
    targets["analytics-pincodes"].innerHTML=pin.length?`<table class="data-table analytics-table"><thead><tr><th>Pincode</th><th>Total</th><th>Done</th><th>Open</th><th>Cancelled</th><th>Avg response</th></tr></thead><tbody>${pin.map(x=>`<tr><td>${esc(x.pincode)}</td><td>${esc(x.request_count)}</td><td>${esc(x.completed)}</td><td>${esc(x.open)}</td><td>${esc(x.cancelled)}</td><td>${x.average_response_seconds==null?"—":`${Math.round(x.average_response_seconds/60)} min`}</td></tr>`).join("")}</tbody></table>`:'<div class="empty-state">No pincode demand recorded.</div>';
    const partner=partners.data.items||[];
    targets["analytics-partners"].innerHTML=partner.length?`<table class="data-table analytics-table"><thead><tr><th>Partner</th><th>Coverage</th><th>Current use</th><th>Historical avg (28d)</th></tr></thead><tbody>${partner.map(x=>`<tr><td><strong>${esc(x.partner_id)}</strong><div class="muted">${esc(x.name)}</div></td><td>${esc((x.supported_pincodes||[]).join(", "))}</td><td>${esc(x.active_assignments)} / ${esc(x.capacity)} · ${esc(x.current_utilisation_percent)}%</td><td>${x.historical_utilisation_percent==null?"Not available":`${esc(x.historical_utilisation_percent)}% ${mode==="demo"?"(synthetic)":""}`}</td></tr>`).join("")}</tbody></table>`:'<div class="empty-state">No service partners are configured.</div>';
    const cover=coverage.data.items||[];
    targets["analytics-coverage"].innerHTML=cover.length?`<table class="data-table analytics-table"><thead><tr><th>Pincode</th><th>Issue</th><th>Requests (28d)</th><th>Eligible partners now</th><th>Coverage</th></tr></thead><tbody>${cover.map(x=>`<tr><td>${esc(x.pincode)}</td><td>${esc(x.issue_type)}</td><td>${esc(x.requests_last_28_days)}</td><td>${esc(x.eligible_partner_count)}</td><td>${esc(x.coverage_status.replaceAll("_"," "))}</td></tr>`).join("")}</tbody></table>`:'<div class="empty-state">No historical demand in this period.</div>';
    const forecasts=(forecast.data.items||[]).filter(x=>x.status==="forecast");
    targets["analytics-forecast"].innerHTML=forecasts.length?`<p class="muted">${esc(forecast.data.method)} · ${esc(forecast.data.horizon_days)}-day horizon. ${mode==="demo"?"Uses synthetic observations.":"Statistical baseline, not a trained predictive model."}</p><table class="data-table analytics-table"><thead><tr><th>Pincode</th><th>Issue</th><th>Expected / day</th><th>95% daily interval</th><th>Expected / horizon</th></tr></thead><tbody>${forecasts.map(x=>`<tr><td>${esc(x.pincode)}</td><td>${esc(x.issue_type)}</td><td>${esc(x.daily_expected)}</td><td>${esc(x.daily_interval_95.join(" – "))}</td><td>${esc(x.horizon_expected)}</td></tr>`).join("")}</tbody></table>`:'<div class="empty-state">Insufficient history for a reliable baseline.</div>';
  }

  // ==================== NAVIGATION & EVENTS ====================

  function switchTab(tab) {
    if (!state.principal || !(state.principal.workspaces || []).includes(tab)) return;
    state.activeTab = tab;
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      const isActive = btn.getAttribute("data-tab") === tab;
      btn.classList.toggle("active", isActive);
      btn.setAttribute("aria-selected", String(isActive));
    });
    document.getElementById("view-customer").classList.toggle("active", tab === "customer");
    document.getElementById("view-dispatcher").classList.toggle("active", tab === "dispatcher");
    document.getElementById("view-intelligence").classList.toggle("active", tab === "intelligence");
    document.getElementById("view-analytics").classList.toggle("active", tab === "analytics");
    document.getElementById("hero-shell").hidden = tab !== "customer";
    if (tab === "dispatcher") loadDispatcherData();
    else if (tab === "customer") loadCustomerRequests();
    else if (tab === "analytics") loadAnalytics();
  }

  async function runIntelligenceSearch(evt) {
    evt.preventDefault();
    const output = document.getElementById("search-results");
    state.selectedIncidentIds = [];
    document.getElementById("btn-compare-incidents").disabled = true;
    document.getElementById("incident-comparison").innerHTML = "";
    output.innerHTML = `<p class="muted">Searching the pgvector index...</p>`;
    const filters = {};
    const issueType = document.getElementById("s-issue").value;
    const sourceType = document.getElementById("s-source").value;
    const pincode = document.getElementById("s-pincode").value.trim();
    if (issueType) filters.issue_type = issueType;
    if (sourceType) filters.source_type = sourceType;
    if (pincode) filters.pincode = pincode;

    try {
      const res = await apiRequest("/api/v1/intelligence/search", {
        method: "POST",
        body: {
          query: document.getElementById("s-query").value,
          filters,
          limit: 5,
        },
      });
      if (!res.ok) throw new Error(res.data?.error?.message || "Search failed.");
      const results = res.data.results || [];
      if (results.length === 0) {
        output.innerHTML = `<p class="muted">No matching chunks found. Sync SOPs or broaden the filters.</p>`;
        return;
      }
      output.innerHTML = `
        <p class="muted">${esc(res.data.count)} results in ${esc(res.data.latency_ms)}ms (${esc(res.data.embedding_model)})</p>
        ${results.map((result) => `
          <article class="intelligence-result">
            <div class="intelligence-result-head">
              <strong>${esc(result.title)}</strong>
              <span class="badge badge-COMPLETED">${esc(result.source_type)}:${esc(result.source_id)}</span>
            </div>
            <p>${esc(result.excerpt)}</p>
            <small>${esc(result.similarity_note)} · Similarity ${esc(result.similarity)}</small>
            <div class="form-actions">
              <button type="button" class="btn btn-ghost btn-sm" data-open-source-type="${esc(result.source_type)}" data-open-source-id="${esc(result.source_id)}">Open source</button>
              ${result.source_type === "INCIDENT" ? `<label class="incident-select"><input type="checkbox" data-compare-incident="${esc(result.source_id)}" /> Select to compare</label>` : ""}
            </div>
          </article>
        `).join("")}
      `;
      output.querySelectorAll("[data-open-source-type]").forEach((button) => {
        button.addEventListener("click", () => openIntelligenceSource(
          button.getAttribute("data-open-source-type"),
          button.getAttribute("data-open-source-id")
        ));
      });
      output.querySelectorAll("[data-compare-incident]").forEach((checkbox) => {
        checkbox.addEventListener("change", () => {
          const id = checkbox.getAttribute("data-compare-incident");
          if (checkbox.checked) {
            if (state.selectedIncidentIds.length >= 4) {
              checkbox.checked = false;
              showToast("Compare at most four incidents at a time.", "info");
              return;
            }
            if (!state.selectedIncidentIds.includes(id)) state.selectedIncidentIds.push(id);
          } else {
            state.selectedIncidentIds = state.selectedIncidentIds.filter((item) => item !== id);
          }
          document.getElementById("btn-compare-incidents").disabled = state.selectedIncidentIds.length < 2;
        });
      });
    } catch (error) {
      output.innerHTML = `<p class="result-banner err">${esc(error.message)}</p>`;
    }
  }

  async function openIntelligenceSource(sourceType, sourceId) {
    if (sourceType === "INCIDENT") {
      return loadIncidentDetail(sourceId);
    }
    const output = document.getElementById("incident-detail");
    output.innerHTML = '<p class="muted">Loading cited operational document...</p>';
    try {
      const url = `/api/v1/intelligence/sources/${encodeURIComponent(sourceId)}?source_type=${encodeURIComponent(sourceType)}`;
      const res = await apiRequest(url);
      if (!res.ok) throw new Error(res.data?.error?.message || "Unable to load cited source.");
      const source = res.data.source;
      output.innerHTML = `
        <article class="incident-detail-card">
          <h3>${esc(source.title)}</h3>
          <p class="muted">${esc(source.source_type)}:${esc(source.source_id)} · Version ${esc(source.source_version)}</p>
          ${source.chunks.map((chunk) => `<section class="source-chunk"><h4>${esc(chunk.title)}</h4><p>${esc(chunk.content)}</p></section>`).join("")}
        </article>
      `;
    } catch (error) {
      output.innerHTML = `<p class="result-banner err">${esc(error.message)}</p>`;
    }
  }

  async function loadIncidentDetail(incidentId) {
    const output = document.getElementById("incident-detail");
    output.innerHTML = '<p class="muted">Loading redacted incident detail...</p>';
    try {
      const res = await apiRequest(`/api/v1/intelligence/incidents/${encodeURIComponent(incidentId)}`);
      if (!res.ok) throw new Error(res.data?.error?.message || "Unable to load incident detail.");
      const incident = res.data.incident;
      output.innerHTML = `
        <article class="incident-detail-card">
          <div class="card-header"><div><h3>${esc(incident.title)}</h3><p class="muted">${esc(incident.incident_id)} · Redacted source record</p></div></div>
          <p><strong>Symptoms:</strong> ${esc(incident.symptom_context || "No symptom context recorded.")}</p>
          <p><strong>Resolution:</strong> ${esc(incident.resolution_summary || "No explicit resolution note recorded.")}</p>
          <p><strong>Summary:</strong></p><pre class="incident-summary">${esc(incident.redacted_summary)}</pre>
          <p><strong>Lifecycle</strong></p>
          ${(incident.history || []).map((item) => `<div class="incident-history-row"><strong>${esc(item.previous_status || "CREATED")} → ${esc(item.new_status)}</strong><span class="muted">${esc(formatTime(item.changed_at))}</span></div>`).join("")}
        </article>
      `;
    } catch (error) {
      output.innerHTML = `<p class="result-banner err">${esc(error.message)}</p>`;
    }
  }

  async function compareSelectedIncidents() {
    const output = document.getElementById("incident-comparison");
    if (state.selectedIncidentIds.length < 2 || state.selectedIncidentIds.length > 4) {
      showToast("Select between two and four incidents to compare.", "info");
      return;
    }
    output.innerHTML = '<p class="muted">Comparing redacted incident records...</p>';
    try {
      const res = await apiRequest("/api/v1/intelligence/compare", {
        method: "POST",
        body: { incident_ids: state.selectedIncidentIds },
      });
      if (!res.ok) throw new Error(res.data?.error?.message || "Incident comparison failed.");
      const result = res.data;
      const common = Object.entries(result.common_attributes || {});
      const differences = Object.entries(result.differences || {});
      output.innerHTML = `
        <article class="incident-detail-card">
          <h3>Incident comparison</h3>
          <p class="muted">${esc(result.comparison_basis)}</p>
          <h4>Common attributes</h4>
          ${common.length ? common.map(([key, value]) => `<p><strong>${esc(key.replaceAll("_", " "))}:</strong> ${esc(value)}</p>`).join("") : '<p class="muted">No exact common structured attributes.</p>'}
          <h4>Differences</h4>
          ${differences.length ? differences.map(([key, values]) => `<p><strong>${esc(key.replaceAll("_", " "))}:</strong> ${Object.entries(values).map(([id, value]) => `${esc(id)}: ${esc(value)}`).join(" · ")}</p>`).join("") : '<p class="muted">No differences in the compared structured attributes.</p>'}
          <h4>Shared symptom terms</h4>
          <p>${(result.shared_symptom_terms || []).length ? result.shared_symptom_terms.map(esc).join(", ") : "No exact shared symptom terms found."}</p>
          <h4>Compared incidents</h4>
          ${result.incidents.map((item) => `<p><strong>${esc(item.incident_id)}</strong> · ${esc(item.title)}<br/><span class="muted">${esc(item.resolution_summary || "No explicit resolution note recorded.")}</span></p>`).join("")}
        </article>
      `;
    } catch (error) {
      output.innerHTML = `<p class="result-banner err">${esc(error.message)}</p>`;
    }
  }

  function renderAssistantHistory(output) {
    output.innerHTML = state.assistantHistory.map((entry, index) => `
      <section class="assistant-turn">
        <p><strong>Dispatcher question ${index + 1}</strong></p>
        <div class="assistant-question">${esc(entry.question)}</div>
        <p class="muted">Mode: <strong>${esc(entry.mode)}</strong> (${esc(entry.model)}) · ${esc(entry.latency_ms)}ms</p>
        <div class="intelligence-answer">${esc(entry.answer)}</div>
        ${entry.citations.map((citation) => `
          <article class="intelligence-result">
            <div class="intelligence-result-head">
              <strong>${esc(citation.citation_tag)} ${esc(citation.title)}</strong>
              <span class="badge badge-COMPLETED">Similarity ${esc(citation.similarity)}</span>
            </div>
            <p>${esc(citation.excerpt)}</p>
            <button type="button" class="btn btn-ghost btn-sm" data-open-source-type="${esc(citation.source_type)}" data-open-source-id="${esc(citation.source_id)}">Open cited source</button>
          </article>
        `).join("")}
      </section>
    `).join("");
    output.querySelectorAll("[data-open-source-type]").forEach((button) => {
      button.addEventListener("click", () => openIntelligenceSource(
        button.getAttribute("data-open-source-type"),
        button.getAttribute("data-open-source-id")
      ));
    });
  }

  async function askIntelligenceAssistant(evt) {
    evt.preventDefault();
    const output = document.getElementById("ask-output");
    output.innerHTML = `<p class="muted">Retrieving grounded evidence...</p>`;
    try {
      const requestId = document.getElementById("a-request-id").value.trim();
      const res = await apiRequest("/api/v1/intelligence/ask", {
        method: "POST",
        body: {
          question: document.getElementById("a-question").value,
          request_id: requestId || null,
          limit: 5,
        },
      });
      if (!res.ok) throw new Error(res.data?.error?.message || "Assistant request failed.");
      state.assistantHistory.push({
        question: document.getElementById("a-question").value,
        answer: res.data.answer,
        mode: res.data.mode,
        model: res.data.llm_model,
        latency_ms: res.data.latency_ms,
        citations: res.data.citations || [],
      });
      if (state.assistantHistory.length > 20) state.assistantHistory.shift();
      renderAssistantHistory(output);
    } catch (error) {
      output.innerHTML = `<p class="result-banner err">${esc(error.message)}</p>`;
    }
  }

  async function ingestIntelligenceKnowledge() {
    try {
      const res = await apiRequest("/api/v1/intelligence/ingest", { method: "POST", body: {} });
      if (!res.ok) throw new Error(res.data?.error?.message || "Knowledge sync failed.");
      showToast(
        `Synced ${res.data.knowledge_base.processed_files} SOP files and ${res.data.incidents.total_completed} completed incidents.`,
        "ok"
      );
    } catch (error) {
      showToast(error.message, "err");
    }
  }

  function connectSSE() {
    const pill = document.getElementById("sse-pill");
    if (state.sse) state.sse.close();
    if (!state.principal || !["admin", "dispatcher"].includes(state.principal.role)) {
      state.sse = null;
      pill.hidden = true;
      return;
    }
    pill.hidden = false;
    const accessToken = sessionStorage.getItem("rsa_access_token");
    if (!accessToken) {
      pill.textContent = "SSE: Add access token";
      pill.className = "health-pill";
      return;
    }

    const controller = new AbortController();
    state.sse = { close: () => controller.abort() };
    let lastEventId = "$";
    let reconnectAttempt = 0;
    const refreshTypes = new Set([
      "REQUEST_CREATED", "PARTNER_ASSIGNED", "REQUEST_EN_ROUTE",
      "PARTNER_ARRIVED", "REQUEST_COMPLETED", "REQUEST_CANCELLED",
    ]);

    async function consume() {
      while (!controller.signal.aborted) {
        try {
          const response = await fetch("/api/v1/events/stream", {
            headers: {
              Authorization: `Bearer ${accessToken}`,
              "Last-Event-ID": lastEventId,
            },
            signal: controller.signal,
          });
          if (response.status === 401 || response.status === 403) {
            pill.textContent = "SSE: Dispatcher token required";
            pill.className = "health-pill";
            return;
          }
          if (!response.ok || !response.body) {
            throw new Error(`Event stream returned HTTP ${response.status}.`);
          }
          const reader = response.body.getReader();
          const decoder = new TextDecoder();
          let buffer = "";
          pill.textContent = "SSE: Live";
          pill.className = "health-pill ok";
          reconnectAttempt = 0;

          while (!controller.signal.aborted) {
            const { value, done } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });
            let boundary;
            while ((boundary = buffer.indexOf("\n\n")) >= 0) {
              const frame = buffer.slice(0, boundary);
              buffer = buffer.slice(boundary + 2);
              const lines = frame.split("\n");
              const idLine = lines.find((line) => line.startsWith("id:"));
              if (idLine) lastEventId = idLine.slice(3).trim();
              const eventLine = lines.find((line) => line.startsWith("event:"));
              const eventType = eventLine ? eventLine.slice(6).trim() : "message";
              const dataLine = lines.find((line) => line.startsWith("data:"));
              let eventData = {};
              if (dataLine) {
                try { eventData = JSON.parse(dataLine.slice(5).trim()); } catch { eventData = {}; }
              }
              pill.title = `Last stream frame: ${new Date().toLocaleTimeString()}`;
              if (eventType === "degraded") {
                pill.textContent = "SSE: Redis Degraded";
                pill.className = "health-pill err";
              } else if (eventType === "replay_gap") {
                pill.textContent = "SSE: Resynchronising";
                pill.className = "health-pill err";
                if (eventData.oldest_available_id) lastEventId = eventData.oldest_available_id;
                const refreshes = [loadCustomerRequests(), loadDispatcherData()];
                if (state.activeTab === "analytics") refreshes.push(loadAnalytics());
                Promise.all(refreshes)
                  .catch((error) => showToast(`Replay recovery failed: ${error.message}`, "err"));
              } else if (refreshTypes.has(eventType)) {
                const refreshes = [loadCustomerRequests(), loadDispatcherData()];
                if (state.activeTab === "analytics") refreshes.push(loadAnalytics());
                Promise.all(refreshes)
                  .catch((error) => showToast(`Live refresh failed: ${error.message}`, "err"));
              }
            }
          }
          if (!controller.signal.aborted) throw new Error("Event stream closed; reconnecting.");
        } catch (error) {
          if (controller.signal.aborted) return;
          pill.textContent = "SSE: Reconnecting...";
          pill.className = "health-pill err";
          const baseDelay = Math.min(30000, 1000 * (2 ** Math.min(reconnectAttempt, 5)));
          reconnectAttempt += 1;
          const jitter = Math.floor(Math.random() * Math.max(1, Math.round(baseDelay * 0.2)));
          await new Promise((resolve) => window.setTimeout(resolve, baseDelay + jitter));
        }
      }
    }
    consume();
  }

  function bindEvents() {
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.getAttribute("data-tab")));
    });

    document.getElementById("btn-reset-demo").addEventListener("click", resetDemoData);

    const tokenInput = document.getElementById("access-token");
    tokenInput.value = sessionStorage.getItem("rsa_access_token") || "";
    document.getElementById("btn-save-token").addEventListener("click", async () => {
      const token = tokenInput.value.trim();
      if (!token) {
        showToast("Paste an access token to connect.", "info");
        return;
      }
      sessionStorage.setItem("rsa_access_token", token);
      if (!(await refreshSession())) {
        sessionStorage.removeItem("rsa_access_token");
        showToast("Token rejected or expired. Request a valid token from your administrator.", "err");
        return;
      }
      showToast("Connected as " + state.principal.role + ".", "ok");
      connectSSE();
    });
    document.getElementById("btn-disconnect").addEventListener("click", disconnectSession);
    document.querySelectorAll("[data-hero-tab]").forEach((button) => {
      button.addEventListener("click", () => switchTab(button.getAttribute("data-hero-tab")));
    });

    document.getElementById("btn-new-key").addEventListener("click", () => {
      document.getElementById("input-idempotency-key").value = generateKey();
    });

    document.querySelectorAll("[data-fill-policy]").forEach((chip) => {
      chip.addEventListener("click", () => {
        const pid = chip.getAttribute("data-fill-policy");
        document.getElementById("input-policy-id").value = pid;
        document.getElementById("input-idempotency-key").value = generateKey();
      });
    });

    document.querySelectorAll("[data-fill-pincode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.getElementById("input-pincode").value = btn.getAttribute("data-fill-pincode");
      });
    });

    document.getElementById("customer-request-form").addEventListener("submit", async (evt) => {
      evt.preventDefault();
      await submitCustomerRequest();
    });

    document.getElementById("btn-test-replay").addEventListener("click", async () => {
      await submitCustomerRequest();
    });

    document.getElementById("btn-refresh-customer").addEventListener("click", loadCustomerRequests);
    document.getElementById("btn-refresh-dispatcher").addEventListener("click", loadDispatcherData);

    ["filter-status", "filter-issue", "filter-pincode"].forEach((id) => {
      document.getElementById(id).addEventListener("change", loadDispatcherData);
    });
    document.getElementById("filter-pincode").addEventListener("input", () => {
      const val = document.getElementById("filter-pincode").value.trim();
      if (val.length === 0 || val.length === 6) {
        loadDispatcherData();
      }
    });

    document.getElementById("btn-clear-filters").addEventListener("click", () => {
      document.getElementById("filter-status").value = "";
      document.getElementById("filter-issue").value = "";
      document.getElementById("filter-pincode").value = "";
      loadDispatcherData();
    });

    document.getElementById("search-form").addEventListener("submit", runIntelligenceSearch);
    document.getElementById("ask-form").addEventListener("submit", askIntelligenceAssistant);
    document.getElementById("btn-ingest-kb").addEventListener("click", ingestIntelligenceKnowledge);
    document.getElementById("btn-compare-incidents").addEventListener("click", compareSelectedIncidents);
    document.getElementById("btn-refresh-analytics").addEventListener("click", loadAnalytics);
    document.getElementById("analytics-data-mode")?.addEventListener("change", loadAnalytics);
    ["analytics-date-from", "analytics-date-to"].forEach((id) => {
      document.getElementById(id).addEventListener("change", loadAnalytics);
    });
  }

  async function init() {
    document.getElementById("input-idempotency-key").value = generateKey();
    bindEvents();
    await checkHealth();
    if (sessionStorage.getItem("rsa_access_token")) {
      if (await refreshSession()) connectSSE();
      else sessionStorage.removeItem("rsa_access_token");
    } else {
      await refreshSession();
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
