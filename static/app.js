(() => {
  const state = {
    currentTask: null,
    ws: null,
    viewportMode: "live", // live | som | a11y
    searchQuery: "",
    filterStatus: "all",
    sortKey: null,
    sortAsc: true,
    page: 1,
    pageSize: 10,
    selectedRecordId: null,
  };

  const el = (id) => document.getElementById(id);

  function escapeHtml(val) {
    return String(val ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function statusClass(status) {
    return "status-" + String(status || "").toLowerCase().replace(/\s+/g, "-");
  }

  async function api(url, opts = {}) {
    const res = await fetch(url, {
      headers: { "Content-Type": "application/json" },
      ...opts,
    });
    if (!res.ok) {
      const txt = await res.text();
      throw new Error(txt || `HTTP ${res.status}`);
    }
    return res.json();
  }

  async function loadHealthAndHistory() {
    try {
      const health = await api("/api/health");
      el("provider-pill").textContent = `LLM: ${health.effective_provider} (${health.effective_model})`;
    } catch {
      el("provider-pill").textContent = "LLM: unavailable";
    }

    try {
      const hist = await api("/api/tasks?limit=20");
      const sel = el("history-select");
      sel.innerHTML = '<option value="">Recent Tasks...</option>';
      for (const t of hist.tasks || []) {
        const opt = document.createElement("option");
        opt.value = t.task_id;
        opt.textContent = `[${t.status}] ${t.user_instruction.slice(0, 55)} (${t.unique_records} rec)`;
        sel.appendChild(opt);
      }
    } catch {}
  }

  function connectWebSocket(taskId) {
    if (state.ws) {
      state.ws.close();
      state.ws = null;
    }
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${location.host}/ws/tasks/${taskId}`);
    ws.onmessage = (evt) => {
      try {
        const msg = JSON.parse(evt.data);
        if (msg.task) {
          state.currentTask = msg.task;
          renderWorkspace();
        }
        if (msg.type === "task_finished" || msg.type === "error") {
          loadHealthAndHistory();
        }
      } catch {}
    };
    state.ws = ws;
  }

  async function openTask(taskId) {
    const doc = await api(`/api/tasks/${taskId}`);
    state.currentTask = doc;
    state.selectedRecordId = null;
    state.page = 1;
    renderWorkspace();
    connectWebSocket(taskId);
  }

  // Presets
  const PRESETS = {
    companies: {
      instruction: "Research AI companies, collect their services and locations across all directory pages, handle cookie banner, and remove duplicate records.",
      target_url: `${location.origin}/sandbox/companies?page=1`,
      max_pages: 4,
      form_data: "",
    },
    products: {
      instruction: "Extract workstation product listings including brand, price, features, and product URLs across catalog pages and deduplicate.",
      target_url: `${location.origin}/sandbox/products?page=1`,
      max_pages: 3,
      form_data: "",
    },
    form: {
      instruction: "Fill out and submit the authorized research intake form with the provided details.",
      target_url: `${location.origin}/sandbox/form`,
      max_pages: 1,
      form_data: JSON.stringify({
        full_name: "Dr. Maya Patel",
        email: "maya.patel@example.org",
        organization: "Open Research Lab",
        research_topic: "Multimodal DOM and Accessibility Tree Grounding",
      }),
    },
  };

  document.querySelectorAll("[data-preset]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const p = PRESETS[btn.dataset.preset];
      if (!p) return;
      el("instruction-input").value = p.instruction;
      el("target-url-input").value = p.target_url;
      el("opt-max-pages").value = p.max_pages;
      el("opt-form-data").value = p.form_data;
      if (p.form_data) {
        el("advanced-options").classList.remove("hidden");
      }
    });
  });

  el("btn-toggle-advanced").addEventListener("click", () => {
    el("advanced-options").classList.toggle("hidden");
  });

  el("task-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const instruction = el("instruction-input").value.trim();
    if (!instruction) return;

    let formData = {};
    const rawForm = el("opt-form-data").value.trim();
    if (rawForm) {
      try {
        formData = JSON.parse(rawForm);
      } catch {
        alert("Authorized Form Data must be valid JSON object.");
        return;
      }
    }

    const payload = {
      instruction,
      target_url: el("target-url-input").value.trim() || null,
      search_source: el("opt-search-source").value || "google",
      max_pages: Number(el("opt-max-pages").value || 4),
      max_steps: Number(el("opt-max-steps").value || 16),
      cookie_policy: el("opt-cookie-policy").value,
      headless: el("opt-headless").value === "true",
      llm_provider: el("opt-provider").value || null,
      require_form_approval: el("opt-form-approval").checked,
      form_data: formData,
    };

    el("btn-start-task").disabled = true;
    try {
      const doc = await api("/api/tasks", { method: "POST", body: JSON.stringify(payload) });
      state.currentTask = doc;
      state.selectedRecordId = null;
      state.page = 1;
      renderWorkspace();
      connectWebSocket(doc.task_id);
      loadHealthAndHistory();
    } catch (err) {
      alert(`Failed to start task: ${err.message}`);
    } finally {
      el("btn-start-task").disabled = false;
    }
  });

  el("history-select").addEventListener("change", (e) => {
    if (e.target.value) openTask(e.target.value);
  });

  // Control buttons
  el("btn-pause").addEventListener("click", () => state.currentTask && api(`/api/tasks/${state.currentTask.task_id}/pause`, { method: "POST" }));
  el("btn-resume").addEventListener("click", () => state.currentTask && api(`/api/tasks/${state.currentTask.task_id}/resume`, { method: "POST" }));
  el("btn-cancel").addEventListener("click", () => state.currentTask && api(`/api/tasks/${state.currentTask.task_id}/cancel`, { method: "POST" }));
  const handleRetry = async () => {
    if (!state.currentTask) return;
    const doc = await api(`/api/tasks/${state.currentTask.task_id}/retry`, { method: "POST" });
    state.currentTask = doc;
    renderWorkspace();
    connectWebSocket(doc.task_id);
  };
  el("btn-retry").addEventListener("click", handleRetry);
  el("btn-retry-task").addEventListener("click", handleRetry);

  // Viewport mode tabs
  function setViewportMode(mode) {
    state.viewportMode = mode;
    el("vp-mode-live").classList.toggle("active", mode === "live");
    el("vp-mode-som").classList.toggle("active", mode === "som");
    el("vp-mode-a11y").classList.toggle("active", mode === "a11y");
    renderViewport();
  }
  el("vp-mode-live").addEventListener("click", () => setViewportMode("live"));
  el("vp-mode-som").addEventListener("click", () => setViewportMode("som"));
  el("vp-mode-a11y").addEventListener("click", () => setViewportMode("a11y"));
  el("btn-expand-vp").addEventListener("click", () => {
    const grid = el("execution-grid");
    const expanded = grid.classList.toggle("expanded");
    el("btn-expand-vp").classList.toggle("active", expanded);
    el("btn-expand-vp").textContent = expanded ? "Compact" : "Expand";
  });

  // Table search/filter/pagination
  el("results-search").addEventListener("input", (e) => {
    state.searchQuery = e.target.value.toLowerCase();
    state.page = 1;
    renderResults();
  });
  el("results-filter").addEventListener("change", (e) => {
    state.filterStatus = e.target.value;
    state.page = 1;
    renderResults();
  });
  el("pg-prev").addEventListener("click", () => { if (state.page > 1) { state.page--; renderResults(); } });
  el("pg-next").addEventListener("click", () => { state.page++; renderResults(); });
  el("btn-close-evidence").addEventListener("click", () => {
    state.selectedRecordId = null;
    el("evidence-panel").classList.add("hidden");
    renderResults();
  });

  // Exports
  function triggerExport(fmt) {
    if (!state.currentTask) return;
    window.location.href = `/api/tasks/${state.currentTask.task_id}/export/${fmt}`;
  }
  el("btn-export-csv").addEventListener("click", () => triggerExport("csv"));
  el("btn-export-xlsx").addEventListener("click", () => triggerExport("xlsx"));
  el("btn-export-json").addEventListener("click", () => triggerExport("json"));
  el("btn-download-json").addEventListener("click", () => triggerExport("json"));

  // Render full workspace from validated TaskDocument
  function renderWorkspace() {
    const doc = state.currentTask;
    if (!doc) return;

    el("empty-workspace").classList.add("hidden");
    el("workspace").classList.remove("hidden");
    el("btn-view-json").disabled = false;
    el("btn-export-csv").disabled = false;
    el("btn-export-xlsx").disabled = false;
    el("btn-export-json").disabled = false;

    renderOverview(doc);
    renderPlan(doc);
    renderViewport();
    renderActivity(doc);
    renderMetrics(doc);
    renderResults();
  }

  function renderOverview(doc) {
    const badge = el("task-status-badge");
    badge.textContent = doc.status;
    badge.className = `status-badge ${statusClass(doc.status)}`;

    el("partial-badge").classList.toggle("hidden", !doc.metrics?.partial_completion);

    const isActive = ["Planning", "Running"].includes(doc.status);
    const isPaused = doc.status === "Paused";
    el("btn-pause").classList.toggle("hidden", !isActive);
    el("btn-resume").classList.toggle("hidden", !isPaused);
    el("btn-cancel").disabled = !isActive && !isPaused && doc.status !== "Requires Human Verification";

    el("ov-instruction").textContent = doc.user_instruction;
    el("ov-interpretation").textContent = doc.task_interpretation || "Interpreting instruction...";
    el("ov-url").textContent = doc.browser?.current_url || "—";

    const completedSteps = (doc.execution_plan || []).filter((s) => s.status === "completed").length;
    const pendingSteps = (doc.execution_plan || []).filter((s) => ["pending", "in_progress"].includes(s.status)).length;
    el("ov-current-step").textContent = doc.current_step_number || "0";
    el("ov-completed-steps").textContent = String(completedSteps);
    el("ov-pending-steps").textContent = String(pendingSteps);

    if (doc.completion_summary) {
      el("ov-summary-box").classList.remove("hidden");
      el("ov-summary-text").textContent = doc.completion_summary;
    } else {
      el("ov-summary-box").classList.add("hidden");
    }

    // Human verification / approval banner
    const verBanner = el("verification-banner");
    const verControls = el("verification-controls");
    verControls.innerHTML = "";
    if (doc.status === "Requires Human Verification") {
      verBanner.classList.remove("hidden");
      el("verification-reason").textContent = doc.browser?.human_verification_reason || "Manual review required.";
      if (doc.browser?.pending_approval_action) {
        const approveBtn = document.createElement("button");
        approveBtn.className = "btn btn-primary btn-sm";
        approveBtn.textContent = "Approve & Submit";
        approveBtn.onclick = () => api(`/api/tasks/${doc.task_id}/approve`, { method: "POST", body: JSON.stringify({ approved: true }) });

        const declineBtn = document.createElement("button");
        declineBtn.className = "btn btn-danger btn-sm";
        declineBtn.textContent = "Decline";
        declineBtn.onclick = () => api(`/api/tasks/${doc.task_id}/approve`, { method: "POST", body: JSON.stringify({ approved: false }) });

        verControls.append(approveBtn, declineBtn);
      } else {
        const isHeadless = doc.browser?.headless !== false;
        const isGoogleCaptcha = (doc.browser?.current_url || "").includes("google.com/sorry");
        if (isHeadless) {
          el("verification-reason").textContent =
            (doc.browser?.human_verification_reason || "Manual verification required.") +
            " Browser is headless—switch to a visible browser window to complete verification directly.";
          const visibleBtn = document.createElement("button");
          visibleBtn.className = "btn btn-primary btn-sm";
          visibleBtn.textContent = "Re-run in Visible Browser";
          visibleBtn.onclick = async () => {
            const nextDoc = await api(`/api/tasks/${doc.task_id}/retry-visible`, { method: "POST" });
            state.currentTask = nextDoc;
            renderWorkspace();
            connectWebSocket(nextDoc.task_id);
          };
          verControls.append(visibleBtn);
        }
        if (isGoogleCaptcha) {
          const newsBtn = document.createElement("button");
          newsBtn.className = "btn btn-secondary btn-sm";
          newsBtn.textContent = "Use Google News Articles";
          newsBtn.onclick = async () => {
            await api(`/api/tasks/${doc.task_id}/cancel`, { method: "POST" });
            const nextDoc = await api("/api/tasks", {
              method: "POST",
              body: JSON.stringify({
                instruction: doc.user_instruction,
                search_source: "google_news",
                max_pages: doc.config?.max_pages ?? 4,
                max_steps: doc.config?.max_steps ?? 16,
                cookie_policy: doc.config?.cookie_policy ?? "reject",
                headless: doc.config?.headless ?? true,
                llm_provider: doc.config?.llm_provider ?? null,
              }),
            });
            state.currentTask = nextDoc;
            renderWorkspace();
            connectWebSocket(nextDoc.task_id);
          };

          const wikiBtn = document.createElement("button");
          wikiBtn.className = "btn btn-secondary btn-sm";
          wikiBtn.textContent = "Use Wikipedia Source Instead";
          wikiBtn.onclick = async () => {
            await api(`/api/tasks/${doc.task_id}/cancel`, { method: "POST" });
            const nextDoc = await api("/api/tasks", {
              method: "POST",
              body: JSON.stringify({
                instruction: doc.user_instruction,
                search_source: "wikipedia",
                max_pages: doc.config?.max_pages ?? 4,
                max_steps: doc.config?.max_steps ?? 16,
                cookie_policy: doc.config?.cookie_policy ?? "reject",
                headless: doc.config?.headless ?? true,
                llm_provider: doc.config?.llm_provider ?? null,
              }),
            });
            state.currentTask = nextDoc;
            renderWorkspace();
            connectWebSocket(nextDoc.task_id);
          };
          verControls.append(newsBtn, wikiBtn);
        }
        const resumeBtn = document.createElement("button");
        resumeBtn.className = isHeadless ? "btn btn-secondary btn-sm" : "btn btn-primary btn-sm";
        resumeBtn.textContent = "Verification Completed — Resume";
        resumeBtn.onclick = () => api(`/api/tasks/${doc.task_id}/resume`, { method: "POST" });
        verControls.append(resumeBtn);
      }
    } else {
      verBanner.classList.add("hidden");
    }

    // Error banner
    const errBanner = el("error-banner");
    if (doc.errors && doc.errors.length > 0) {
      const lastErr = doc.errors[doc.errors.length - 1];
      errBanner.classList.remove("hidden");
      el("error-title").textContent = `Execution failed at stage: ${lastErr.stage}`;
      el("error-detail").textContent = lastErr.message + (doc.metrics?.partial_completion ? " (Partial valid records preserved below.)" : "");
    } else {
      errBanner.classList.add("hidden");
    }
  }

  function renderPlan(doc) {
    const list = el("plan-list");
    list.innerHTML = "";
    const steps = doc.execution_plan || [];
    const done = steps.filter((s) => s.status === "completed").length;
    el("plan-progress-label").textContent = `${done} / ${steps.length} done`;

    for (const step of steps) {
      const li = document.createElement("li");
      li.className = `plan-item ${step.status}`;
      const icon = step.status === "completed" ? "✓" : step.status === "failed" ? "!" : step.step_number;
      li.innerHTML = `
        <div class="plan-marker">${icon}</div>
        <div>
          <div class="plan-title">${escapeHtml(step.title)}</div>
          <div class="plan-desc">${escapeHtml(step.description)}</div>
        </div>
      `;
      list.appendChild(li);
    }
  }

  function renderViewport() {
    const doc = state.currentTask;
    if (!doc) return;
    const b = doc.browser || {};
    el("vp-website").textContent = b.current_website || "No site loaded";
    el("vp-activity").textContent = b.browser_activity_status || "Idle";
    el("vp-title").textContent = b.page_title || "Untitled";
    el("vp-url").textContent = b.current_url || "about:blank";

    const img = el("vp-screenshot");
    const placeholder = el("vp-placeholder");
    const a11yView = el("vp-a11y-view");

    if (state.viewportMode === "a11y") {
      img.classList.add("hidden");
      placeholder.classList.add("hidden");
      a11yView.classList.remove("hidden");
      const ds = b.dom_summary || {};
      el("vp-dom-stats").innerHTML = `
        <span>DOM Nodes: <strong>${ds.total_dom_elements ?? 0}</strong></span>
        <span>Interactive: <strong>${ds.interactive_elements ?? 0}</strong></span>
        <span>A11y Nodes: <strong>${ds.a11y_nodes ?? 0}</strong></span>
        <span>Tables: <strong>${ds.tables ?? 0}</strong></span>
        <span>Cards: <strong>${ds.cards ?? 0}</strong></span>
        <span>Forms: <strong>${ds.forms ?? 0}</strong></span>
      `;
      el("vp-a11y-text").textContent = b.a11y_snapshot_excerpt || "Accessibility snapshot not yet captured.";
      return;
    }

    a11yView.classList.add("hidden");
    const b64 = state.viewportMode === "som"
      ? (b.last_annotated_screenshot_b64 || b.last_screenshot_b64)
      : b.last_screenshot_b64;
    const mime = state.viewportMode === "som" && b.last_annotated_screenshot_b64 ? "image/jpeg" : "image/png";

    if (b64) {
      img.src = `data:${mime};base64,${b64}`;
      img.classList.remove("hidden");
      placeholder.classList.add("hidden");
    } else {
      img.classList.add("hidden");
      placeholder.classList.remove("hidden");
    }
  }

  function renderActivity(doc) {
    const feed = el("activity-feed");
    const actions = doc.actions || [];
    el("activity-count").textContent = `${actions.length} action${actions.length === 1 ? "" : "s"}`;
    feed.innerHTML = "";

    for (const act of [...actions].reverse()) {
      const div = document.createElement("div");
      div.className = `act-item ${act.status}`;
      const timeStr = act.timestamp ? new Date(act.timestamp).toLocaleTimeString() : "";
      div.innerHTML = `
        <div class="act-top">
          <span class="act-type">${escapeHtml(act.action_type)}</span>
          <span>${escapeHtml(act.status)} · ${escapeHtml(timeStr)}${act.duration_ms ? ` (${act.duration_ms}ms)` : ""}</span>
        </div>
        <div class="act-desc">${escapeHtml(act.description)}</div>
        ${act.verification_result ? `<div class="act-verify">Verified: ${escapeHtml(act.verification_result)}</div>` : ""}
        ${act.error ? `<div class="act-err">Error: ${escapeHtml(act.error)}</div>` : ""}
      `;
      feed.appendChild(div);
    }
  }

  function renderMetrics(doc) {
    const m = doc.metrics || {};
    const cards = [
      ["Task Status", m.task_status || doc.status],
      ["Pages Visited", m.websites_visited ?? "Unavailable"],
      ["Records Extracted", m.records_extracted ?? "Unavailable"],
      ["Unique Records", m.unique_records ?? "Unavailable"],
      ["Duplicates Removed", m.duplicates_removed ?? "Unavailable"],
      ["Needs Validation", m.records_requiring_validation ?? "Unavailable"],
      ["Missing Info", m.records_with_missing_info ?? "Unavailable"],
      ["Duration", m.execution_duration_seconds != null ? `${m.execution_duration_seconds}s` : "Unavailable"],
      ["Actions Performed", m.actions_performed ?? "Unavailable"],
    ];
    el("metrics-grid").innerHTML = cards.map(([label, val]) => `
      <div class="metric-card">
        <div class="metric-label">${escapeHtml(label)}</div>
        <div class="metric-val">${escapeHtml(val)}</div>
      </div>
    `).join("");

    const dedup = doc.deduplication || {};
    const notesEl = el("dedup-notes");
    if (dedup.duplicates_removed > 0 && dedup.groups?.length) {
      notesEl.classList.remove("hidden");
      notesEl.innerHTML = `<strong>Deduplication Log:</strong> Removed ${dedup.duplicates_removed} duplicate(s): ` +
        dedup.groups.map((g) => escapeHtml(g.match_reason)).join(" · ");
    } else {
      notesEl.classList.add("hidden");
    }
  }

  function renderResults() {
    const doc = state.currentTask;
    if (!doc) return;
    const cols = doc.output_schema || [];
    const allRecords = doc.records || [];

    const emptyMsg = el("no-records-msg");
    const tableWrap = document.querySelector(".table-wrapper");

    if (allRecords.length === 0) {
      tableWrap.classList.add("hidden");
      emptyMsg.classList.remove("hidden");
      emptyMsg.textContent = ["Ready", "Planning", "Running"].includes(doc.status)
        ? "Waiting for extracted records from live browser execution..."
        : "No verified data found for this task.";
      return;
    }

    tableWrap.classList.remove("hidden");
    emptyMsg.classList.add("hidden");

    let filtered = allRecords.filter((rec) => {
      if (state.filterStatus !== "all" && rec.validation_status !== state.filterStatus) return false;
      if (state.searchQuery) {
        const hay = JSON.stringify(rec.fields).toLowerCase() + " " + (rec.source_url || "").toLowerCase();
        if (!hay.includes(state.searchQuery)) return false;
      }
      return true;
    });

    if (state.sortKey) {
      filtered.sort((a, b) => {
        const av = String(a.fields?.[state.sortKey] ?? "").toLowerCase();
        const bv = String(b.fields?.[state.sortKey] ?? "").toLowerCase();
        return state.sortAsc ? av.localeCompare(bv) : bv.localeCompare(av);
      });
    }

    const totalPages = Math.max(1, Math.ceil(filtered.length / state.pageSize));
    if (state.page > totalPages) state.page = totalPages;
    const start = (state.page - 1) * state.pageSize;
    const paged = filtered.slice(start, start + state.pageSize);

    // Header
    const thead = el("results-thead");
    thead.innerHTML = "";
    const trHead = document.createElement("tr");
    for (const col of cols) {
      const th = document.createElement("th");
      const arrow = state.sortKey === col.key ? (state.sortAsc ? " ▲" : " ▼") : "";
      th.textContent = col.label + arrow;
      th.onclick = () => {
        if (state.sortKey === col.key) state.sortAsc = !state.sortAsc;
        else { state.sortKey = col.key; state.sortAsc = true; }
        renderResults();
      };
      trHead.appendChild(th);
    }
    const thVal = document.createElement("th");
    thVal.textContent = "Validation";
    trHead.appendChild(thVal);
    thead.appendChild(trHead);

    // Rows
    const tbody = el("results-tbody");
    tbody.innerHTML = "";
    for (const rec of paged) {
      const tr = document.createElement("tr");
      if (rec.record_id === state.selectedRecordId) tr.classList.add("selected-row");
      tr.onclick = () => selectRecord(rec.record_id);

      for (const col of cols) {
        const td = document.createElement("td");
        const val = rec.fields?.[col.key];
        if (val == null || String(val).trim() === "") {
          td.innerHTML = '<span class="muted-label">Missing</span>';
        } else if (col.data_type === "url" || /^https?:\/\//i.test(String(val))) {
          const safeUrl = escapeHtml(val);
          td.innerHTML = `<a href="${safeUrl}" target="_blank" rel="noopener noreferrer" onclick="event.stopPropagation()">${safeUrl}</a>`;
        } else {
          td.textContent = Array.isArray(val) ? val.join(", ") : String(val);
        }
        tr.appendChild(td);
      }

      const tdStatus = document.createElement("td");
      tdStatus.innerHTML = `<span class="status-badge ${statusClass(rec.validation_status)}">${escapeHtml(rec.validation_status.replace(/_/g, " "))}</span>`;
      tr.appendChild(tdStatus);
      tbody.appendChild(tr);
    }

    const pgDiv = el("table-pagination");
    pgDiv.classList.toggle("hidden", filtered.length <= state.pageSize);
    el("pg-info").textContent = `Page ${state.page} of ${totalPages} (${filtered.length} records)`;
    el("pg-prev").disabled = state.page <= 1;
    el("pg-next").disabled = state.page >= totalPages;

    if (state.selectedRecordId) {
      renderEvidencePanel(state.selectedRecordId);
    }
  }

  function selectRecord(recordId) {
    state.selectedRecordId = recordId;
    renderResults();
    renderEvidencePanel(recordId);
  }

  function renderEvidencePanel(recordId) {
    const doc = state.currentTask;
    const rec = (doc?.records || []).find((r) => r.record_id === recordId);
    const panel = el("evidence-panel");
    if (!rec) {
      panel.classList.add("hidden");
      return;
    }
    panel.classList.remove("hidden");

    const fieldsHtml = (doc.output_schema || []).map((col) => {
      const val = rec.fields?.[col.key];
      const prov = rec.field_provenance?.[col.key] || (val ? "directly_extracted" : "missing");
      const provLabel = prov.replace(/_/g, " ");
      return `
        <div class="ev-card">
          <div><strong>${escapeHtml(col.label)}</strong><span class="prov-tag prov-${escapeHtml(prov)}">${escapeHtml(provLabel)}</span></div>
          <div style="margin-top:4px;">${val ? escapeHtml(val) : '<span class="muted-label">Missing on source page</span>'}</div>
        </div>
      `;
    }).join("");

    const evidenceHtml = (rec.evidence || []).map((ev) => `
      <div class="ev-card">
        <div><strong>Source:</strong> ${escapeHtml(ev.source_website)}</div>
        <div><strong>Page:</strong> ${escapeHtml(ev.page_title || "Untitled")}</div>
        <div><strong>URL:</strong> <a href="${escapeHtml(ev.source_url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(ev.source_url)}</a></div>
        <div style="margin-top:6px;"><strong>Extracted Evidence:</strong><br/>${escapeHtml(ev.extracted_evidence)}</div>
        <div class="muted-label" style="margin-top:4px;">Captured: ${escapeHtml(new Date(ev.extraction_timestamp).toLocaleString())}</div>
      </div>
    `).join("");

    el("evidence-body").innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">
        <span class="status-badge ${statusClass(rec.validation_status)}">${escapeHtml(rec.validation_status.replace(/_/g, " "))}</span>
        <button id="btn-mark-verified" class="btn btn-primary btn-sm" type="button">Mark Verified</button>
      </div>
      ${rec.validation_notes?.length ? `<div class="ev-card">${rec.validation_notes.map(escapeHtml).join("<br/>")}</div>` : ""}
      <h4 style="margin:10px 0 6px;">Fields &amp; Provenance</h4>
      ${fieldsHtml}
      <h4 style="margin:10px 0 6px;">Source &amp; Verbatim Evidence</h4>
      ${evidenceHtml || '<div class="muted-label">No verbatim evidence snippet attached.</div>'}
    `;

    el("btn-mark-verified").onclick = async () => {
      const updated = await api(`/api/tasks/${doc.task_id}/records/${rec.record_id}/verify`, { method: "POST" });
      state.currentTask = updated;
      renderWorkspace();
      renderEvidencePanel(rec.record_id);
    };
  }

  // Developer JSON View (rendered strictly from state.currentTask)
  function buildJsonNode(val, key = null) {
    const container = document.createElement("div");
    container.className = "json-node";

    if (val !== null && typeof val === "object") {
      const isArr = Array.isArray(val);
      const keys = Object.keys(val);
      const header = document.createElement("div");
      const toggle = document.createElement("span");
      toggle.className = "json-toggle";
      toggle.textContent = "▼ ";
      const keySpan = key !== null ? `<span class="json-key">"${escapeHtml(key)}"</span>: ` : "";
      const summary = isArr ? `[${keys.length}]` : `{${keys.length}}`;
      header.innerHTML = `${keySpan}<span class="muted-label">${summary}</span>`;
      header.prepend(toggle);

      const children = document.createElement("div");
      for (const k of keys) {
        children.appendChild(buildJsonNode(val[k], isArr ? null : k));
      }

      toggle.onclick = () => {
        const collapsed = children.classList.toggle("hidden");
        toggle.textContent = collapsed ? "▶ " : "▼ ";
      };
      container.append(header, children);
      return container;
    }

    const keyHtml = key !== null ? `<span class="json-key">"${escapeHtml(key)}"</span>: ` : "";
    let valHtml;
    if (val === null) valHtml = `<span class="json-null">null</span>`;
    else if (typeof val === "string") valHtml = `<span class="json-str">"${escapeHtml(val.length > 240 ? val.slice(0, 240) + "…" : val)}"</span>`;
    else if (typeof val === "number") valHtml = `<span class="json-num">${val}</span>`;
    else valHtml = `<span class="json-bool">${val}</span>`;

    container.innerHTML = `${keyHtml}${valHtml}`;
    return container;
  }

  el("btn-view-json").addEventListener("click", () => {
    if (!state.currentTask) return;
    const tree = el("json-tree");
    tree.innerHTML = "";
    tree.appendChild(buildJsonNode(state.currentTask));
    el("json-modal").classList.remove("hidden");
  });
  el("btn-close-json").addEventListener("click", () => el("json-modal").classList.add("hidden"));
  el("btn-expand-json").addEventListener("click", () => {
    el("json-tree").querySelectorAll(".hidden").forEach((n) => n.classList.remove("hidden"));
    el("json-tree").querySelectorAll(".json-toggle").forEach((t) => (t.textContent = "▼ "));
  });
  el("btn-collapse-json").addEventListener("click", () => {
    el("json-tree").querySelectorAll(".json-node > div:nth-child(2)").forEach((n, idx) => {
      if (idx > 0) n.classList.add("hidden");
    });
  });
  el("btn-copy-json").addEventListener("click", async () => {
    if (!state.currentTask) return;
    await navigator.clipboard.writeText(JSON.stringify(state.currentTask, null, 2));
    el("btn-copy-json").textContent = "Copied";
    setTimeout(() => (el("btn-copy-json").textContent = "Copy JSON"), 1400);
  });

  // Settings Modal
  el("btn-open-settings").addEventListener("click", async () => {
    const s = await api("/api/settings");
    el("set-provider").value = s.llm_provider || "auto";
    el("set-gemini-model").value = s.gemini_model || "";
    el("set-openai-model").value = s.openai_model || "";
    el("set-compat-url").value = s.openai_compatible_base_url || "";
    el("set-compat-model").value = s.openai_compatible_model || "";
    el("set-cse-cx").value = s.google_cse_cx || "";
    el("badge-gemini").textContent = s.has_keys?.gemini ? "(configured)" : "";
    el("badge-openai").textContent = s.has_keys?.openai ? "(configured)" : "";
    el("badge-anthropic").textContent = s.has_keys?.anthropic ? "(configured)" : "";
    el("badge-cse").textContent = s.has_keys?.google_cse ? "(configured)" : "";
    el("settings-modal").classList.remove("hidden");
  });
  el("btn-close-settings").addEventListener("click", () => el("settings-modal").classList.add("hidden"));

  el("settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const payload = {
      llm_provider: el("set-provider").value,
      gemini_model: el("set-gemini-model").value.trim(),
      openai_model: el("set-openai-model").value.trim(),
      openai_compatible_base_url: el("set-compat-url").value.trim(),
      openai_compatible_model: el("set-compat-model").value.trim(),
    };
    if (el("set-gemini-key").value.trim()) payload.gemini_api_key = el("set-gemini-key").value.trim();
    if (el("set-openai-key").value.trim()) payload.openai_api_key = el("set-openai-key").value.trim();
    if (el("set-anthropic-key").value.trim()) payload.anthropic_api_key = el("set-anthropic-key").value.trim();
    if (el("set-cse-key").value.trim()) payload.google_cse_api_key = el("set-cse-key").value.trim();
    if (el("set-cse-cx").value.trim()) payload.google_cse_cx = el("set-cse-cx").value.trim();

    await api("/api/settings", { method: "POST", body: JSON.stringify(payload) });
    el("settings-modal").classList.add("hidden");
    loadHealthAndHistory();
  });

  loadHealthAndHistory();
})();
