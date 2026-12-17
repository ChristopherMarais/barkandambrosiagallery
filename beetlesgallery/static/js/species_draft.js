// Inline species & synonym draft editor for Taxonomy Edit mode (PR-T3).
// Self-contained module: activates ONLY when #taxonomy-browser-root has [data-kg-edit]
// AND /taxonomy/species-draft/status/ returns { can_edit_species: true }.
(function () {
  "use strict";

  var STATUS_URL  = "/taxonomy/species-draft/status/";
  var STAGE_URL   = "/taxonomy/species-draft/stage/";
  var UNSTAGE_URL = "/taxonomy/species-draft/unstage/";
  var DISCARD_URL = "/taxonomy/species-draft/discard/";
  var PUBLISH_URL = "/taxonomy/species-draft/publish/";

  var browserRoot = document.getElementById("taxonomy-browser-root");
  if (!browserRoot) return;

  var state = {
    active: false,
    checking: false,
    canEdit: null,
    status: null,
    speciesCache: {},
    speciesFetching: {},
    speciesFetchFailedAt: {},
    applyingDom: false,
    decoratePending: false,
    decorateRafId: null,
    panelObserver: null
  };

  var PANEL_OBSERVER_OPTS = { childList: true, subtree: true };
  var FETCH_RETRY_COOLDOWN_MS = 5000;

  var ESC_MAP = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  function esc(val) {
    return String(val == null ? "" : val).replace(/[&<>"']/g, function (ch) { return ESC_MAP[ch]; });
  }

  function getCsrfToken() {
    var input = document.querySelector('#taxonomy-csrf-holder input[name="csrfmiddlewaretoken"]') ||
      document.querySelector('input[name="csrfmiddlewaretoken"]');
    if (input && input.value && input.value !== "NOTPROVIDED") return input.value;
    var meta = document.querySelector('meta[name="csrf-token"]');
    if (meta && meta.content && meta.content !== "NOTPROVIDED") return meta.content;
    var staging = document.cookie.match(/(?:^|;\s*)staging_csrftoken=([^;]+)/);
    if (staging) return decodeURIComponent(staging[1]);
    var match = document.cookie.match(/(?:^|;\s*)(?:staging_)?csrftoken=([^;]+)/);
    return match ? decodeURIComponent(match[1]) : "";
  }

  function apiGet(url) {
    return fetch(url, {
      credentials: "same-origin",
      headers: { "Accept": "application/json", "X-Requested-With": "XMLHttpRequest" }
    })
      .then(function (res) {
        return res.json().catch(function () { return {}; }).then(function (data) {
          return { ok: res.ok, status: res.status, data: data };
        });
      });
  }

  function apiPost(url, bodyObj) {
    return fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-Requested-With": "XMLHttpRequest",
        "X-CSRFToken": getCsrfToken()
      },
      body: JSON.stringify(bodyObj || {})
    }).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (data) {
        return { ok: res.ok, status: res.status, data: data };
      });
    });
  }

  function injectStyles() {
    if (document.getElementById("species-draft-styles")) return;
    var style = document.createElement("style");
    style.id = "species-draft-styles";
    style.textContent = [
      ".sd-bar{display:flex;flex-direction:column;gap:0.5rem;padding:0.65rem 0.9rem;margin-bottom:0.75rem;border:1px solid #d1d5db;border-radius:0.625rem;background:#f9fafb;color:#1f2937;font-size:0.85rem;}",
      ".sd-bar-row{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:0.5rem 0.85rem;}",
      ".sd-bar-left{display:flex;flex-wrap:wrap;align-items:center;gap:0.5rem 0.65rem;}",
      ".sd-bar-title{font-weight:700;color:#111827;}",
      ".sd-bar-actions{display:flex;flex-wrap:wrap;align-items:center;gap:0.45rem;}",
      ".sd-pill{display:inline-flex;align-items:center;gap:0.25rem;padding:0.12rem 0.55rem;border-radius:999px;font-size:0.75rem;font-weight:600;border:1px solid #d1d5db;background:#fff;color:#4b5563;}",
      ".sd-pill--draft{background:#fef3c7;border-color:#f59e0b;color:#78350f;}",
      ".sd-pill--locked{background:#fee2e2;border-color:#fca5a5;color:#991b1b;}",
      ".sd-pill--new{background:#dcfce7;border-color:#86efac;color:#166534;}",
      ".sd-pill--remove{background:#fee2e2;border-color:#fca5a5;color:#991b1b;}",
      ".sd-new-species-list{display:flex;flex-wrap:wrap;gap:0.4rem;padding-top:0.45rem;border-top:1px solid #e5e7eb;}",
      ".sd-new-chip{display:inline-flex;flex-wrap:wrap;align-items:center;gap:0.4rem;padding:0.25rem 0.55rem;border:1px solid #bbf7d0;border-radius:0.5rem;background:#f0fdf4;font-size:0.8rem;color:#14532d;}",
      ".sd-btn-xs{padding:0.2rem 0.55rem;font-size:0.75rem;line-height:1.25;border-radius:0.375rem;border:1px solid #d1d5db;background:#fff;color:#374151;font-weight:600;cursor:pointer;}",
      ".sd-btn-xs:hover:not(:disabled){background:#f3f4f6;color:#111827;}",
      ".sd-btn-xs:disabled{opacity:0.5;cursor:not-allowed;}",
      ".sd-btn-xs--danger{color:#991b1b;border-color:#fecaca;}",
      ".sd-btn-xs--danger:hover:not(:disabled){background:#fef2f2;color:#7f1d1d;}",
      ".sd-btn-sm{padding:0.35rem 0.7rem;font-size:0.8rem;line-height:1.25;}",
      ".sd-inline-toolbar{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:0.5rem;margin-bottom:0.55rem;padding-bottom:0.45rem;border-bottom:1px solid #f3f4f6;}",
      ".sd-inline-meta{display:flex;flex-wrap:wrap;align-items:center;gap:0.4rem;}",
      ".sd-staged-preview{margin:0 0 0.6rem;padding:0.5rem 0.65rem;border:1px solid #fde68a;border-radius:0.5rem;background:#fffbeb;font-size:0.8rem;color:#78350f;}",
      ".sd-staged-preview ul{list-style:none;margin:0.35rem 0 0;padding:0;}",
      ".sd-staged-preview li{padding:0.15rem 0;}",
      ".sd-syn-list{list-style:none;margin:0;padding:0;}",
      ".sd-syn-row{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:0.4rem 0.75rem;padding:0.4rem 0;border-bottom:1px solid #f3f4f6;font-size:0.85rem;color:#1f2937;}",
      ".sd-syn-row--removed{opacity:0.65;text-decoration:line-through;}",
      ".sd-syn-row--staged{background:#fffbeb;padding-left:0.45rem;padding-right:0.45rem;border-radius:0.375rem;}",
      ".sd-syn-row--added{background:#f0fdf4;padding-left:0.45rem;padding-right:0.45rem;border-radius:0.375rem;}",
      ".sd-syn-main{display:flex;flex-wrap:wrap;align-items:baseline;gap:0.35rem;min-width:0;flex:1 1 auto;}",
      ".sd-syn-actions{display:inline-flex;align-items:center;gap:0.3rem;flex-shrink:0;}",
      ".sd-dialog{width:min(44rem,calc(100vw - 1.5rem));max-height:min(88vh,52rem);padding:0;border:0;border-radius:0.875rem;box-shadow:0 20px 50px rgba(0,0,0,0.28);background:#fff;color:#111827;}",
      ".sd-dialog[open]{display:flex;flex-direction:column;}",
      ".sd-dialog::backdrop{background:rgba(17,24,39,0.5);}",
      ".sd-dialog-head{display:flex;align-items:center;justify-content:space-between;gap:0.75rem;padding:1rem 1.25rem;border-bottom:1px solid #e5e7eb;}",
      ".sd-dialog-head h3{margin:0;font-size:1.05rem;font-weight:700;color:#111827;}",
      ".sd-dialog-close{width:2rem;height:2rem;border:0;border-radius:999px;background:transparent;font-size:1.25rem;line-height:1;color:#6b7280;cursor:pointer;}",
      ".sd-dialog-close:hover{background:#f3f4f6;color:#111827;}",
      ".sd-dialog-body{padding:1rem 1.25rem;overflow-y:auto;flex:1 1 auto;min-height:0;}",
      ".sd-dialog-foot{display:flex;flex-wrap:wrap;align-items:center;justify-content:flex-end;gap:0.5rem;padding:0.75rem 1.25rem;border-top:1px solid #e5e7eb;background:#f9fafb;border-radius:0 0 0.875rem 0.875rem;}",
      ".sd-form-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:0.75rem 1rem;}",
      "@media (max-width:639px){.sd-form-grid{grid-template-columns:1fr;}}",
      ".sd-field{display:flex;flex-direction:column;gap:0.25rem;font-size:0.8125rem;color:#374151;}",
      ".sd-field--wide{grid-column:1 / -1;}",
      ".sd-field label{font-weight:600;color:#374151;}",
      ".sd-field input,.sd-field textarea{width:100%;box-sizing:border-box;padding:0.45rem 0.65rem;font-size:0.875rem;color:#111827;background:#fff;border:1px solid #d1d5db;border-radius:0.5rem;}",
      ".sd-field input[readonly]{background:#f3f4f6;color:#6b7280;}",
      ".sd-field small{font-size:0.75rem;color:#6b7280;}",
      ".sd-alert{margin:0 0 0.75rem;padding:0.55rem 0.75rem;border-radius:0.5rem;font-size:0.85rem;}",
      ".sd-alert--error{background:#fef2f2;border:1px solid #fecaca;color:#991b1b;}",
      ".sd-alert--info{background:#f9fafb;border:1px solid #e5e7eb;color:#374151;}",
      ".sd-alert--warn{background:#fffbeb;border:1px solid #fde68a;color:#78350f;}",
      ".sd-alert--ok{background:#f0fdf4;border:1px solid #bbf7d0;color:#166534;}",
      ".sd-review-item{padding:0.75rem;border:1px solid #e5e7eb;border-radius:0.625rem;margin-bottom:0.65rem;background:#fff;}",
      ".sd-review-item-head{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:0.4rem;margin-bottom:0.4rem;}",
      ".sd-review-blast{font-size:0.78rem;color:#4b5563;margin:0.25rem 0 0.45rem;}",
      ".sd-diff-list{list-style:none;margin:0;padding:0;font-size:0.82rem;}",
      ".sd-diff-list li{padding:0.18rem 0;border-top:1px solid #f3f4f6;}",
      ".sd-diff-del{color:#991b1b;background:#fef2f2;text-decoration:line-through;padding:0 0.25rem;border-radius:0.2rem;}",
      ".sd-diff-ins{color:#166534;background:#f0fdf4;text-decoration:none;padding:0 0.25rem;border-radius:0.2rem;}",
      ".sd-version-item{padding:0.65rem 0;border-bottom:1px solid #e5e7eb;font-size:0.84rem;}",
      ".sd-version-item:last-child{border-bottom:0;}",
      "#taxonomy-browser-root:not([data-kg-edit]) .sd-bar,#taxonomy-browser-root:not([data-kg-edit]) .sd-inline-toolbar,#taxonomy-browser-root:not([data-kg-edit]) .sd-staged-preview,#taxonomy-browser-root:not([data-kg-edit]) .sd-syn-actions,#taxonomy-browser-root:not([data-kg-edit]) .sd-syn-row--added{display:none !important;}"
    ].join("\n");
    document.head.appendChild(style);
  }

  function isEditMode() {
    return browserRoot.hasAttribute("data-kg-edit");
  }

  function isLockedByOther() {
    var st = state.status;
    return Boolean(st && st.locked_by && !st.is_mine && !st.is_expired);
  }

  function getOrCreateBar() {
    var bar = document.getElementById("species-draft-bar");
    if (bar) return bar;
    bar = document.createElement("div");
    bar.id = "species-draft-bar";
    bar.className = "sd-bar";
    bar.setAttribute("data-testid", "species-draft-bar");
    bar.setAttribute("role", "region");
    bar.setAttribute("aria-label", "Species and synonym draft controls");

    var editBanner = document.getElementById("taxonomy-edit-banner");
    var container = browserRoot.querySelector(".taxonomy-browser-container");
    if (editBanner && editBanner.parentNode === browserRoot) {
      editBanner.insertAdjacentElement("afterend", bar);
    } else if (container && container.parentNode === browserRoot) {
      container.insertAdjacentElement("beforebegin", bar);
    } else {
      browserRoot.prepend(bar);
    }
    return bar;
  }

  function getStagedChanges() {
    return (state.status && state.status.changes) || [];
  }

  function findStagedSpeciesEdit(speciesId) {
    var changes = getStagedChanges();
    for (var i = 0; i < changes.length; i++) {
      if ((changes[i].kind === "edit_species" || changes[i].kind === "add_species") && changes[i].target_id === speciesId) {
        return changes[i];
      }
    }
    return null;
  }

  function getStagedSynonymMap(speciesId) {
    var byId = {};
    var added = [];
    var changes = getStagedChanges();
    for (var i = 0; i < changes.length; i++) {
      var ch = changes[i];
      if (ch.species_id !== speciesId) continue;
      if (ch.kind === "add_synonym") {
        added.push(ch);
      } else if (ch.kind === "edit_synonym" || ch.kind === "delete_synonym") {
        byId[ch.target_id] = ch;
      }
    }
    return { byId: byId, added: added };
  }

  function renderBar() {
    if (!state.active || !state.canEdit || !state.status) return;
    var bar = getOrCreateBar();
    bar.style.display = "";

    var st = state.status;
    var changes = st.changes || [];
    var lockedOther = Boolean(st.locked_by && !st.is_mine);
    var blocked = isLockedByOther();
    var versions = st.recent_versions || [];

    var pillHtml = "";
    if (lockedOther) {
      var noun = changes.length === 1 ? "staged change" : "staged changes";
      pillHtml = '<span class="sd-pill sd-pill--locked" data-testid="sd-lock-pill">Species draft locked by ' +
        esc(st.locked_by) + ' (' + changes.length + ' ' + noun + ')' +
        (st.is_expired ? ' &middot; expired' : '') + '</span>';
    } else if (st.is_mine && changes.length > 0) {
      var mineNoun = changes.length === 1 ? "staged change" : "staged changes";
      pillHtml = '<span class="sd-pill sd-pill--draft" data-testid="sd-count-pill">Species draft: ' +
        changes.length + ' ' + mineNoun + '</span>';
    } else {
      pillHtml = '<span class="sd-pill" data-testid="sd-idle-pill">No staged species changes</span>';
    }

    var actionsHtml =
      '<button type="button" class="btn-secondary sd-btn-sm" data-sd-action="add-species" data-testid="sd-add-species-btn"' +
      (blocked ? ' disabled title="Locked by ' + esc(st.locked_by) + '"' : '') + '>+ Add species</button>';

    if (st.is_mine && changes.length > 0) {
      actionsHtml +=
        '<button type="button" class="btn-primary sd-btn-sm" data-sd-action="open-review" data-testid="sd-review-publish-btn">Review &amp; publish version</button>' +
        '<button type="button" class="btn-secondary sd-btn-sm" data-sd-action="discard" data-testid="sd-discard-btn">Discard draft</button>';
    } else if (lockedOther && (st.is_superuser || st.is_expired)) {
      actionsHtml +=
        '<button type="button" class="btn-secondary sd-btn-sm" data-sd-action="force-discard" data-testid="sd-force-discard-btn">' +
        (st.is_expired ? 'Discard expired draft' : 'Force discard draft') + '</button>';
    }

    if (versions.length > 0) {
      actionsHtml +=
        '<button type="button" class="btn-secondary sd-btn-sm" data-sd-action="open-versions" data-testid="sd-versions-btn">Versions (' + versions.length + ')</button>';
    }

    var newSpeciesChips = "";
    if (st.is_mine) {
      var addedSpecies = changes.filter(function (c) { return c.kind === "add_species"; });
      if (addedSpecies.length > 0) {
        newSpeciesChips = '<div class="sd-new-species-list" data-testid="sd-staged-new-species">' +
          addedSpecies.map(function (ch) {
            var after = ch.after || {};
            var synCount = changes.filter(function (c) { return c.kind === "add_synonym" && c.species_id === ch.target_id; }).length;
            return '<div class="sd-new-chip">' +
              '<span class="sd-pill sd-pill--new">Draft: new</span>' +
              '<i>' + esc(after.scientific_name || ch.target_id) + '</i>' +
              '<span>(ID ' + esc(ch.target_id) + (synCount ? ', ' + synCount + ' syn.' : '') + ')</span>' +
              '<button type="button" class="sd-btn-xs" data-sd-action="edit-staged-species" data-species-id="' + esc(ch.target_id) + '">Edit</button>' +
              '<button type="button" class="sd-btn-xs" data-sd-action="add-synonym" data-species-id="' + esc(ch.target_id) + '">+ Synonym</button>' +
              '<button type="button" class="sd-btn-xs sd-btn-xs--danger" data-sd-action="unstage" data-change-id="' + esc(ch.id) + '">Undo</button>' +
            '</div>';
          }).join("") +
        '</div>';
      }
    }

    bar.innerHTML =
      '<div class="sd-bar-row">' +
        '<div class="sd-bar-left"><span class="sd-bar-title">Species &amp; synonyms</span>' + pillHtml + '</div>' +
        '<div class="sd-bar-actions">' + actionsHtml + '</div>' +
      '</div>' + newSpeciesChips;
  }

  function currentOpenSpeciesId() {
    var panel = document.getElementById("species-detail-panel");
    if (!panel || panel.classList.contains("hidden")) return null;
    var code = panel.querySelector("#accepted-id-value");
    return code ? (code.textContent || "").trim() : null;
  }

  function fetchSpeciesDetails(speciesId, force) {
    if (!speciesId) return;
    if (!force && state.speciesCache[speciesId]) return;
    if (state.speciesFetching[speciesId]) return;
    if (!force && state.speciesFetchFailedAt[speciesId] &&
        (Date.now() - state.speciesFetchFailedAt[speciesId]) < FETCH_RETRY_COOLDOWN_MS) {
      return;
    }
    state.speciesFetching[speciesId] = true;
    apiGet(STATUS_URL + "?species_id=" + encodeURIComponent(speciesId))
      .then(function (res) {
        delete state.speciesFetching[speciesId];
        if (!res.ok || !res.data || !res.data.can_edit_species) {
          state.speciesFetchFailedAt[speciesId] = Date.now();
          return;
        }
        delete state.speciesFetchFailedAt[speciesId];
        state.status = res.data;
        state.speciesCache[speciesId] = {
          species: res.data.species || null,
          synonyms: res.data.synonyms || []
        };
        renderBar();
        decorateDetailPanel();
      })
      .catch(function () {
        delete state.speciesFetching[speciesId];
        state.speciesFetchFailedAt[speciesId] = Date.now();
      });
  }

  function observePanel() {
    var panel = document.getElementById("species-detail-panel");
    if (!panel || !state.panelObserver || !state.active) return;
    state.panelObserver.observe(panel, PANEL_OBSERVER_OPTS);
  }

  function withPanelObserverPaused(fn) {
    var obs = state.panelObserver;
    if (obs) {
      obs.disconnect();
      obs.takeRecords();
    }
    state.applyingDom = true;
    try {
      return fn();
    } finally {
      state.applyingDom = false;
      if (obs && state.panelObserver === obs && state.active) {
        obs.takeRecords();
        observePanel();
      }
    }
  }

  function cancelScheduledDecorate() {
    if (state.decorateRafId !== null) {
      if (typeof cancelAnimationFrame === "function") {
        cancelAnimationFrame(state.decorateRafId);
      } else {
        clearTimeout(state.decorateRafId);
      }
      state.decorateRafId = null;
    }
    state.decoratePending = false;
  }

  function scheduleDecorateDetailPanel() {
    if (!state.active || !state.canEdit || !state.status || state.applyingDom || state.decoratePending) return;
    state.decoratePending = true;
    var run = function () {
      state.decorateRafId = null;
      state.decoratePending = false;
      if (!state.active || state.applyingDom) return;
      decorateDetailPanel();
    };
    if (typeof requestAnimationFrame === "function") {
      state.decorateRafId = requestAnimationFrame(run);
    } else {
      state.decorateRafId = setTimeout(run, 0);
    }
  }

  function decorateDetailPanel() {
    if (!state.active || !state.canEdit || !state.status || state.applyingDom) return;
    cancelScheduledDecorate();
    var speciesId = currentOpenSpeciesId();
    if (!speciesId) return;

    if (!state.speciesCache[speciesId]) {
      fetchSpeciesDetails(speciesId, false);
    }

    withPanelObserverPaused(function () {
      decorateTaxonomyDetails(speciesId);
      decorateSynonymsSection(speciesId);
    });
  }

  function decorateTaxonomyDetails(speciesId) {
    var sec = document.getElementById("taxonomy-details-section");
    if (!sec) return;
    var body = sec.querySelector(".kg-collapsible-body");
    if (!body) return;

    var blocked = isLockedByOther();
    var lockedBy = (state.status && state.status.locked_by) || "";
    var isMine = Boolean(state.status && state.status.is_mine);
    var staged = isMine ? findStagedSpeciesEdit(speciesId) : null;
    var wantsPreview = Boolean(staged && staged.diffs && staged.diffs.length > 0);
    var renderKey = JSON.stringify([
      speciesId,
      blocked ? 1 : 0,
      lockedBy,
      isMine ? 1 : 0,
      staged ? { id: staged.id, u: staged.updated_at || "", d: staged.diffs || [] } : null
    ]);

    var oldBar = body.querySelector("[data-sd-species-toolbar]");
    var oldPreview = body.querySelector("[data-sd-species-preview]");
    if (oldBar && oldBar.getAttribute("data-sd-render-key") === renderKey &&
        wantsPreview === Boolean(oldPreview)) {
      return;
    }

    if (oldBar) oldBar.remove();
    if (oldPreview) oldPreview.remove();

    var toolbar = document.createElement("div");
    toolbar.className = "sd-inline-toolbar";
    toolbar.setAttribute("data-sd-species-toolbar", speciesId);
    toolbar.setAttribute("data-sd-render-key", renderKey);

    var metaHtml = staged
      ? '<span class="sd-pill sd-pill--draft" data-testid="sd-species-draft-badge">Draft: ' + (staged.diffs || []).length + ' change' + ((staged.diffs || []).length === 1 ? '' : 's') + '</span>' +
        '<button type="button" class="sd-btn-xs sd-btn-xs--danger" data-sd-action="unstage" data-change-id="' + esc(staged.id) + '">Undo draft</button>'
      : '<span style="font-size:0.78rem;color:#6b7280;">Accepted species record</span>';

    toolbar.innerHTML =
      '<div class="sd-inline-meta">' + metaHtml + '</div>' +
      '<button type="button" class="sd-btn-xs" data-sd-action="edit-species" data-species-id="' + esc(speciesId) + '" data-testid="sd-edit-species-btn"' +
      (blocked ? ' disabled title="Locked by ' + esc(lockedBy) + '"' : '') + '>Edit species</button>';

    body.prepend(toolbar);

    if (wantsPreview) {
      var preview = document.createElement("div");
      preview.className = "sd-staged-preview";
      preview.setAttribute("data-sd-species-preview", speciesId);
      preview.innerHTML =
        '<strong>Staged changes (not live until published):</strong>' +
        '<ul>' + staged.diffs.map(function (d) {
          return '<li><span>' + esc(d.label) + ':</span> ' +
            '<del class="sd-diff-del">' + esc(d.before || "(empty)") + '</del> &rarr; ' +
            '<ins class="sd-diff-ins">' + esc(d.after || "(empty)") + '</ins></li>';
        }).join("") + '</ul>';
      toolbar.insertAdjacentElement("afterend", preview);
    }
  }

  function formatSynonymAuthority(syn) {
    var auth = syn.described_scientific_name_authority || syn.authority || "";
    var year = syn.year || "";
    if (year && auth && auth.indexOf(year) !== -1) return auth;
    return [auth, year].filter(Boolean).join(", ");
  }

  function decorateSynonymsSection(speciesId) {
    var sec = document.getElementById("synonyms-section");
    if (!sec) return;
    if (sec.querySelector(".loading-spinner")) return;
    var body = sec.querySelector(".kg-collapsible-body");
    if (!body) return;

    var cached = state.speciesCache[speciesId];
    var blocked = isLockedByOther();
    var lockedBy = (state.status && state.status.locked_by) || "";
    var isMine = Boolean(state.status && state.status.is_mine);
    var stagedMap = isMine ? getStagedSynonymMap(speciesId) : { byId: {}, added: [] };
    var stagedCount = Object.keys(stagedMap.byId).length + stagedMap.added.length;

    if (!cached) {
      // Cache still loading: still show the toolbar button immediately
      var loadingKey = JSON.stringify(["loading", speciesId, blocked ? 1 : 0, lockedBy]);
      var existingBar = body.querySelector("[data-sd-syn-toolbar]");
      if (existingBar && existingBar.getAttribute("data-sd-render-key") === loadingKey) {
        return;
      }
      if (existingBar) existingBar.remove();
      var loadingBar = document.createElement("div");
      loadingBar.className = "sd-inline-toolbar";
      loadingBar.setAttribute("data-sd-syn-toolbar", speciesId);
      loadingBar.setAttribute("data-sd-render-key", loadingKey);
      loadingBar.innerHTML =
        '<div class="sd-inline-meta"><span style="font-size:0.78rem;color:#6b7280;">Described names &amp; synonyms</span></div>' +
        '<button type="button" class="sd-btn-xs" data-sd-action="add-synonym" data-species-id="' + esc(speciesId) + '" data-testid="sd-add-synonym-btn"' +
        (blocked ? ' disabled title="Locked by ' + esc(lockedBy) + '"' : '') + '>+ Add synonym</button>';
      body.prepend(loadingBar);
      return;
    }

    var liveSynonyms = cached.synonyms || [];
    var renderKey = JSON.stringify([
      "full",
      speciesId,
      blocked ? 1 : 0,
      lockedBy,
      isMine ? 1 : 0,
      liveSynonyms,
      stagedMap
    ]);
    if (body.getAttribute("data-sd-render-key") === renderKey &&
        body.querySelector("[data-sd-syn-toolbar]")) {
      return;
    }

    var rowsHtml = "";

    liveSynonyms.forEach(function (syn) {
      var ch = stagedMap.byId[syn.name_id];
      var isDeleted = ch && ch.kind === "delete_synonym";
      var isEdited = ch && ch.kind === "edit_synonym";
      var shown = isEdited ? (ch.after || syn) : syn;
      var name = shown.described_scientific_name || [shown.genus, shown.species].filter(Boolean).join(" ") || "(empty)";
      var tail = formatSynonymAuthority(shown);
      var rowClass = "sd-syn-row" + (isDeleted ? " sd-syn-row--removed" : (isEdited ? " sd-syn-row--staged" : ""));

      var badgeHtml = "";
      if (isDeleted) {
        badgeHtml = '<span class="sd-pill sd-pill--remove">Draft: remove</span>';
      } else if (isEdited) {
        badgeHtml = '<span class="sd-pill sd-pill--draft">Draft: edited</span>';
      }

      var btnsHtml = "";
      if (isDeleted) {
        btnsHtml = '<button type="button" class="sd-btn-xs" data-sd-action="unstage" data-change-id="' + esc(ch.id) + '">Undo</button>';
      } else {
        btnsHtml =
          '<button type="button" class="sd-btn-xs" data-sd-action="edit-synonym" data-species-id="' + esc(speciesId) + '" data-name-id="' + esc(syn.name_id) + '"' + (blocked ? ' disabled' : '') + '>Edit</button>' +
          '<button type="button" class="sd-btn-xs sd-btn-xs--danger" data-sd-action="delete-synonym" data-species-id="' + esc(speciesId) + '" data-name-id="' + esc(syn.name_id) + '"' + (blocked ? ' disabled' : '') + '>Remove</button>';
        if (isEdited) {
          btnsHtml += '<button type="button" class="sd-btn-xs" data-sd-action="unstage" data-change-id="' + esc(ch.id) + '">Undo</button>';
        }
      }

      rowsHtml +=
        '<li class="' + rowClass + '" data-sd-syn-id="' + esc(syn.name_id) + '">' +
          '<div class="sd-syn-main">' +
            '<i style="font-style:italic;">' + esc(name) + '</i>' +
            (tail ? '<span style="color:#6b7280;">' + esc(tail) + '</span>' : '') +
            badgeHtml +
          '</div>' +
          '<div class="sd-syn-actions">' + btnsHtml + '</div>' +
        '</li>';
    });

    stagedMap.added.forEach(function (ch) {
      var syn = ch.after || {};
      var name = syn.described_scientific_name || [syn.genus, syn.species].filter(Boolean).join(" ") || "(empty)";
      var tail = formatSynonymAuthority(syn);
      rowsHtml +=
        '<li class="sd-syn-row sd-syn-row--added" data-sd-syn-id="' + esc(ch.target_id) + '">' +
          '<div class="sd-syn-main">' +
            '<i style="font-style:italic;">' + esc(name) + '</i>' +
            (tail ? '<span style="color:#6b7280;">' + esc(tail) + '</span>' : '') +
            '<span class="sd-pill sd-pill--new">Draft: new</span>' +
          '</div>' +
          '<div class="sd-syn-actions">' +
            '<button type="button" class="sd-btn-xs" data-sd-action="edit-synonym" data-species-id="' + esc(speciesId) + '" data-name-id="' + esc(ch.target_id) + '">Edit</button>' +
            '<button type="button" class="sd-btn-xs sd-btn-xs--danger" data-sd-action="unstage" data-change-id="' + esc(ch.id) + '">Undo</button>' +
          '</div>' +
        '</li>';
    });

    var toolbarHtml =
      '<div class="sd-inline-toolbar" data-sd-syn-toolbar="' + esc(speciesId) + '">' +
        '<div class="sd-inline-meta">' +
          (stagedCount > 0
            ? '<span class="sd-pill sd-pill--draft" data-testid="sd-syn-draft-badge">Draft: ' + stagedCount + ' synonym change' + (stagedCount === 1 ? '' : 's') + '</span>'
            : '<span style="font-size:0.78rem;color:#6b7280;">Described names &amp; synonyms</span>') +
        '</div>' +
        '<button type="button" class="sd-btn-xs" data-sd-action="add-synonym" data-species-id="' + esc(speciesId) + '" data-testid="sd-add-synonym-btn"' +
        (blocked ? ' disabled title="Locked by ' + esc(lockedBy) + '"' : '') + '>+ Add synonym</button>' +
      '</div>';

    body.setAttribute("data-sd-render-key", renderKey);
    body.innerHTML = toolbarHtml +
      (rowsHtml
        ? '<ul class="sd-syn-list">' + rowsHtml + '</ul>'
        : '<p style="font-size:0.85rem;color:#6b7280;font-style:italic;margin:0;">None recorded</p>');
  }

  // ---------- Dialog helpers ----------
  function ensureDialog(id, ariaLabel) {
    var dlg = document.getElementById(id);
    if (dlg) return dlg;
    dlg = document.createElement("dialog");
    dlg.id = id;
    dlg.className = "sd-dialog";
    dlg.setAttribute("data-testid", id);
    dlg.setAttribute("aria-label", ariaLabel);
    dlg.addEventListener("click", function (e) {
      if (e.target === dlg) dlg.close();
    });
    document.body.appendChild(dlg);
    return dlg;
  }

  function openSpeciesDialog(mode, speciesId) {
    if (mode === "edit" && speciesId && !state.speciesCache[speciesId] && !findStagedSpeciesEdit(speciesId)) {
      apiGet(STATUS_URL + "?species_id=" + encodeURIComponent(speciesId)).then(function (res) {
        if (res.ok && res.data && res.data.can_edit_species) {
          applyStatusUpdate(res.data, speciesId);
        }
        renderSpeciesDialog(mode, speciesId);
      }).catch(function () {
        renderSpeciesDialog(mode, speciesId);
      });
      return;
    }
    renderSpeciesDialog(mode, speciesId);
  }

  function renderSpeciesDialog(mode, speciesId) {
    var dlg = ensureDialog("sd-species-dialog", mode === "add" ? "Add species" : "Edit species");
    var initial = {};
    if (mode === "edit") {
      var staged = findStagedSpeciesEdit(speciesId);
      var live = (state.speciesCache[speciesId] && state.speciesCache[speciesId].species) || {};
      initial = staged ? Object.assign({}, live, staged.after || {}) : Object.assign({}, live);
      initial.valid_species_id = speciesId;
    }

    var title = mode === "add" ? "Add new species to draft" : "Edit species in draft";
    dlg.innerHTML =
      '<div class="sd-dialog-head">' +
        '<h3>' + esc(title) + '</h3>' +
        '<button type="button" class="sd-dialog-close" data-sd-close aria-label="Close">&times;</button>' +
      '</div>' +
      '<form id="sd-species-form" novalidate>' +
        '<div class="sd-dialog-body">' +
          '<div id="sd-species-error" class="sd-alert sd-alert--error" style="display:none;" role="alert"></div>' +
          '<div class="sd-form-grid">' +
            '<div class="sd-field">' +
              '<label for="sd-sp-id">Valid species ID</label>' +
              '<input id="sd-sp-id" name="valid_species_id" type="text" value="' + esc(initial.valid_species_id || "") + '"' +
                (mode === "edit" ? ' readonly' : ' placeholder="Leave blank to auto-generate"') + '>' +
              (mode === "add" ? '<small>Optional custom ID; auto-generates next numeric ID if blank.</small>' : '') +
            '</div>' +
            '<div class="sd-field">' +
              '<label for="sd-sp-sci">Scientific name *</label>' +
              '<input id="sd-sp-sci" name="scientific_name" type="text" required value="' + esc(initial.scientific_name || "") + '" placeholder="e.g. Ips typographus">' +
            '</div>' +
            '<div class="sd-field sd-field--wide">' +
              '<label for="sd-sp-sci-auth">Scientific name authority</label>' +
              '<input id="sd-sp-sci-auth" name="scientific_name_authority" type="text" value="' + esc(initial.scientific_name_authority || "") + '" placeholder="e.g. (Linnaeus, 1758)">' +
            '</div>' +
            '<div class="sd-field">' +
              '<label for="sd-sp-subfamily">Subfamily *</label>' +
              '<input id="sd-sp-subfamily" name="subfamily" type="text" required value="' + esc(initial.subfamily || "") + '" placeholder="e.g. Scolytinae">' +
            '</div>' +
            '<div class="sd-field">' +
              '<label for="sd-sp-tribe">Tribe</label>' +
              '<input id="sd-sp-tribe" name="tribe" type="text" value="' + esc(initial.tribe || "") + '">' +
            '</div>' +
            '<div class="sd-field">' +
              '<label for="sd-sp-subtribe">Subtribe</label>' +
              '<input id="sd-sp-subtribe" name="subtribe" type="text" value="' + esc(initial.subtribe || "") + '">' +
            '</div>' +
            '<div class="sd-field">' +
              '<label for="sd-sp-genus">Genus *</label>' +
              '<input id="sd-sp-genus" name="genus" type="text" required value="' + esc(initial.genus || "") + '">' +
            '</div>' +
            '<div class="sd-field">' +
              '<label for="sd-sp-species">Species epithet</label>' +
              '<input id="sd-sp-species" name="species" type="text" value="' + esc(initial.species || "") + '">' +
            '</div>' +
            '<div class="sd-field">' +
              '<label for="sd-sp-subspecies">Subspecies</label>' +
              '<input id="sd-sp-subspecies" name="subspecies" type="text" value="' + esc(initial.subspecies || "") + '">' +
            '</div>' +
            '<div class="sd-field">' +
              '<label for="sd-sp-authority">Authority</label>' +
              '<input id="sd-sp-authority" name="authority" type="text" value="' + esc(initial.authority || "") + '">' +
            '</div>' +
            '<div class="sd-field">' +
              '<label for="sd-sp-year">Authority year</label>' +
              '<input id="sd-sp-year" name="authority_year" type="text" value="' + esc(initial.authority_year || "") + '">' +
            '</div>' +
            '<div class="sd-field sd-field--wide">' +
              '<label for="sd-sp-orig-genus">Original genus</label>' +
              '<input id="sd-sp-orig-genus" name="original_genus" type="text" value="' + esc(initial.original_genus || "") + '">' +
            '</div>' +
          '</div>' +
        '</div>' +
        '<div class="sd-dialog-foot">' +
          '<button type="button" class="btn-secondary sd-btn-sm" data-sd-close>Cancel</button>' +
          '<button type="submit" class="btn-primary sd-btn-sm" data-testid="sd-species-submit">Save to draft</button>' +
        '</div>' +
      '</form>';

    dlg.querySelectorAll("[data-sd-close]").forEach(function (btn) {
      btn.addEventListener("click", function () { dlg.close(); });
    });

    var form = dlg.querySelector("#sd-species-form");
    var errEl = dlg.querySelector("#sd-species-error");
    var submitBtn = dlg.querySelector('[data-testid="sd-species-submit"]');
    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      errEl.style.display = "none";
      var fd = new FormData(form);
      var fields = {};
      fd.forEach(function (v, k) { fields[k] = String(v || "").trim(); });
      var targetId = mode === "edit" ? speciesId : fields.valid_species_id;
      var payload = {
        kind: mode === "add" ? "add_species" : "edit_species",
        target_id: targetId,
        fields: fields
      };
      submitBtn.disabled = true;
      apiPost(STAGE_URL, payload).then(function (res) {
        submitBtn.disabled = false;
        if (!res.ok || !res.data || !res.data.ok) {
          errEl.textContent = (res.data && res.data.error) || "Could not stage species change.";
          errEl.style.display = "";
          return;
        }
        applyStatusUpdate(res.data.status, speciesId);
        dlg.close();
      }).catch(function () {
        submitBtn.disabled = false;
        errEl.textContent = "Network error while staging species change.";
        errEl.style.display = "";
      });
    });

    if (!dlg.open) dlg.showModal();
  }

  function openSynonymDialog(mode, speciesId, nameId) {
    var dlg = ensureDialog("sd-synonym-dialog", mode === "add" ? "Add synonym" : "Edit synonym");
    var initial = {};
    if (mode === "edit" && nameId) {
      var changes = getStagedChanges();
      var staged = null;
      for (var i = 0; i < changes.length; i++) {
        if ((changes[i].kind === "edit_synonym" || changes[i].kind === "add_synonym") && changes[i].target_id === nameId) {
          staged = changes[i];
          break;
        }
      }
      var liveList = (state.speciesCache[speciesId] && state.speciesCache[speciesId].synonyms) || [];
      var liveSyn = {};
      for (var j = 0; j < liveList.length; j++) {
        if (liveList[j].name_id === nameId) { liveSyn = liveList[j]; break; }
      }
      initial = staged ? Object.assign({}, liveSyn, staged.after || {}) : Object.assign({}, liveSyn);
      initial.name_id = nameId;
    }

    var title = mode === "add" ? "Add synonym to draft" : "Edit synonym in draft";
    dlg.innerHTML =
      '<div class="sd-dialog-head">' +
        '<h3>' + esc(title) + '</h3>' +
        '<button type="button" class="sd-dialog-close" data-sd-close aria-label="Close">&times;</button>' +
      '</div>' +
      '<form id="sd-synonym-form" novalidate>' +
        '<div class="sd-dialog-body">' +
          '<div class="sd-alert sd-alert--info">Target accepted species ID: <code>' + esc(speciesId) + '</code></div>' +
          '<div id="sd-synonym-error" class="sd-alert sd-alert--error" style="display:none;" role="alert"></div>' +
          '<div class="sd-form-grid">' +
            '<div class="sd-field">' +
              '<label for="sd-syn-id">Name ID</label>' +
              '<input id="sd-syn-id" name="name_id" type="text" value="' + esc(initial.name_id || "") + '"' +
                (mode === "edit" ? ' readonly' : ' placeholder="Leave blank to auto-generate"') + '>' +
            '</div>' +
            '<div class="sd-field">' +
              '<label for="sd-syn-name">Described scientific name *</label>' +
              '<input id="sd-syn-name" name="described_scientific_name" type="text" required value="' + esc(initial.described_scientific_name || "") + '" placeholder="e.g. Bostrichus typographus">' +
            '</div>' +
            '<div class="sd-field sd-field--wide">' +
              '<label for="sd-syn-auth-full">Described name authority</label>' +
              '<input id="sd-syn-auth-full" name="described_scientific_name_authority" type="text" value="' + esc(initial.described_scientific_name_authority || "") + '" placeholder="e.g. Linnaeus, 1758">' +
            '</div>' +
            '<div class="sd-field">' +
              '<label for="sd-syn-genus">Genus</label>' +
              '<input id="sd-syn-genus" name="genus" type="text" value="' + esc(initial.genus || "") + '">' +
            '</div>' +
            '<div class="sd-field">' +
              '<label for="sd-syn-species">Species epithet</label>' +
              '<input id="sd-syn-species" name="species" type="text" value="' + esc(initial.species || "") + '">' +
            '</div>' +
            '<div class="sd-field">' +
              '<label for="sd-syn-subspecies">Subspecies</label>' +
              '<input id="sd-syn-subspecies" name="subspecies" type="text" value="' + esc(initial.subspecies || "") + '">' +
            '</div>' +
            '<div class="sd-field">' +
              '<label for="sd-syn-authority">Authority</label>' +
              '<input id="sd-syn-authority" name="authority" type="text" value="' + esc(initial.authority || "") + '">' +
            '</div>' +
            '<div class="sd-field">' +
              '<label for="sd-syn-year">Year</label>' +
              '<input id="sd-syn-year" name="year" type="text" value="' + esc(initial.year || "") + '">' +
            '</div>' +
          '</div>' +
        '</div>' +
        '<div class="sd-dialog-foot">' +
          '<button type="button" class="btn-secondary sd-btn-sm" data-sd-close>Cancel</button>' +
          '<button type="submit" class="btn-primary sd-btn-sm" data-testid="sd-synonym-submit">Save to draft</button>' +
        '</div>' +
      '</form>';

    dlg.querySelectorAll("[data-sd-close]").forEach(function (btn) {
      btn.addEventListener("click", function () { dlg.close(); });
    });

    var form = dlg.querySelector("#sd-synonym-form");
    var errEl = dlg.querySelector("#sd-synonym-error");
    var submitBtn = dlg.querySelector('[data-testid="sd-synonym-submit"]');
    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      errEl.style.display = "none";
      var fd = new FormData(form);
      var fields = {};
      fd.forEach(function (v, k) { fields[k] = String(v || "").trim(); });
      var payload = {
        kind: mode === "add" ? "add_synonym" : "edit_synonym",
        target_id: mode === "edit" ? nameId : fields.name_id,
        valid_species_id: speciesId,
        fields: fields
      };
      submitBtn.disabled = true;
      apiPost(STAGE_URL, payload).then(function (res) {
        submitBtn.disabled = false;
        if (!res.ok || !res.data || !res.data.ok) {
          errEl.textContent = (res.data && res.data.error) || "Could not stage synonym change.";
          errEl.style.display = "";
          return;
        }
        applyStatusUpdate(res.data.status, speciesId);
        dlg.close();
      }).catch(function () {
        submitBtn.disabled = false;
        errEl.textContent = "Network error while staging synonym change.";
        errEl.style.display = "";
      });
    });

    if (!dlg.open) dlg.showModal();
  }

  function renderReviewDialogContent(dlg) {
    var review = (state.status && state.status.review) || { items: [], changes_count: 0 };
    var items = review.items || [];
    var csvList = [];
    if (review.will_export_valid_species) csvList.push("valid_species.csv");
    if (review.will_export_described_names) csvList.push("described_names.csv");

    var itemsHtml = items.length === 0
      ? '<p style="font-size:0.875rem;color:#6b7280;font-style:italic;">No staged changes remaining.</p>'
      : items.map(function (item) {
          var pillClass = item.kind === "add_species" || item.kind === "add_synonym"
            ? "sd-pill sd-pill--new"
            : (item.kind === "delete_synonym" ? "sd-pill sd-pill--remove" : "sd-pill sd-pill--draft");
          var blast = item.blast_radius || { specimen_rois: 0, knowledge_facts: 0 };
          var diffsHtml = (item.diffs || []).map(function (d) {
            return '<li><strong>' + esc(d.label) + ':</strong> ' +
              (d.before ? '<del class="sd-diff-del">' + esc(d.before) + '</del> ' : '') +
              (d.before && d.after ? '&rarr; ' : '') +
              (d.after ? '<ins class="sd-diff-ins">' + esc(d.after) + '</ins>' : '') +
            '</li>';
          }).join("");

          return '<div class="sd-review-item" data-testid="sd-review-item">' +
            '<div class="sd-review-item-head">' +
              '<div><span class="' + pillClass + '">' + esc(item.kind_label) + '</span> <strong>' + esc(item.label) + '</strong></div>' +
              '<button type="button" class="sd-btn-xs sd-btn-xs--danger" data-sd-review-unstage="' + esc(item.id) + '">Unstage</button>' +
            '</div>' +
            '<div class="sd-review-blast">Blast radius: <strong>' + esc(blast.specimen_rois) + '</strong> active specimen ROI' + (blast.specimen_rois === 1 ? '' : 's') +
              ' &middot; <strong>' + esc(blast.knowledge_facts) + '</strong> knowledge-graph fact' + (blast.knowledge_facts === 1 ? '' : 's') + '</div>' +
            (diffsHtml ? '<ul class="sd-diff-list">' + diffsHtml + '</ul>' : '') +
          '</div>';
        }).join("");

    dlg.innerHTML =
      '<div class="sd-dialog-head">' +
        '<h3>Review &amp; publish species version</h3>' +
        '<button type="button" class="sd-dialog-close" data-sd-close aria-label="Close">&times;</button>' +
      '</div>' +
      '<form id="sd-publish-form" novalidate>' +
        '<div class="sd-dialog-body">' +
          '<div id="sd-publish-error" class="sd-alert sd-alert--error" style="display:none;" role="alert"></div>' +
          '<div id="sd-publish-ok" class="sd-alert sd-alert--ok" style="display:none;" role="status"></div>' +
          '<div class="sd-alert sd-alert--warn" data-testid="sd-blast-summary">' +
            '<strong>' + esc(review.changes_count) + ' staged change' + (review.changes_count === 1 ? '' : 's') + '</strong> ' +
            '(' + esc(review.species_changes_count || 0) + ' species, ' + esc(review.synonym_changes_count || 0) + ' synonyms). ' +
            'Live impact: <strong>' + esc(review.total_rois_affected || 0) + '</strong> active specimen ROIs &middot; ' +
            '<strong>' + esc(review.total_facts_affected || 0) + '</strong> KG facts.' +
            (csvList.length ? ' Publishing will archive the previous version and export fresh <code>' + esc(csvList.join(" & ")) + '</code>.' : '') +
          '</div>' +
          itemsHtml +
          (items.length > 0
            ? '<div class="sd-field" style="margin-top:0.85rem;">' +
                '<label for="sd-version-note">Version note *</label>' +
                '<textarea id="sd-version-note" name="note" rows="3" required data-testid="sd-version-note" placeholder="Describe what changed in this species taxonomy version (required for audit history)..."></textarea>' +
              '</div>'
            : '') +
        '</div>' +
        '<div class="sd-dialog-foot">' +
          '<button type="button" class="btn-secondary sd-btn-sm" data-sd-close>Cancel</button>' +
          (items.length > 0
            ? '<button type="submit" class="btn-primary sd-btn-sm" data-testid="sd-publish-confirm-btn">Publish new version</button>'
            : '') +
        '</div>' +
      '</form>';

    dlg.querySelectorAll("[data-sd-close]").forEach(function (btn) {
      btn.addEventListener("click", function () { dlg.close(); });
    });

    dlg.querySelectorAll("[data-sd-review-unstage]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var cid = btn.getAttribute("data-sd-review-unstage");
        btn.disabled = true;
        apiPost(UNSTAGE_URL + encodeURIComponent(cid) + "/", {}).then(function (res) {
          if (res.ok && res.data && res.data.ok) {
            applyStatusUpdate(res.data.status, currentOpenSpeciesId());
            renderReviewDialogContent(dlg);
          } else {
            btn.disabled = false;
          }
        }).catch(function () { btn.disabled = false; });
      });
    });

    var form = dlg.querySelector("#sd-publish-form");
    var errEl = dlg.querySelector("#sd-publish-error");
    var okEl = dlg.querySelector("#sd-publish-ok");
    var pubBtn = dlg.querySelector('[data-testid="sd-publish-confirm-btn"]');
    if (form && pubBtn) {
      form.addEventListener("submit", function (ev) {
        ev.preventDefault();
        errEl.style.display = "none";
        var noteEl = dlg.querySelector("#sd-version-note");
        var note = noteEl ? noteEl.value.trim() : "";
        if (!note) {
          errEl.textContent = "Please enter a version note before publishing.";
          errEl.style.display = "";
          if (noteEl) noteEl.focus();
          return;
        }
        pubBtn.disabled = true;
        pubBtn.textContent = "Publishing...";
        apiPost(PUBLISH_URL, { note: note }).then(function (res) {
          if (!res.ok || !res.data || !res.data.ok) {
            pubBtn.disabled = false;
            pubBtn.textContent = "Publish new version";
            errEl.textContent = (res.data && res.data.error) || "Could not publish species version.";
            errEl.style.display = "";
            return;
          }
          okEl.textContent = "Published version #" + res.data.version_id + " (" + res.data.changes_count + " changes). Reloading taxonomy...";
          okEl.style.display = "";
          setTimeout(function () { window.location.reload(); }, 600);
        }).catch(function () {
          pubBtn.disabled = false;
          pubBtn.textContent = "Publish new version";
          errEl.textContent = "Network error while publishing species version.";
          errEl.style.display = "";
        });
      });
    }
  }

  function openReviewDialog() {
    var dlg = ensureDialog("sd-review-dialog", "Review and publish species draft");
    dlg.innerHTML = '<div class="sd-dialog-head"><h3>Review &amp; publish species version</h3></div>' +
      '<div class="sd-dialog-body"><p style="font-size:0.875rem;color:#6b7280;">Loading live impact preview...</p></div>';
    if (!dlg.open) dlg.showModal();

    apiGet(STATUS_URL).then(function (res) {
      if (res.ok && res.data && res.data.can_edit_species) {
        state.status = res.data;
        renderBar();
        renderReviewDialogContent(dlg);
      } else {
        dlg.close();
      }
    }).catch(function () { dlg.close(); });
  }

  function openVersionsDialog() {
    var dlg = ensureDialog("sd-versions-dialog", "Published species version history");
    var versions = (state.status && state.status.recent_versions) || [];
    var rows = versions.length === 0
      ? '<p style="font-size:0.875rem;color:#6b7280;font-style:italic;">No inline versions published yet.</p>'
      : versions.map(function (v) {
          var when = v.published_at ? new Date(v.published_at).toLocaleString() : "";
          var links = [];
          if (v.valid_species_archive) {
            var vsFile = v.valid_species_archive.split("/").pop();
            links.push('<a href="/reference/archive/valid_species/' + encodeURIComponent(vsFile) + '/" style="text-decoration:underline;">Previous valid_species.csv</a>');
          }
          if (v.described_names_archive) {
            var dnFile = v.described_names_archive.split("/").pop();
            links.push('<a href="/reference/archive/described_names/' + encodeURIComponent(dnFile) + '/" style="text-decoration:underline;">Previous described_names.csv</a>');
          }
          return '<div class="sd-version-item">' +
            '<div><strong>Version #' + esc(v.id) + '</strong> &middot; ' + esc(v.changes_count) + ' change' + (v.changes_count === 1 ? '' : 's') +
              ' &middot; <span style="color:#6b7280;">' + esc(v.published_by) + (when ? ' &middot; ' + esc(when) : '') + '</span></div>' +
            '<div style="margin-top:0.25rem;color:#1f2937;">' + esc(v.note) + '</div>' +
            (links.length ? '<div style="margin-top:0.25rem;font-size:0.78rem;color:#4b5563;">Archives: ' + links.join(" &middot; ") + '</div>' : '') +
          '</div>';
        }).join("");

    dlg.innerHTML =
      '<div class="sd-dialog-head">' +
        '<h3>Recent species versions</h3>' +
        '<button type="button" class="sd-dialog-close" data-sd-close aria-label="Close">&times;</button>' +
      '</div>' +
      '<div class="sd-dialog-body">' + rows + '</div>' +
      '<div class="sd-dialog-foot"><button type="button" class="btn-secondary sd-btn-sm" data-sd-close>Close</button></div>';

    dlg.querySelectorAll("[data-sd-close]").forEach(function (btn) {
      btn.addEventListener("click", function () { dlg.close(); });
    });
    if (!dlg.open) dlg.showModal();
  }

  function applyStatusUpdate(newStatus, speciesId) {
    if (!newStatus || !newStatus.can_edit_species) return;
    state.status = newStatus;
    if (speciesId && (newStatus.species !== undefined || newStatus.synonyms !== undefined)) {
      state.speciesCache[speciesId] = {
        species: newStatus.species || null,
        synonyms: newStatus.synonyms || []
      };
    }
    renderBar();
    decorateDetailPanel();
  }

  // ---------- Delegated click handler ----------
  document.addEventListener("click", function (ev) {
    if (!state.active || !state.canEdit) return;
    var btn = ev.target.closest("[data-sd-action]");
    if (!btn || btn.disabled) return;
    var action = btn.getAttribute("data-sd-action");

    if (action === "add-species") {
      openSpeciesDialog("add", "");
    } else if (action === "edit-species" || action === "edit-staged-species") {
      openSpeciesDialog("edit", btn.getAttribute("data-species-id") || "");
    } else if (action === "add-synonym") {
      openSynonymDialog("add", btn.getAttribute("data-species-id") || "", "");
    } else if (action === "edit-synonym") {
      openSynonymDialog("edit", btn.getAttribute("data-species-id") || "", btn.getAttribute("data-name-id") || "");
    } else if (action === "delete-synonym") {
      var sid = btn.getAttribute("data-species-id") || "";
      var nid = btn.getAttribute("data-name-id") || "";
      btn.disabled = true;
      apiPost(STAGE_URL, { kind: "delete_synonym", target_id: nid }).then(function (res) {
        if (res.ok && res.data && res.data.ok) {
          applyStatusUpdate(res.data.status, sid);
        } else {
          btn.disabled = false;
        }
      }).catch(function () { btn.disabled = false; });
    } else if (action === "unstage") {
      var cid = btn.getAttribute("data-change-id");
      if (!cid) return;
      btn.disabled = true;
      apiPost(UNSTAGE_URL + encodeURIComponent(cid) + "/", {}).then(function (res) {
        if (res.ok && res.data && res.data.ok) {
          applyStatusUpdate(res.data.status, currentOpenSpeciesId());
        } else {
          btn.disabled = false;
        }
      }).catch(function () { btn.disabled = false; });
    } else if (action === "open-review") {
      openReviewDialog();
    } else if (action === "open-versions") {
      openVersionsDialog();
    } else if (action === "discard" || action === "force-discard") {
      var msg = action === "force-discard"
        ? "Force-discard the active species draft held by " + ((state.status && state.status.locked_by) || "another admin") + "?"
        : "Discard all staged species and synonym changes in your current draft?";
      if (!window.confirm(msg)) return;
      btn.disabled = true;
      apiPost(DISCARD_URL, { force: action === "force-discard" }).then(function (res) {
        if (res.ok && res.data && res.data.ok) {
          applyStatusUpdate(res.data.status, currentOpenSpeciesId());
        } else {
          btn.disabled = false;
        }
      }).catch(function () { btn.disabled = false; });
    }
  });

  // ---------- Activation & DOM observation ----------
  function startPanelObserver() {
    var panel = document.getElementById("species-detail-panel");
    if (!panel || state.panelObserver) return;
    state.panelObserver = new MutationObserver(function () {
      if (state.active && !state.applyingDom) {
        scheduleDecorateDetailPanel();
      }
    });
    observePanel();
  }

  function stopPanelObserver() {
    cancelScheduledDecorate();
    if (state.panelObserver) {
      state.panelObserver.disconnect();
      state.panelObserver.takeRecords();
      state.panelObserver = null;
    }
  }

  function deactivate() {
    state.active = false;
    stopPanelObserver();
    state.applyingDom = true;
    try {
      var bar = document.getElementById("species-draft-bar");
      if (bar) bar.style.display = "none";
      document.querySelectorAll("[data-sd-species-toolbar],[data-sd-species-preview],[data-sd-syn-toolbar]").forEach(function (el) {
        el.remove();
      });
      document.querySelectorAll("[data-sd-render-key]").forEach(function (el) {
        el.removeAttribute("data-sd-render-key");
      });
    } finally {
      state.applyingDom = false;
    }
  }

  function activate() {
    if (state.active || state.canEdit === false || state.checking) return;
    state.checking = true;
    var openId = currentOpenSpeciesId();
    var url = openId ? (STATUS_URL + "?species_id=" + encodeURIComponent(openId)) : STATUS_URL;
    apiGet(url).then(function (res) {
      state.checking = false;
      if (!res.ok || !res.data || !res.data.can_edit_species) {
        state.canEdit = false;
        return;
      }
      state.canEdit = true;
      state.status = res.data;
      if (openId) {
        state.speciesCache[openId] = {
          species: res.data.species || null,
          synonyms: res.data.synonyms || []
        };
      }
      if (!isEditMode()) return;
      state.active = true;
      injectStyles();
      renderBar();
      startPanelObserver();
      decorateDetailPanel();
    }).catch(function () {
      state.checking = false;
    });
  }

  function syncMode() {
    if (isEditMode()) {
      activate();
    } else if (state.active) {
      deactivate();
    }
  }

  var rootObserver = new MutationObserver(function () { syncMode(); });
  rootObserver.observe(browserRoot, { attributes: true, attributeFilter: ["data-kg-edit"] });

  syncMode();
})();
