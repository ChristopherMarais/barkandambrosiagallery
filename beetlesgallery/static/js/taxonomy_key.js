(function () {
  "use strict";

  var rootEl = document.getElementById("taxonomy-key-page");
  if (!rootEl) return;

  var STEP_URL = rootEl.getAttribute("data-step-url") || "";
  var GLOSSARY_URL = rootEl.getAttribute("data-glossary-url") || "";
  var RAW_CANDIDATES = (rootEl.getAttribute("data-initial-candidates") || "").trim();
  var INITIAL_CANDIDATES = RAW_CANDIDATES
    ? RAW_CANDIDATES.split(",").map(function (s) { return s.trim(); }).filter(Boolean)
    : null;

  var REGION_META = [
    { key: "all", label: "All" },
    { key: "size", label: "Size" },
    { key: "head", label: "Head" },
    { key: "antenna", label: "Antenna" },
    { key: "thorax", label: "Thorax" },
    { key: "elytra", label: "Elytra" },
    { key: "declivity", label: "Declivity" },
    { key: "other", label: "Other" },
  ];

  function getCsrfToken() {
    var meta = document.querySelector('meta[name="csrf-token"]');
    if (meta) {
      var metaVal = meta.getAttribute("content");
      if (metaVal && metaVal !== "NOTPROVIDED") return metaVal;
    }
    var input = document.querySelector('input[name="csrfmiddlewaretoken"]');
    if (input && input.value && input.value !== "NOTPROVIDED") return input.value;
    var staging = document.cookie.match(/(?:^|;\s*)staging_csrftoken=([^;]+)/);
    if (staging) return decodeURIComponent(staging[1]);
    var match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    return match ? decodeURIComponent(match[1]) : "";
  }

  var els = {
    scopeDropdown: document.getElementById("tk-scope-dropdown"),
    scopeLabel: document.getElementById("tk-scope-label"),
    scopeSearch: document.getElementById("tk-scope-search"),
    scopeList: document.getElementById("tk-scope-list"),
    scopeEmpty: document.getElementById("tk-scope-empty"),
    scopeInput: document.getElementById("tk-scope"),
    optionsDetails: document.getElementById("tk-options-details"),
    optionsSummary: document.getElementById("tk-options-summary"),
    sexSelect: document.getElementById("tk-sex"),
    loading: document.getElementById("tk-loading"),
    error: document.getElementById("tk-error"),
    stepView: document.getElementById("tk-step-view"),
    selectedBar: document.getElementById("tk-selected-bar"),
    noveltyAlert: document.getElementById("tk-novelty-alert"),
    resultCard: document.getElementById("tk-result-card"),
    coupletCard: document.getElementById("tk-couplet-card"),
    choicesPanel: document.getElementById("tk-choices-panel"),
    choicesCountPill: document.getElementById("tk-choices-count-pill"),
    choicesSummaryHint: document.getElementById("tk-choices-summary-hint"),
    choicesBody: document.getElementById("tk-choices-body"),
    matrixDetails: document.getElementById("tk-matrix-details"),
    matrixCount: document.getElementById("tk-matrix-count"),
    matrixSearch: document.getElementById("tk-matrix-search"),
    matrixRegions: document.getElementById("tk-matrix-regions"),
    matrixList: document.getElementById("tk-matrix-list"),
    emptyWrap: document.getElementById("tk-empty-wrap"),
    jumpCandidates: document.getElementById("tk-jump-candidates"),
    jumpCandidatesCount: document.getElementById("tk-jump-candidates-count"),
    candidatesCard: document.getElementById("tk-candidates-card"),
    candidatesCount: document.getElementById("tk-candidates-count"),
    candidateSearch: document.getElementById("tk-candidate-search"),
    candidateList: document.getElementById("tk-candidate-list"),
    runnerupsWrap: document.getElementById("tk-runnerups-wrap"),
    runnerupsList: document.getElementById("tk-runnerups-list"),
    candidateNote: document.getElementById("tk-candidate-note"),
    glossaryDialog: document.getElementById("tk-glossary-dialog"),
    glossaryHeading: document.getElementById("tk-glossary-couplet-heading"),
    glossaryMatched: document.getElementById("tk-glossary-matched"),
    glossaryNone: document.getElementById("tk-glossary-none"),
    glossaryAllWrap: document.getElementById("tk-glossary-all-wrap"),
    glossarySearch: document.getElementById("tk-glossary-search"),
    glossaryAllStatus: document.getElementById("tk-glossary-all-status"),
    glossaryAllList: document.getElementById("tk-glossary-all-list"),
  };

  var state = {
    scope: "",
    sex: "",
    candidateSubjects: INITIAL_CANDIDATES,
    observations: [],
    skipped: [],
    matrixCharacters: [],
    sizeMeasurements: [],
    derivedRatios: [],
    matrixCatalogSig: "",
    matrixRegion: "all",
    stepData: null,
    fullGlossaryTerms: null,
    requestSeq: 0,
    activeController: null,
    choicesSort: "order",
    choicesOrderKeys: null,
    choicesPanelUserToggled: false,
    choicesPanelOpen: false,
    choicesPanelExpectedOpen: false,
    confTimer: null,
    pendingFocusKey: "",
    draggingSlider: false,
    deferredChoicesData: null,
  };

  function fmtNum(n) {
    if (typeof window.digitGroupsText === "function") {
      return window.digitGroupsText(n);
    }
    return String(n);
  }

  function plural(n, singular, pluralWord) {
    return fmtNum(n) + " " + (n === 1 ? singular : pluralWord);
  }

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function icon(name, extraClass) {
    var i = document.createElement("i");
    i.className = "fi " + name + (extraClass ? " " + extraClass : "");
    i.setAttribute("aria-hidden", "true");
    return i;
  }

  function clearNode(node) {
    while (node && node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function safeHttpUrl(rawUrl) {
    if (typeof rawUrl !== "string") return "";
    var trimmed = rawUrl.trim();
    if (!trimmed) return "";
    try {
      var parsed = new URL(trimmed);
      if (parsed.protocol === "https:") {
        return "https://" + parsed.host + parsed.pathname + parsed.search + parsed.hash;
      }
      if (parsed.protocol === "http:") {
        return "http://" + parsed.host + parsed.pathname + parsed.search + parsed.hash;
      }
    } catch (_err) {
      return "";
    }
    return "";
  }

  function speciesBrowserHref(sp) {
    var spId = sp && sp.species_id ? String(sp.species_id) : "";
    return spId ? "/taxonomy/?species=" + encodeURIComponent(spId) : "/taxonomy/";
  }

  function setLoading(isLoading) {
    var active = Boolean(isLoading);
    if (els.loading) {
      els.loading.classList.toggle("hidden", !active);
      els.loading.hidden = !active;
    }
    if (typeof window.setTabLoading === "function") {
      window.setTabLoading(active);
    }
  }

  function showError(msg) {
    if (!els.error) return;
    if (!msg) {
      els.error.textContent = "";
      els.error.classList.add("hidden");
      return;
    }
    els.error.textContent = msg;
    els.error.classList.remove("hidden");
  }

  function syncUrl() {
    if (!window.history || typeof window.history.replaceState !== "function") return;
    var params = new URLSearchParams();
    if (state.scope) params.set("scope", state.scope);
    if (state.sex) params.set("sex", state.sex);
    if (state.candidateSubjects && state.candidateSubjects.length) {
      params.set("candidates", state.candidateSubjects.join(","));
    }
    var qs = params.toString();
    var nextUrl = window.location.pathname + (qs ? "?" + qs : "");
    window.history.replaceState(null, "", nextUrl);
  }

  function catalogSignature() {
    return state.scope + "|" + state.sex;
  }

  function updateOptionsSummary() {
    if (!els.optionsSummary) return;
    if (state.sex === "female") {
      els.optionsSummary.textContent = "Female";
    } else if (state.sex === "male") {
      els.optionsSummary.textContent = "Male";
    } else {
      els.optionsSummary.textContent = "";
    }
  }

  // --- Scope popover filtering ---
  function filterScopeList(query) {
    if (!els.scopeList) return;
    var q = (query || "").trim().toLowerCase();
    var opts = els.scopeList.querySelectorAll(".tk-scope-opt");
    var visibleCount = 0;
    Array.prototype.forEach.call(opts, function (btn) {
      var val = btn.getAttribute("data-scope-value") || "";
      var lbl = (btn.getAttribute("data-scope-label") || btn.textContent || "").toLowerCase();
      var match = !q || val === "" || lbl.indexOf(q) !== -1;
      btn.classList.toggle("hidden", !match);
      if (match && (val !== "" || !q)) {
        visibleCount += 1;
      }
    });
    var groups = els.scopeList.querySelectorAll(".tk-scope-group");
    Array.prototype.forEach.call(groups, function (grp) {
      var anyVisible = grp.querySelector(".tk-scope-opt:not(.hidden)") !== null;
      grp.classList.toggle("hidden", !anyVisible);
    });
    if (els.scopeEmpty) {
      els.scopeEmpty.classList.toggle("hidden", visibleCount > 0 || !q);
    }
  }

  function selectScope(val, label) {
    var nextVal = val || "";
    var nextLabel = label || "All taxa";
    if (els.scopeInput) els.scopeInput.value = nextVal;
    if (els.scopeLabel) els.scopeLabel.textContent = nextLabel;
    if (els.scopeList) {
      Array.prototype.forEach.call(els.scopeList.querySelectorAll(".tk-scope-opt"), function (btn) {
        btn.classList.toggle("is-selected", (btn.getAttribute("data-scope-value") || "") === nextVal);
      });
    }
    if (els.scopeDropdown) els.scopeDropdown.open = false;
    if (els.scopeSearch) {
      els.scopeSearch.value = "";
      filterScopeList("");
    }
    if (state.scope !== nextVal) {
      state.scope = nextVal;
      onScopeOrOptionChange();
    }
  }

  // --- Network helpers ---
  function postJson(url, body, signal) {
    var opts = {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-CSRFToken": getCsrfToken(),
        "X-Requested-With": "XMLHttpRequest",
      },
      credentials: "same-origin",
      body: JSON.stringify(body),
    };
    if (signal) {
      opts.signal = signal;
    }
    return fetch(url, opts).then(function (resp) {
      if (!resp.ok) {
        return resp
          .json()
          .catch(function () {
            return {};
          })
          .then(function (errData) {
            throw new Error((errData && errData.error) || "Request failed with status " + resp.status + ".");
          });
      }
      return resp.json();
    });
  }

  function serializeObservationsForRequest(obsList) {
    return (obsList || []).map(function (obs) {
      var out = {
        char_id: obs.char_id,
        char_label: obs.char_label,
        kind: obs.kind,
        label: obs.label,
        source: obs.source || "matrix",
        branch: obs.branch || "a",
        enabled: obs.enabled !== false,
        confidence: typeof obs.confidence === "number" && isFinite(obs.confidence) ? obs.confidence : 1.0,
      };
      if (obs.kind === "categorical") {
        out.states = Array.isArray(obs.states) ? obs.states : [];
        out.exclude_states = Array.isArray(obs.exclude_states) ? obs.exclude_states : [];
      } else {
        out.op = obs.op || "eq";
        if (obs.op === "range") {
          out.min_value = obs.min_value;
          out.max_value = obs.max_value;
        } else {
          out.value = obs.value;
          out.threshold = obs.threshold;
        }
      }
      return out;
    });
  }

  function fetchStep() {
    if (state.confTimer) {
      window.clearTimeout(state.confTimer);
      state.confTimer = null;
    }
    if (state.activeController) {
      try {
        state.activeController.abort();
      } catch (_err) {
        // Ignore abort errors from already-settled controllers.
      }
    }
    var controller = typeof AbortController === "function" ? new AbortController() : null;
    state.activeController = controller;
    var seq = ++state.requestSeq;
    setLoading(true);
    showError("");

    var needMatrix = state.matrixCatalogSig !== catalogSignature() || !state.matrixCharacters.length;
    var payload = {
      scope: state.scope,
      sex: state.sex,
      source_mode: "all",
      include_unrecorded: true,
      observations: serializeObservationsForRequest(state.observations),
      skipped: state.skipped,
      include_matrix: needMatrix,
    };
    if (state.candidateSubjects) {
      payload.candidate_subjects = state.candidateSubjects;
    }

    return postJson(STEP_URL, payload, controller ? controller.signal : null)
      .then(function (data) {
        if (seq !== state.requestSeq) return;
        applyStepPayload(data || {});
      })
      .catch(function (err) {
        if (seq !== state.requestSeq || (err && err.name === "AbortError")) return;
        showError((err && err.message) || "Could not load the identification key.");
      })
      .finally(function () {
        if (state.activeController === controller) {
          state.activeController = null;
        }
        if (seq === state.requestSeq) setLoading(false);
      });
  }

  function applyStepPayload(data) {
    state.stepData = data || {};
    state.scope = (data && data.scope) || "";
    if (Array.isArray(data.observations)) {
      state.observations = data.observations;
    }
    if (Array.isArray(data.matrix_characters)) {
      state.matrixCharacters = data.matrix_characters;
      state.matrixCatalogSig = catalogSignature();
    }
    if (Array.isArray(data.size_measurements)) {
      state.sizeMeasurements = data.size_measurements;
    }
    state.derivedRatios = Array.isArray(data.derived_ratios) ? data.derived_ratios : [];
    renderStepView();
  }

  // --- Shared UI builders ---
  function createGlossaryButton(charLabel, glossaryTerms) {
    var btn = el("button", "tk-glossary-btn hit-area");
    btn.type = "button";
    btn.title = "Morphology terms for " + charLabel;
    btn.setAttribute("aria-label", "Morphology terms for " + charLabel);
    btn.appendChild(icon("fi-rr-info"));
    btn.addEventListener("click", function () {
      openGlossaryModal(charLabel, glossaryTerms || []);
    });
    return btn;
  }

  function createSpeciesLink(sp, className) {
    var a = el("a", className || "tk-candidate-link");
    a.href = speciesBrowserHref(sp);
    var em = document.createElement("i");
    em.textContent = (sp && (sp.scientific_name || sp.species_id)) || "";
    a.appendChild(em);
    return a;
  }

  function resetObservations() {
    state.observations = [];
    state.skipped = [];
    state.choicesOrderKeys = null;
    state.choicesPanelUserToggled = false;
    state.choicesPanelOpen = false;
    state.pendingFocusKey = "";
    fetchStep();
  }

  function removeObservationAt(idx) {
    state.observations = state.observations.filter(function (_item, i) {
      return i !== idx;
    });
    state.skipped = [];
    state.pendingFocusKey = "";
    fetchStep();
  }

  function toggleObservationAt(idx, focusKey) {
    if (idx < 0 || idx >= state.observations.length) return;
    var obs = state.observations[idx];
    var confVal = typeof obs.confidence === "number" && isFinite(obs.confidence) ? obs.confidence : 1.0;
    var isActive = obs.enabled !== false && confVal > 0;
    var nextEnabled = !isActive;
    obs.enabled = nextEnabled;
    if (nextEnabled && confVal <= 0) {
      obs.confidence = 1.0;
    }
    state.pendingFocusKey = focusKey || "";
    fetchStep();
  }

  function updateObservationConfidence(idx, pctVal, immediate, focusKey) {
    if (idx < 0 || idx >= state.observations.length) return;
    var clampedPct = Math.max(0, Math.min(100, Math.round(Number(pctVal) || 0)));
    var confFrac = Math.round(clampedPct) / 100;
    var obs = state.observations[idx];
    obs.confidence = confFrac;
    if (clampedPct > 0 && obs.enabled === false) {
      obs.enabled = true;
    }
    state.pendingFocusKey = focusKey || "";
    if (state.confTimer) {
      window.clearTimeout(state.confTimer);
      state.confTimer = null;
    }
    if (state.draggingSlider && !immediate) {
      return;
    }
    if (immediate) {
      state.draggingSlider = false;
      state.deferredChoicesData = null;
      fetchStep();
    } else {
      state.confTimer = window.setTimeout(function () {
        state.confTimer = null;
        if (!state.draggingSlider) fetchStep();
      }, 160);
    }
  }

  function restoreAllObservations() {
    state.observations.forEach(function (obs) {
      obs.enabled = true;
      obs.confidence = 1.0;
    });
    state.pendingFocusKey = "";
    fetchStep();
  }

  // --- Identify workspace rendering ---
  function renderSelectedBar(data) {
    if (!els.selectedBar) return;
    clearNode(els.selectedBar);
    var obsList = Array.isArray(data.observations) ? data.observations : state.observations;
    if (!obsList || !obsList.length) {
      els.selectedBar.classList.add("hidden");
      return;
    }
    els.selectedBar.classList.remove("hidden");

    var suspectedSet = {};
    (data.suspected_conflicts || []).forEach(function (cid) {
      suspectedSet[cid] = true;
    });

    obsList.forEach(function (obs, idx) {
      var isEnabled = obs.enabled !== false;
      var confFrac = typeof obs.confidence === "number" && isFinite(obs.confidence) ? obs.confidence : 1.0;
      var confPct = Math.round(confFrac * 100);
      var isActive = isEnabled && confPct > 0;
      var isConflict = isActive && Boolean(obs.suspected_conflict || suspectedSet[obs.char_id]);
      var chipClass = "tk-obs-chip";
      if (!isActive) {
        chipClass += " tk-obs-chip--disabled";
      } else if (isConflict) {
        chipClass += " tk-obs-chip--conflict";
      }
      var chip = el("button", chipClass);
      chip.type = "button";
      chip.setAttribute("data-testid", "tk-obs-chip");
      if (!isActive) {
        chip.title = "Paused; click to remove " + (obs.char_label || "description");
      } else if (isConflict) {
        chip.setAttribute("data-conflict", "true");
        chip.title = "Conflicts with top candidates; click to clear";
      } else {
        chip.title = "Remove " + (obs.char_label || "description");
      }
      chip.appendChild(el("span", "tk-obs-chip-char", (obs.char_label || obs.char_id) + ":"));
      chip.appendChild(el("span", "tk-obs-chip-val", obs.label || ""));
      if (!isActive) {
        chip.appendChild(el("span", "tk-obs-chip-conf", "Off"));
      } else if (confPct < 100) {
        chip.appendChild(el("span", "tk-obs-chip-conf", String(confPct) + "%"));
      }
      chip.appendChild(icon("fi-rr-cross", "tk-obs-chip-x"));
      chip.addEventListener("click", function () {
        removeObservationAt(idx);
      });
      els.selectedBar.appendChild(chip);
    });

    var resetBtn = el("button", "tk-reset-link", "Reset");
    resetBtn.type = "button";
    resetBtn.setAttribute("data-testid", "tk-reset-btn");
    resetBtn.addEventListener("click", resetObservations);
    els.selectedBar.appendChild(resetBtn);
  }

  function obsOrderKey(obs) {
    return (obs.char_id || "") + "|" + (obs.kind || "") + "|" + (obs.label || "");
  }

  function sortChoiceEntries(indexed, sortKey) {
    var copyList = indexed.slice();
    if (sortKey === "impact") {
      copyList.sort(function (a, b) {
        var ra = a.obs.impact_rank !== null && a.obs.impact_rank !== undefined ? a.obs.impact_rank : 9999;
        var rb = b.obs.impact_rank !== null && b.obs.impact_rank !== undefined ? b.obs.impact_rank : 9999;
        if (ra !== rb) return ra - rb;
        return a.idx - b.idx;
      });
    } else if (sortKey === "confidence") {
      copyList.sort(function (a, b) {
        var wa = a.obs.enabled === false ? -1 : Number(a.obs.confidence !== undefined ? a.obs.confidence : 1.0);
        var wb = b.obs.enabled === false ? -1 : Number(b.obs.confidence !== undefined ? b.obs.confidence : 1.0);
        if (wa !== wb) return wa - wb;
        return a.idx - b.idx;
      });
    }
    return copyList;
  }

  function renderChoicesPanel(data) {
    if (!els.choicesPanel || !els.choicesBody) return;
    var obsList = Array.isArray(data.observations) ? data.observations : [];
    if (!obsList.length) {
      els.choicesPanel.classList.add("hidden");
      if (state.draggingSlider) {
      state.deferredChoicesData = data;
      return;
    }
    state.deferredChoicesData = null;

    clearNode(els.choicesBody);
      state.choicesOrderKeys = null;
      state.choicesPanelUserToggled = false;
      state.choicesPanelOpen = false;
      state.choicesPanelExpectedOpen = false;
      if (els.choicesPanel.open) {
        els.choicesPanel.open = false;
      }
      return;
    }
    els.choicesPanel.classList.remove("hidden");

    var summary = data.choices_summary || {};
    var totalPicked = Number(summary.total_picked || obsList.length);
    var activeCount = Number(summary.active_count !== undefined ? summary.active_count : totalPicked);
    var disabledCount = Number(summary.disabled_count || 0);
    var uncertainCount = Number(summary.uncertain_count || 0);

    if (els.choicesCountPill) {
      var countTxt = plural(totalPicked, "choice", "choices");
      if (disabledCount > 0) {
        countTxt += " · " + fmtNum(disabledCount) + " off";
      } else if (uncertainCount > 0) {
        countTxt += " · " + fmtNum(uncertainCount) + " adjusted";
      }
      els.choicesCountPill.textContent = countTxt;
    }
    if (els.choicesSummaryHint) {
      if (summary.highest_impact_label) {
        els.choicesSummaryHint.textContent = "Top driver: " + summary.highest_impact_label;
      } else if (activeCount === 0) {
        els.choicesSummaryHint.textContent = "All choices paused";
      } else {
        els.choicesSummaryHint.textContent = "";
      }
    }

    var shouldOpen = state.choicesPanelUserToggled
      ? state.choicesPanelOpen
      : Boolean(
          data.is_terminal ||
            data.top_match ||
            data.has_conflicts ||
            data.has_soft_weights ||
            disabledCount > 0
        );
    state.choicesPanelExpectedOpen = shouldOpen;
    if (els.choicesPanel.open !== shouldOpen) {
      els.choicesPanel.open = shouldOpen;
    }
    state.choicesPanelOpen = els.choicesPanel.open;

    if (state.draggingSlider) {
      state.deferredChoicesData = data;
      return;
    }
    state.deferredChoicesData = null;

    clearNode(els.choicesBody);

    var controls = el("div", "tk-choices-controls");
    var sortGroup = el("div", "tk-choices-sort");
    sortGroup.setAttribute("role", "group");
    sortGroup.setAttribute("aria-label", "Sort picked choices");
    [
      { key: "order", label: "Order asked" },
      { key: "impact", label: "Most impact" },
      { key: "confidence", label: "Lowest confidence" },
    ].forEach(function (opt) {
      var btn = el("button", "tk-sort-pill" + (state.choicesSort === opt.key ? " is-active" : ""), opt.label);
      btn.type = "button";
      btn.setAttribute("aria-pressed", String(state.choicesSort === opt.key));
      btn.setAttribute("data-testid", "tk-choices-sort-" + opt.key);
      btn.addEventListener("click", function () {
        state.choicesSort = opt.key;
        state.choicesOrderKeys = null;
        state.pendingFocusKey = "";
        renderChoicesPanel(state.stepData || data);
      });
      sortGroup.appendChild(btn);
    });
    controls.appendChild(sortGroup);

    var actionRight = el("div", "tk-action-group");
    if (disabledCount > 0 || uncertainCount > 0) {
      var restoreBtn = el("button", "tk-reset-link", "Restore all to 100%");
      restoreBtn.type = "button";
      restoreBtn.setAttribute("data-testid", "tk-restore-all-choices");
      restoreBtn.addEventListener("click", restoreAllObservations);
      actionRight.appendChild(restoreBtn);
    }
    controls.appendChild(actionRight);
    els.choicesBody.appendChild(controls);

    els.choicesBody.appendChild(
      el(
        "p",
        "tk-muted",
        "Toggle any choice off or slide its confidence down to deflate its influence on the predicted species."
      )
    );

    var indexed = obsList.map(function (obs, idx) {
      return { obs: obs, idx: idx, key: obsOrderKey(obs) };
    });
    if (state.choicesSort === "order") {
      state.choicesOrderKeys = null;
    } else {
      var canKeepFrozen =
        Array.isArray(state.choicesOrderKeys) &&
        state.choicesOrderKeys.length === indexed.length &&
        indexed.every(function (entry) {
          return state.choicesOrderKeys.indexOf(entry.key) !== -1;
        });
      if (canKeepFrozen) {
        var posByKey = {};
        state.choicesOrderKeys.forEach(function (k, pos) {
          posByKey[k] = pos;
        });
        indexed.sort(function (a, b) {
          return posByKey[a.key] - posByKey[b.key];
        });
      } else {
        indexed = sortChoiceEntries(indexed, state.choicesSort);
        state.choicesOrderKeys = indexed.map(function (entry) {
          return entry.key;
        });
      }
    }

    var list = el("ul", "tk-choices-list");
    list.setAttribute("data-testid", "tk-choices-list");

    indexed.forEach(function (entry) {
      var obs = entry.obs;
      var origIdx = entry.idx;
      var imp = obs.impact || {};
      var isEnabled = obs.enabled !== false;
      var confFrac = typeof obs.confidence === "number" && isFinite(obs.confidence) ? obs.confidence : 1.0;
      var confPct = Math.round(confFrac * 100);
      var isActive = isEnabled && confPct > 0;
      var isConflict = isActive && Boolean(obs.suspected_conflict);

      var rowClass = "tk-choice-row";
      if (!isActive) {
        rowClass += " tk-choice-row--disabled";
      } else if (isConflict) {
        rowClass += " tk-choice-row--conflict";
      }
      var row = el("li", rowClass);
      row.setAttribute("data-testid", "tk-choice-row");
      row.setAttribute("data-char-id", obs.char_id || "");

      var top = el("div", "tk-choice-top");
      var checkLabel = el("label", "tk-choice-check-label");

      var toggleKey = "toggle:" + String(origIdx);
      var checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.className = "tk-choice-toggle";
      checkbox.checked = isActive;
      checkbox.setAttribute("data-testid", "tk-choice-toggle");
      checkbox.setAttribute("data-focus-key", toggleKey);
      checkbox.setAttribute("aria-label", "Include " + (obs.char_label || "choice") + " in prediction");
      checkbox.addEventListener("change", function () {
        toggleObservationAt(origIdx, toggleKey);
      });
      checkLabel.appendChild(checkbox);

      var info = el("div", "tk-choice-info");
      var headline = el("div", "tk-choice-headline");
      var charSpan = el("span", "tk-choice-char", (obs.char_label || obs.char_id) + ":");
      if (obs.ratio_explanation) {
        charSpan.title = obs.ratio_explanation;
      }
      headline.appendChild(charSpan);
      headline.appendChild(el("span", "tk-choice-val", obs.label || ""));
      info.appendChild(headline);

      var badges = el("div", "tk-choice-badges");
      if (!isActive) {
        badges.appendChild(el("span", "tk-pill tk-pill-neutral", "Paused"));
      } else {
        if (isConflict) {
          badges.appendChild(el("span", "tk-pill tk-pill-amber", "Conflicts with top candidates"));
        }
        if (imp.changes_top_species) {
          badges.appendChild(el("span", "tk-pill tk-pill-neutral", "Switches top match"));
        }
        if (activeCount >= 2 && imp.impact_rank === 1 && Number(imp.posterior_shift_pct || 0) >= 15) {
          badges.appendChild(el("span", "tk-pill tk-pill-neutral", "Most impact"));
        } else if (
          activeCount >= 2 &&
          imp.impact_rank === activeCount &&
          Number(imp.posterior_shift_pct || 0) < 10 &&
          !imp.changes_top_species
        ) {
          badges.appendChild(el("span", "tk-pill tk-pill-neutral", "Least impact"));
        }
      }
      if (badges.childNodes.length) {
        info.appendChild(badges);
      }
      checkLabel.appendChild(info);
      top.appendChild(checkLabel);

      var removeBtn = el("button", "tk-choice-remove hit-area");
      removeBtn.type = "button";
      removeBtn.title = "Remove " + (obs.char_label || "choice");
      removeBtn.setAttribute("aria-label", "Remove " + (obs.char_label || "choice"));
      removeBtn.appendChild(icon("fi-rr-cross"));
      removeBtn.addEventListener("click", function () {
        removeObservationAt(origIdx);
      });
      top.appendChild(removeBtn);
      row.appendChild(top);

      var ctrls = el("div", "tk-choice-controls-row");

      // Left column: impact bar + narrowing breakdown
      var impactCol = el("div", "tk-choice-impact");
      var sharePct = Number(imp.impact_share_pct || 0);
      var shiftPct = Number(imp.posterior_shift_pct || 0);
      var barRow = el("div", "tk-impact-bar-row");
      var track = el("div", "tk-impact-bar-track");
      var fillClass = "tk-impact-bar-fill";
      if (isConflict) {
        fillClass += " tk-impact-bar-fill--conflict";
      } else if (imp.impact_level === "high") {
        fillClass += " tk-impact-bar-fill--high";
      }
      var fill = el("div", fillClass);
      var fillWidth = isActive ? Math.min(100, Math.max(sharePct, shiftPct > 0 ? 4 : 0)) : 0;
      fill.style.width = String(fillWidth) + "%";
      track.appendChild(fill);
      barRow.appendChild(track);
      barRow.appendChild(
        el(
          "span",
          "tk-impact-share",
          isActive ? String(Math.round(sharePct)) + "% of outcome" : "0% influence"
        )
      );
      impactCol.appendChild(barRow);

      var detailParts = [];
      var stElim = Number(imp.standalone_eliminated || 0);
      var stElimPct = Number(imp.standalone_eliminated_pct || 0);
      var narrowed = Number(imp.narrowed_species || 0);
      var resolves = Number(imp.resolves_conflict_matches || 0);
      var topDelta = Number(imp.top_prob_delta_pct || 0);

      if (!isActive) {
        if (stElim > 0) {
          detailParts.push("Eliminates " + String(Math.round(stElimPct)) + "% of scope when on");
        } else {
          detailParts.push("Excluded from ranking");
        }
      } else {
        if (resolves > 0) {
          detailParts.push("Turning off unlocks " + plural(resolves, "exact match", "exact matches"));
        } else if (narrowed > 0) {
          detailParts.push("Narrows out " + plural(narrowed, "species", "species"));
        }
        if (stElim > 0) {
          detailParts.push("Eliminates " + String(Math.round(stElimPct)) + "% of scope alone");
        }
        if (topDelta >= 2) {
          detailParts.push("Boosts top match +" + String(Math.round(topDelta)) + "%");
        } else if (topDelta <= -2) {
          detailParts.push("Lowers top match " + String(Math.round(topDelta)) + "%");
        }
        if (!detailParts.length) {
          detailParts.push("Minimal effect on current ranking");
        }
      }
      impactCol.appendChild(el("div", "tk-impact-detail", detailParts.join(" · ")));

      if (isActive && imp.changes_top_species && imp.alt_top_species) {
        var altWrap = el("div", "tk-impact-alt");
        altWrap.appendChild(document.createTextNode("Without this: "));
        var altEm = document.createElement("i");
        altEm.textContent = imp.alt_top_species.scientific_name || "";
        altWrap.appendChild(altEm);
        if (imp.alt_top_species.score_pct) {
          altWrap.appendChild(
            document.createTextNode(" (" + String(Math.round(imp.alt_top_species.score_pct)) + "%)")
          );
        }
        impactCol.appendChild(altWrap);
      }

      if (Array.isArray(imp.drives_labels) && imp.drives_labels.length) {
        impactCol.appendChild(
          el("div", "tk-impact-detail", "Auto-calculates: " + imp.drives_labels.join(", "))
        );
      }
      ctrls.appendChild(impactCol);

      // Right column: interactive probabilistic confidence bar
      var confCol = el("div", "tk-choice-conf");
      var sliderKey = "conf:" + String(origIdx);
      var sliderId = "tk-conf-slider-" + String(origIdx);
      var confLbl = el("label", "tk-conf-label", "Confidence");
      confLbl.setAttribute("for", sliderId);
      confCol.appendChild(confLbl);

      var slider = document.createElement("input");
      slider.id = sliderId;
      slider.type = "range";
      slider.min = "0";
      slider.max = "100";
      slider.step = "5";
      var shownPct = isEnabled ? confPct : 0;
      slider.value = String(shownPct);
      slider.className = "tk-conf-slider";
      slider.style.setProperty("--tk-conf-pct", String(shownPct) + "%");
      slider.setAttribute("data-testid", "tk-choice-confidence");
      slider.setAttribute("data-focus-key", sliderKey);
      slider.setAttribute("aria-label", "Confidence for " + (obs.char_label || "choice"));
      confCol.appendChild(slider);

      var confValEl = el("span", "tk-conf-val", isEnabled ? String(confPct) + "%" : "Off");
      confValEl.setAttribute("data-testid", "tk-choice-confidence-value");
      confCol.appendChild(confValEl);

      function beginSliderDrag() {
        state.draggingSlider = true;
      }
      slider.addEventListener("pointerdown", beginSliderDrag);
      slider.addEventListener("touchstart", beginSliderDrag, { passive: true });
      slider.addEventListener("input", function () {
        var nextPct = Number(slider.value || 0);
        slider.style.setProperty("--tk-conf-pct", String(nextPct) + "%");
        confValEl.textContent = nextPct > 0 ? String(nextPct) + "%" : "0%";
        if (origIdx >= 0 && origIdx < state.observations.length) {
          var clamped = Math.max(0, Math.min(100, Math.round(nextPct)));
          state.observations[origIdx].confidence = clamped / 100;
          if (clamped > 0 && state.observations[origIdx].enabled === false) {
            state.observations[origIdx].enabled = true;
          }
        }
      });
      slider.addEventListener("change", function () {
        var nextPct = Number(slider.value || 0);
        slider.style.setProperty("--tk-conf-pct", String(nextPct) + "%");
        confValEl.textContent = nextPct > 0 ? String(nextPct) + "%" : "0%";
        state.draggingSlider = false;
        updateObservationConfidence(origIdx, nextPct, true, sliderKey);
      });

      ctrls.appendChild(confCol);
      row.appendChild(ctrls);
      list.appendChild(row);
    });

    els.choicesBody.appendChild(list);

    if (state.pendingFocusKey) {
      var wantKey = state.pendingFocusKey;
      state.pendingFocusKey = "";
      var focusables = els.choicesBody.querySelectorAll("[data-focus-key]");
      for (var fi = 0; fi < focusables.length; fi += 1) {
        if (focusables[fi].getAttribute("data-focus-key") === wantKey) {
          focusables[fi].focus();
          break;
        }
      }
    }
  }

  function renderNoveltyAlert(data) {
    if (!els.noveltyAlert) return;
    clearNode(els.noveltyAlert);
    var msg = data && data.novelty_alert ? String(data.novelty_alert).trim() : "";
    if (!msg) {
      els.noveltyAlert.classList.add("hidden");
      return;
    }
    els.noveltyAlert.classList.remove("hidden");
    var row = el("div", "tk-notice-row");
    row.appendChild(icon("fi-rr-info"));
    row.appendChild(el("span", "", msg));
    els.noveltyAlert.appendChild(row);
  }

  function renderTopMatchCard(data) {
    if (!els.resultCard) return;
    clearNode(els.resultCard);

    var obsList = Array.isArray(data.observations) ? data.observations : [];
    var topMatch = data.top_match;
    var couplet = data.couplet;
    var remainingCount = Number(data.remaining_count || 0);
    var isEmptyPool = remainingCount === 0 && obsList.length === 0;

    if (isEmptyPool) {
      els.resultCard.classList.add("hidden");
      return;
    }

    if (topMatch) {
      els.resultCard.classList.remove("hidden");
      var header = el("div", "tk-result-header");
      var left = el("div", "");

      var statusOk = el("div", "tk-result-status tk-result-status--ok");
      statusOk.appendChild(icon("fi-rr-check-circle"));
      statusOk.appendChild(
        el("span", "", Number(topMatch.mismatch_count || 0) > 0 ? "Most likely match" : "Top match")
      );
      left.appendChild(statusOk);

      var nameWrap = el("h2", "tk-terminal-name");
      var em = document.createElement("i");
      em.textContent = topMatch.scientific_name || topMatch.species_id || "";
      nameWrap.appendChild(em);
      if (topMatch.authority) {
        nameWrap.appendChild(el("span", "tk-terminal-auth", topMatch.authority));
      }
      left.appendChild(nameWrap);

      var lineageParts = [topMatch.subfamily, topMatch.tribe, topMatch.genus].filter(Boolean);
      var metaLine = [];
      if (topMatch.evaluated_count > 0) {
        metaLine.push(fmtNum(topMatch.matched_count) + "/" + fmtNum(topMatch.evaluated_count) + " descriptions");
      }
      if (topMatch.score_pct >= 5) {
        metaLine.push(String(Math.round(topMatch.score_pct)) + "% match");
      }
      if (lineageParts.length) {
        metaLine.push(lineageParts.join(" · "));
      }
      if (metaLine.length) {
        left.appendChild(el("p", "tk-muted", metaLine.join(" · ")));
      }
      header.appendChild(left);

      var links = el("div", "tk-terminal-links");
      var browserLink = el("a", "btn-primary");
      browserLink.href = speciesBrowserHref(topMatch);
      browserLink.textContent = "Taxonomy browser";
      links.appendChild(browserLink);

      if (obsList.length > 0) {
        var resetBtn = el("button", "btn-secondary", "Reset");
        resetBtn.type = "button";
        resetBtn.addEventListener("click", resetObservations);
        links.appendChild(resetBtn);
      }
      header.appendChild(links);
      els.resultCard.appendChild(header);

      if (topMatch.matched_traits && topMatch.matched_traits.length) {
        var evList = el("ul", "tk-evidence-list");
        topMatch.matched_traits.forEach(function (mt) {
          if (mt.unrecorded) return;
          var li = el("li", "tk-evidence-item");
          li.appendChild(el("strong", "", mt.char_label + ": "));
          li.appendChild(document.createTextNode((mt.recorded_values || []).join(", ") || mt.chosen_label));
          (mt.sources || []).forEach(function (src) {
            var safeSrc = safeHttpUrl(src.url);
            if (!safeSrc) return;
            var a = el("a", "tk-source-link");
            a.href = safeSrc;
            a.target = "_blank";
            a.rel = "noopener noreferrer";
            a.title = src.label;
            a.appendChild(el("span", "", "Source"));
            a.appendChild(icon("fi-rr-arrow-up-right-from-square"));
            li.appendChild(a);
          });
          evList.appendChild(li);
        });
        if (evList.childNodes.length) {
          els.resultCard.appendChild(evList);
        }
      }
      if (topMatch.conflicts && topMatch.conflicts.length) {
        var softDiffs = topMatch.conflicts.map(function (cf) {
          var lbl = cf.char_label || cf.char_id || "";
          var pct = typeof cf.confidence === "number" ? " (" + String(Math.round(cf.confidence * 100)) + "% confidence)" : "";
          return lbl + pct;
        });
        els.resultCard.appendChild(
          el("p", "tk-muted", "Soft difference on: " + softDiffs.join(", "))
        );
      }
      return;
    }

    if (!couplet && obsList.length > 0) {
      els.resultCard.classList.remove("hidden");
      var noHead = el("div", "tk-result-header");
      var noLeft = el("div", "");
      var stWarn = el("div", "tk-result-status tk-result-status--warn");
      stWarn.appendChild(icon("fi-rr-info"));
      stWarn.appendChild(el("span", "", "No further guided split"));
      noLeft.appendChild(stWarn);
      var msg = remainingCount > 0
        ? "No remaining guided character separates these " + plural(remainingCount, "species", "species") + "."
        : "No recorded character remains to narrow further.";
      if (state.skipped.length) {
        msg += " Restore skipped questions to inspect additional descriptions.";
      }
      noLeft.appendChild(el("p", "tk-muted", msg));
      noHead.appendChild(noLeft);

      var ctrls = el("div", "tk-action-group");
      if (state.skipped.length) {
        var unskipBtn = el("button", "btn-secondary", "Restore skipped (" + fmtNum(state.skipped.length) + ")");
        unskipBtn.type = "button";
        unskipBtn.addEventListener("click", function () {
          state.skipped = [];
          fetchStep();
        });
        ctrls.appendChild(unskipBtn);
      }
      var startOverBtn = el("button", "btn-secondary", "Reset");
      startOverBtn.type = "button";
      startOverBtn.addEventListener("click", resetObservations);
      ctrls.appendChild(startOverBtn);
      noHead.appendChild(ctrls);
      els.resultCard.appendChild(noHead);
      return;
    }

    els.resultCard.classList.add("hidden");
  }

  function renderCoupletCard(data) {
    if (!els.coupletCard) return;
    clearNode(els.coupletCard);

    var couplet = data.couplet;
    var obsList = Array.isArray(data.observations) ? data.observations : [];
    var remainingCount = Number(data.remaining_count || 0);
    if (!couplet || !couplet.lead_a || !couplet.lead_b || (remainingCount === 0 && obsList.length === 0)) {
      els.coupletCard.classList.add("hidden");
      return;
    }
    els.coupletCard.classList.remove("hidden");

    var head = el("div", "tk-couplet-head");
    var left = el("div", "");
    var kickerText = data.has_conflicts
      ? "Confirming question"
      : data.top_match
        ? "Optional check"
        : "Next question";
    left.appendChild(el("div", "tk-couplet-kicker", kickerText));

    var titleRow = el("div", "tk-couplet-title-row");
    titleRow.appendChild(el("h2", "tk-couplet-title", couplet.char_label));
    titleRow.appendChild(createGlossaryButton(couplet.char_label, couplet.glossary));
    left.appendChild(titleRow);
    if (couplet.ratio_explanation) {
      left.appendChild(el("p", "tk-couplet-subtitle", couplet.ratio_explanation));
    }
    head.appendChild(left);

    if (!couplet.is_visible) {
      var badges = el("div", "tk-badges");
      badges.appendChild(el("span", "tk-pill tk-pill-amber", "Internal anatomy"));
      head.appendChild(badges);
    }
    els.coupletCard.appendChild(head);

    var leadsGrid = el("div", "tk-leads-grid");
    [
      { branch: "a", tag: "Lead A", lead: couplet.lead_a },
      { branch: "b", tag: "Lead B", lead: couplet.lead_b },
    ].forEach(function (item) {
      var btn = el("button", "tk-lead-card");
      btn.type = "button";
      btn.setAttribute("data-testid", "tk-lead-" + item.branch);

      var lh = el("div", "tk-lead-head");
      lh.appendChild(el("span", "tk-lead-tag", item.tag));
      lh.appendChild(el("span", "tk-lead-count", plural(Number(item.lead.count || 0), "species", "species")));
      btn.appendChild(lh);

      btn.appendChild(el("div", "tk-lead-label", item.lead.label || ""));

      btn.addEventListener("click", function () {
        var nextObs =
          item.lead.kind === "numeric"
            ? {
                char_id: couplet.char_id,
                char_label: couplet.char_label,
                kind: "numeric",
                op: item.lead.op,
                value: item.lead.threshold,
                threshold: item.lead.threshold,
                label: item.lead.label,
                source: "guided",
                branch: item.branch,
              }
            : {
                char_id: couplet.char_id,
                char_label: couplet.char_label,
                kind: "categorical",
                states: item.lead.states || [],
                exclude_states: item.lead.exclude_states || [],
                label: item.lead.label,
                source: "guided",
                branch: item.branch,
              };
        state.observations = state.observations.concat([nextObs]);
        state.skipped = [];
        fetchStep();
      });
      leadsGrid.appendChild(btn);
    });
    els.coupletCard.appendChild(leadsGrid);

    var actions = el("div", "tk-couplet-actions");
    var leftBtns = el("div", "tk-action-group");

    var backBtn = el("button", "btn-secondary");
    backBtn.type = "button";
    backBtn.disabled = obsList.length === 0;
    backBtn.setAttribute("data-testid", "tk-prev-btn");
    backBtn.appendChild(icon("fi-rr-angle-left"));
    backBtn.appendChild(el("span", "", "Back"));
    backBtn.addEventListener("click", function () {
      if (!state.observations.length) return;
      state.observations = state.observations.slice(0, -1);
      state.skipped = [];
      fetchStep();
    });
    leftBtns.appendChild(backBtn);

    var skipBtn = el("button", "btn-secondary");
    skipBtn.type = "button";
    skipBtn.setAttribute("data-testid", "tk-skip-btn");
    skipBtn.appendChild(el("span", "", "Skip"));
    skipBtn.appendChild(icon("fi-rr-angle-right"));
    skipBtn.addEventListener("click", function () {
      if (state.skipped.indexOf(couplet.char_id) === -1) {
        state.skipped = state.skipped.concat([couplet.char_id]);
      }
      fetchStep();
    });
    leftBtns.appendChild(skipBtn);

    actions.appendChild(leftBtns);

    if (state.skipped.length > 0) {
      var restoreBtn = el("button", "tk-reset-link", "Restore skipped (" + fmtNum(state.skipped.length) + ")");
      restoreBtn.type = "button";
      restoreBtn.addEventListener("click", function () {
        state.skipped = [];
        fetchStep();
      });
      actions.appendChild(restoreBtn);
    }

    els.coupletCard.appendChild(actions);
  }

  // --- Matrix Filter rendering ---
  function isMatrixStateSelected(charId, stateValue, isNegated) {
    return state.observations.some(function (obs) {
      if (obs.enabled === false) return false;
      if (typeof obs.confidence === "number" && obs.confidence <= 0) return false;
      if (obs.char_id !== charId || obs.kind !== "categorical") return false;
      if (isNegated) {
        return Array.isArray(obs.exclude_states) && obs.exclude_states.length === 1 && obs.exclude_states[0] === stateValue;
      }
      return Array.isArray(obs.states) && obs.states.length === 1 && obs.states[0] === stateValue && (!obs.exclude_states || !obs.exclude_states.length);
    });
  }

  function toggleMatrixCategoricalState(charItem, stateItem) {
    var charId = charItem.char_id;
    var val = stateItem.value;
    var isNeg = Boolean(stateItem.negated);
    var existingIdx = -1;
    for (var i = 0; i < state.observations.length; i += 1) {
      var obs = state.observations[i];
      if (obs.char_id !== charId || obs.kind !== "categorical") continue;
      if (isNeg) {
        if (Array.isArray(obs.exclude_states) && obs.exclude_states.length === 1 && obs.exclude_states[0] === val) {
          existingIdx = i;
          break;
        }
      } else if (Array.isArray(obs.states) && obs.states.length === 1 && obs.states[0] === val && (!obs.exclude_states || !obs.exclude_states.length)) {
        existingIdx = i;
        break;
      }
    }

    if (existingIdx !== -1) {
      var existingObs = state.observations[existingIdx];
      if (existingObs.enabled === false || (typeof existingObs.confidence === "number" && existingObs.confidence <= 0)) {
        existingObs.enabled = true;
        if (typeof existingObs.confidence === "number" && existingObs.confidence <= 0) {
          existingObs.confidence = 1.0;
        }
        fetchStep();
        return;
      }
      removeObservationAt(existingIdx);
      return;
    }

    // Replace any earlier single-state matrix pick on the same character for crisp toggling
    var nextObsList = state.observations.filter(function (obs) {
      return !(obs.char_id === charId && obs.source === "matrix");
    });
    nextObsList.push({
      char_id: charId,
      char_label: charItem.label,
      kind: "categorical",
      states: isNeg ? [] : [val],
      exclude_states: isNeg ? [val] : [],
      label: stateItem.label,
      source: "matrix",
    });
    state.observations = nextObsList;
    state.skipped = [];
    fetchStep();
  }

  function applyMatrixNumericValue(charItem, rawStr) {
    var num = parseFloat(String(rawStr || "").replace(",", "."));
    if (!isFinite(num) || num < 0) return;
    var unitSuffix = charItem.unit && charItem.unit !== "%" ? " " + charItem.unit : (charItem.unit || "");
    var nextObsList = state.observations.filter(function (obs) {
      return !(obs.char_id === charItem.char_id && obs.kind === "numeric" && obs.op === "eq");
    });
    nextObsList.push({
      char_id: charItem.char_id,
      char_label: charItem.label,
      kind: "numeric",
      op: "eq",
      value: num,
      threshold: num,
      label: String(num) + unitSuffix,
      source: "matrix",
    });
    state.observations = nextObsList;
    state.skipped = [];
    fetchStep();
  }

  function fmtRatio(val) {
    if (!isFinite(val)) return "";
    var rounded = Math.round(val * 100) / 100;
    return String(rounded);
  }

  function computeLiveDerivedPreview(inputMap, relevantDerives) {
    var vals = {};
    Object.keys(inputMap).forEach(function (cid) {
      var raw = String(inputMap[cid].value || "").replace(",", ".").trim();
      if (!raw) return;
      var num = parseFloat(raw);
      if (isFinite(num) && num > 0) {
        vals[cid] = num;
      }
    });

    var parts = [];
    var hasDerive = function (targetId) {
      return !relevantDerives || Boolean(relevantDerives[targetId]);
    };

    if (vals["size:body length"] && vals["size:body width"] && hasDerive("val:body|ratio")) {
      parts.push("Body length / width ratio " + fmtRatio(vals["size:body length"] / vals["size:body width"]));
    }
    if (vals["val:pronotum|length"] && vals["val:pronotum|width"]) {
      if (hasDerive("val:pronotum|ratio")) {
        parts.push("Pronotum length / width ratio " + fmtRatio(vals["val:pronotum|length"] / vals["val:pronotum|width"]));
      } else if (hasDerive("cmp:pronotum length|pronotum width")) {
        var pl = vals["val:pronotum|length"];
        var pw = vals["val:pronotum|width"];
        var pOp = Math.abs(pl - pw) / Math.max(pl, pw) <= 0.03 ? "=" : (pl < pw ? "<" : ">");
        parts.push("Pronotum length " + pOp + " width");
      }
    }
    if (vals["val:elytra|length"] && vals["val:elytra|width"]) {
      if (hasDerive("val:elytra|ratio")) {
        parts.push("Elytra length / width ratio " + fmtRatio(vals["val:elytra|length"] / vals["val:elytra|width"]));
      } else if (hasDerive("cmp:elytra length|elytra width")) {
        var elen = vals["val:elytra|length"];
        var ewid = vals["val:elytra|width"];
        var eOp = Math.abs(elen - ewid) / Math.max(elen, ewid) <= 0.03 ? "=" : (elen < ewid ? "<" : ">");
        parts.push("Elytra length " + eOp + " width");
      }
    }
    if (vals["val:elytral declivity|length"] && vals["val:elytra|length"] && hasDerive("val:elytral declivity|ratio")) {
      parts.push("Elytral declivity / elytra length ratio " + fmtRatio(vals["val:elytral declivity|length"] / vals["val:elytra|length"]));
    }
    if (vals["val:elytra|length"] && vals["val:pronotum|length"] && hasDerive("cmp:elytra length|pronotum length")) {
      var eL = vals["val:elytra|length"];
      var pL = vals["val:pronotum|length"];
      var lOp = Math.abs(eL - pL) / Math.max(eL, pL) <= 0.03 ? "=" : (eL < pL ? "<" : ">");
      parts.push("Elytra length " + lOp + " pronotum length");
    }
    if (vals["val:elytra|width"] && vals["val:pronotum|width"] && hasDerive("cmp:elytra width|pronotum width")) {
      var eW = vals["val:elytra|width"];
      var pW = vals["val:pronotum|width"];
      var wOp = Math.abs(eW - pW) / Math.max(eW, pW) <= 0.03 ? "=" : (eW < pW ? "<" : ">");
      parts.push("Elytra width " + wOp + " pronotum width");
    }
    return parts;
  }

  function applySizeMeasurements(measurements, inputMap) {
    var managedIds = {};
    measurements.forEach(function (m) {
      managedIds[m.char_id] = true;
    });
    var nextObsList = state.observations.filter(function (obs) {
      return !(managedIds[obs.char_id] && obs.kind === "numeric" && obs.op === "eq");
    });

    measurements.forEach(function (m) {
      var inp = inputMap[m.char_id];
      if (!inp) return;
      var raw = String(inp.value || "").replace(",", ".").trim();
      if (!raw) return;
      var num = parseFloat(raw);
      if (!isFinite(num) || num <= 0) return;
      var unitSuffix = m.unit && m.unit !== "%" ? " " + m.unit : (m.unit || "");
      nextObsList.push({
        char_id: m.char_id,
        char_label: m.label,
        kind: "numeric",
        op: "eq",
        value: num,
        threshold: num,
        label: String(num) + unitSuffix,
        source: "matrix",
      });
    });

    state.observations = nextObsList;
    state.skipped = [];
    fetchStep();
  }

  function matchesMeasurementSearch(measurements, query) {
    if (!query) return true;
    var keywords = ["size", "measure", "length", "width", "ratio", "mm", "body", "pronotum", "elytra", "declivity"];
    for (var i = 0; i < keywords.length; i += 1) {
      if (keywords[i].indexOf(query) !== -1 || query.indexOf(keywords[i]) !== -1) {
        return true;
      }
    }
    return measurements.some(function (m) {
      return (
        (m.label || "").toLowerCase().indexOf(query) !== -1 ||
        (m.group_label || "").toLowerCase().indexOf(query) !== -1
      );
    });
  }

  function renderSizeMeasurementsCard(measurements, currentNumVals) {
    var card = el("div", "tk-measure-card");
    card.setAttribute("data-testid", "tk-measurements-card");

    var head = el("div", "tk-measure-head");
    head.appendChild(el("span", "tk-measure-title", "Measurements (mm)"));
    head.appendChild(el("span", "tk-muted", "Ratios calculate automatically"));
    card.appendChild(head);

    var grouped = [];
    var groupByKey = {};
    var relevantDerives = {};
    measurements.forEach(function (m) {
      var gk = m.group_key || "body";
      if (!groupByKey[gk]) {
        groupByKey[gk] = { key: gk, label: m.group_label || "Body", items: [] };
        grouped.push(groupByKey[gk]);
      }
      groupByKey[gk].items.push(m);
      (m.derives || []).forEach(function (tId) {
        relevantDerives[tId] = true;
      });
    });

    var grid = el("div", "tk-measure-grid");
    var inputMap = {};
    var previewEl = el("div", "tk-measure-preview hidden");
    previewEl.setAttribute("data-testid", "tk-measure-preview");

    function updatePreview() {
      var parts = computeLiveDerivedPreview(inputMap, relevantDerives);
      if (parts.length) {
        previewEl.textContent = "Auto-calculated: " + parts.join(" · ");
        previewEl.classList.remove("hidden");
      } else {
        previewEl.textContent = "";
        previewEl.classList.add("hidden");
      }
    }

    grouped.forEach(function (grp) {
      var box = el("div", "tk-measure-group");
      box.appendChild(el("div", "tk-measure-group-label", grp.label));
      var inputsWrap = el("div", "tk-measure-inputs");

      grp.items.forEach(function (m) {
        var field = el("div", "tk-measure-field");
        var dimText = m.dim === "width" ? "Width" : "Length";
        var fieldId = "tk-measure-" + m.char_id.replace(/[^a-z0-9]+/gi, "-");
        var lbl = el("label", "tk-measure-dim", dimText);
        lbl.setAttribute("for", fieldId);
        field.appendChild(lbl);

        var row = el("div", "tk-measure-input-row");
        var inp = document.createElement("input");
        inp.id = fieldId;
        inp.type = "number";
        inp.className = "tk-measure-input";
        inp.step = "0.01";
        inp.min = "0";
        inp.setAttribute("data-measure-char", m.char_id);
        inp.setAttribute("aria-label", m.label + " (mm)");
        if (m.min_value !== null && m.min_value !== undefined && m.max_value !== null && m.max_value !== undefined) {
          inp.placeholder = String(m.min_value) + " to " + String(m.max_value);
        } else {
          inp.placeholder = "mm";
        }
        if (currentNumVals[m.char_id]) {
          inp.value = currentNumVals[m.char_id];
        }
        inp.addEventListener("input", updatePreview);
        inp.addEventListener("keydown", function (ev) {
          if (ev.key === "Enter") {
            ev.preventDefault();
            applySizeMeasurements(measurements, inputMap);
          }
        });
        inputMap[m.char_id] = inp;
        row.appendChild(inp);
        row.appendChild(el("span", "tk-num-unit", m.unit || "mm"));
        field.appendChild(row);
        inputsWrap.appendChild(field);
      });

      box.appendChild(inputsWrap);
      grid.appendChild(box);
    });

    card.appendChild(grid);
    card.appendChild(previewEl);
    updatePreview();

    var foot = el("div", "tk-measure-foot");
    var applyBtn = el("button", "btn-secondary tk-num-apply", "Apply measurements");
    applyBtn.type = "button";
    applyBtn.setAttribute("data-testid", "tk-apply-measurements");
    applyBtn.addEventListener("click", function () {
      applySizeMeasurements(measurements, inputMap);
    });
    foot.appendChild(applyBtn);
    card.appendChild(foot);
    return card;
  }

  function renderMatrixPanel() {
    if (!els.matrixDetails || !els.matrixList || !els.matrixRegions) return;
    var catalog = state.matrixCharacters || [];
    var sizeMeasurements = state.sizeMeasurements || [];
    if (!catalog.length && !sizeMeasurements.length) {
      els.matrixDetails.classList.add("hidden");
      return;
    }
    els.matrixDetails.classList.remove("hidden");

    if (els.matrixCount) {
      els.matrixCount.textContent = plural(catalog.length, "description", "descriptions");
    }

    // Build region tabs only for regions present in this scope
    var presentRegions = {};
    catalog.forEach(function (c) {
      presentRegions[c.region_key || "other"] = true;
    });
    if (sizeMeasurements.length) {
      presentRegions.size = true;
    }
    if (state.matrixRegion !== "all" && !presentRegions[state.matrixRegion]) {
      state.matrixRegion = "all";
    }

    clearNode(els.matrixRegions);
    REGION_META.forEach(function (reg) {
      if (reg.key !== "all" && !presentRegions[reg.key]) return;
      var tab = el("button", "tk-region-tab" + (state.matrixRegion === reg.key ? " is-active" : ""), reg.label);
      tab.type = "button";
      tab.setAttribute("role", "tab");
      tab.setAttribute("aria-selected", String(state.matrixRegion === reg.key));
      tab.addEventListener("click", function () {
        state.matrixRegion = reg.key;
        renderMatrixPanel();
      });
      els.matrixRegions.appendChild(tab);
    });

    var query = (els.matrixSearch ? els.matrixSearch.value : "").trim().toLowerCase();
    var showMeasurementsCard =
      sizeMeasurements.length > 0 &&
      (state.matrixRegion === "size" || state.matrixRegion === "all") &&
      matchesMeasurementSearch(sizeMeasurements, query);

    var measuredIdSet = {};
    if (showMeasurementsCard) {
      sizeMeasurements.forEach(function (m) {
        measuredIdSet[m.char_id] = true;
      });
    }

    var visible = catalog.filter(function (c) {
      if (showMeasurementsCard && measuredIdSet[c.char_id]) {
        return false;
      }
      if (state.matrixRegion !== "all" && (c.region_key || "other") !== state.matrixRegion) {
        return false;
      }
      if (!query) return true;
      if ((c.label || "").toLowerCase().indexOf(query) !== -1) return true;
      if (c.kind === "categorical" && Array.isArray(c.states)) {
        return c.states.some(function (st) {
          return (st.label || "").toLowerCase().indexOf(query) !== -1;
        });
      }
      return false;
    });

    clearNode(els.matrixList);
    if (!showMeasurementsCard && !visible.length) {
      els.matrixList.appendChild(el("p", "tk-muted", "No descriptions match this search."));
      return;
    }

    // Map existing exact numeric matrix values by char_id so inputs display current value
    var currentNumVals = {};
    state.observations.forEach(function (obs) {
      if (obs.kind === "numeric" && obs.op === "eq" && obs.value !== null && obs.value !== undefined) {
        currentNumVals[obs.char_id] = String(obs.value);
      }
    });

    if (showMeasurementsCard) {
      els.matrixList.appendChild(renderSizeMeasurementsCard(sizeMeasurements, currentNumVals));
    }

    visible.slice(0, 40).forEach(function (c) {
      var row = el("div", "tk-matrix-row");
      var rHead = el("div", "tk-matrix-row-head");
      rHead.appendChild(el("span", "tk-matrix-char-label", c.label || c.char_id));
      if (c.kind === "numeric") {
        var unitTxt = c.unit && c.unit !== "%" ? " " + c.unit : (c.unit || "");
        rHead.appendChild(el("span", "tk-muted", String(c.min_value) + " to " + String(c.max_value) + unitTxt));
      }
      row.appendChild(rHead);
      if (c.ratio_explanation) {
        row.appendChild(el("div", "tk-matrix-char-hint", c.ratio_explanation));
      }

      if (c.kind === "categorical") {
        var pillsWrap = el("div", "tk-matrix-states");
        (c.states || []).forEach(function (st) {
          var active = isMatrixStateSelected(c.char_id, st.value, st.negated);
          var pill = el("button", "tk-state-pill" + (active ? " is-selected" : ""), st.label);
          pill.type = "button";
          pill.setAttribute("aria-pressed", String(active));
          pill.setAttribute("data-testid", "tk-matrix-state");
          pill.addEventListener("click", function () {
            toggleMatrixCategoricalState(c, st);
          });
          pillsWrap.appendChild(pill);
        });
        row.appendChild(pillsWrap);
      } else {
        var form = el("div", "tk-num-form");
        var inp = document.createElement("input");
        inp.type = "number";
        inp.className = "tk-num-input";
        inp.step = c.is_integer ? "1" : "0.1";
        inp.min = "0";
        inp.placeholder = String(c.min_value) + " to " + String(c.max_value);
        inp.setAttribute("aria-label", c.label || "Measurement");
        if (currentNumVals[c.char_id]) {
          inp.value = currentNumVals[c.char_id];
        }
        form.appendChild(inp);
        if (c.unit) {
          form.appendChild(el("span", "tk-num-unit", c.unit));
        }
        var applyBtn = el("button", "btn-secondary tk-num-apply", "Apply");
        applyBtn.type = "button";
        applyBtn.addEventListener("click", function () {
          applyMatrixNumericValue(c, inp.value);
        });
        inp.addEventListener("keydown", function (ev) {
          if (ev.key === "Enter") {
            ev.preventDefault();
            applyMatrixNumericValue(c, inp.value);
          }
        });
        form.appendChild(applyBtn);
        row.appendChild(form);
      }

      els.matrixList.appendChild(row);
    });
  }

  // --- Right column: Likely species ---
  function renderCandidateItem(sp, activeObsCount, hasSoftWeights) {
    var row = el("li", "tk-candidate-row");
    var main = el("div", "tk-candidate-main");
    main.appendChild(createSpeciesLink(sp, "tk-candidate-link"));

    var meta = el("span", "tk-candidate-meta");
    var pct = Number(sp.score_pct || 0);
    var mmC = Number(sp.mismatch_count || 0);
    var evalC = Number(sp.evaluated_count || 0);
    var matchC = Number(sp.matched_count || 0);

    if (activeObsCount > 0) {
      if (evalC > 0) {
        var pillClass = mmC > 0 ? "tk-pill tk-pill-amber" : (matchC === evalC && pct >= 50 ? "tk-pill tk-pill-ok" : "tk-pill tk-pill-neutral");
        var badgeTxt = fmtNum(matchC) + "/" + fmtNum(evalC);
        if (pct >= 5 || (hasSoftWeights && pct >= 1)) {
          badgeTxt += " · " + String(Math.round(pct)) + "%";
        }
        meta.appendChild(el("span", pillClass, badgeTxt));
      } else {
        meta.appendChild(el("span", "tk-pill tk-pill-neutral", "Unrecorded"));
      }
    }
    main.appendChild(meta);
    row.appendChild(main);

    if (activeObsCount > 0 && pct >= 1) {
      var pTrack = el("div", "tk-candidate-prob-track");
      var pFillClass = "tk-candidate-prob-fill";
      if (mmC > 0) {
        pFillClass += " tk-candidate-prob-fill--amber";
      } else if (evalC > 0 && matchC === evalC && pct >= 50) {
        pFillClass += " tk-candidate-prob-fill--ok";
      }
      var pFill = el("div", pFillClass);
      pFill.style.width = String(Math.min(100, Math.max(2, Math.round(pct)))) + "%";
      pTrack.appendChild(pFill);
      row.appendChild(pTrack);
    }

    if (sp.conflicts && sp.conflicts.length) {
      var diffLabels = [];
      sp.conflicts.forEach(function (cf) {
        var lbl = cf && cf.char_label ? cf.char_label : "";
        if (lbl && diffLabels.indexOf(lbl) === -1) {
          diffLabels.push(lbl);
        }
      });
      if (diffLabels.length) {
        row.appendChild(el("div", "tk-candidate-conflict", "Differs on: " + diffLabels.join(", ")));
      }
    }
    return row;
  }

  function renderCandidatesList(data) {
    if (!els.candidateList) return;
    var q = (els.candidateSearch ? els.candidateSearch.value : "").trim().toLowerCase();
    var allCands = Array.isArray(data.candidates) ? data.candidates : [];
    var remainingCount = Number(data.remaining_count || 0);
    var summary = data.choices_summary || {};
    var activeObsCount = Number(
      summary.active_count !== undefined
        ? summary.active_count
        : (Array.isArray(data.observations) ? data.observations.length : 0)
    );
    var hasSoftWeights = Boolean(data.has_soft_weights);

    var filtered = q
      ? allCands.filter(function (sp) {
          var sci = (sp && sp.scientific_name ? String(sp.scientific_name) : "").toLowerCase();
          var genus = (sp && sp.genus ? String(sp.genus) : "").toLowerCase();
          var tribe = (sp && sp.tribe ? String(sp.tribe) : "").toLowerCase();
          return sci.indexOf(q) !== -1 || genus.indexOf(q) !== -1 || tribe.indexOf(q) !== -1;
        })
      : allCands;

    if (els.candidatesCount) {
      els.candidatesCount.textContent = plural(remainingCount, "species", "species");
    }
    if (els.jumpCandidatesCount) {
      els.jumpCandidatesCount.textContent = plural(remainingCount, "species", "species");
    }
    clearNode(els.candidateList);

    if (!filtered.length) {
      var li = el("li", "tk-candidate-row");
      li.appendChild(el("span", "tk-muted", q ? "No species match this search." : "No matching species."));
      els.candidateList.appendChild(li);
    } else {
      filtered.forEach(function (sp) {
        if (!sp) return;
        els.candidateList.appendChild(renderCandidateItem(sp, activeObsCount, hasSoftWeights));
      });
    }

    if (els.runnerupsWrap && els.runnerupsList) {
      var runnerUps = Array.isArray(data.runner_ups) ? data.runner_ups : [];
      var filteredRunners = q
        ? runnerUps.filter(function (sp) {
            return (sp && sp.scientific_name ? String(sp.scientific_name) : "").toLowerCase().indexOf(q) !== -1;
          })
        : runnerUps;
      clearNode(els.runnerupsList);
      if (filteredRunners.length) {
        els.runnerupsWrap.classList.remove("hidden");
        filteredRunners.forEach(function (sp) {
          els.runnerupsList.appendChild(renderCandidateItem(sp, activeObsCount, hasSoftWeights));
        });
      } else {
        els.runnerupsWrap.classList.add("hidden");
      }
    }

    if (els.candidateNote) {
      if (data.candidates_truncated) {
        els.candidateNote.textContent =
          "Showing the top " + fmtNum(allCands.length) + " of " + fmtNum(remainingCount) + " species. Add descriptions to narrow further.";
        els.candidateNote.classList.remove("hidden");
      } else {
        els.candidateNote.textContent = "";
        els.candidateNote.classList.add("hidden");
      }
    }
  }

  function renderStepView() {
    var data = state.stepData;
    if (!data) return;

    var obsList = Array.isArray(data.observations) ? data.observations : [];
    var remainingCount = Number(data.remaining_count || 0);
    var isEmpty = remainingCount === 0 && obsList.length === 0;
    if (els.emptyWrap) {
      els.emptyWrap.classList.toggle("hidden", !isEmpty);
    }

    renderSelectedBar(data);
    renderNoveltyAlert(data);
    renderTopMatchCard(data);
    renderCoupletCard(data);
    renderChoicesPanel(data);
    renderMatrixPanel();
    renderCandidatesList(data);
  }

  // --- Glossary modal ---
  function renderGlossaryDefinitions(dlEl, items) {
    clearNode(dlEl);
    items.forEach(function (item) {
      var wrap = document.createElement("div");
      wrap.appendChild(el("dt", "", item.term));
      wrap.appendChild(el("dd", "", item.definition));
      dlEl.appendChild(wrap);
    });
  }

  function openGlossaryModal(charLabel, matchedTerms) {
    els.glossaryHeading.textContent = "Terms for " + charLabel;
    if (matchedTerms && matchedTerms.length) {
      renderGlossaryDefinitions(els.glossaryMatched, matchedTerms);
      els.glossaryMatched.classList.remove("hidden");
      els.glossaryNone.classList.add("hidden");
    } else {
      clearNode(els.glossaryMatched);
      els.glossaryMatched.classList.add("hidden");
      els.glossaryNone.classList.remove("hidden");
    }
    if (typeof els.glossaryDialog.showModal === "function" && !els.glossaryDialog.open) {
      els.glossaryDialog.showModal();
    }
  }

  function filterFullGlossary() {
    if (!state.fullGlossaryTerms) return;
    var q = (els.glossarySearch.value || "").trim().toLowerCase();
    var hits = q
      ? state.fullGlossaryTerms.filter(function (item) {
          return item.term.toLowerCase().indexOf(q) !== -1 || item.definition.toLowerCase().indexOf(q) !== -1;
        })
      : state.fullGlossaryTerms;
    if (!hits.length) {
      els.glossaryAllList.classList.add("hidden");
      els.glossaryAllStatus.textContent = "No matching glossary terms.";
      els.glossaryAllStatus.classList.remove("hidden");
      return;
    }
    renderGlossaryDefinitions(els.glossaryAllList, hits);
    els.glossaryAllList.classList.remove("hidden");
    els.glossaryAllStatus.classList.add("hidden");
  }

  function ensureFullGlossaryLoaded() {
    if (state.fullGlossaryTerms !== null) {
      filterFullGlossary();
      return;
    }
    els.glossaryAllStatus.textContent = "Loading";
    els.glossaryAllStatus.classList.remove("hidden");
    fetch(GLOSSARY_URL, { credentials: "same-origin" })
      .then(function (resp) {
        if (!resp.ok) throw new Error("Failed to load glossary.");
        return resp.json();
      })
      .then(function (payload) {
        state.fullGlossaryTerms = payload.terms || [];
        filterFullGlossary();
      })
      .catch(function () {
        els.glossaryAllStatus.textContent = "Could not load the full glossary.";
      });
  }

  // --- Event wiring & hydration ---
  function readEmbeddedInitialStep() {
    var scriptEl = document.getElementById("tk-initial-step");
    if (!scriptEl) return null;
    var raw = (scriptEl.textContent || "").trim();
    if (!raw) return null;
    try {
      var parsed = JSON.parse(raw);
      return parsed && typeof parsed === "object" ? parsed : null;
    } catch (_err) {
      return null;
    }
  }

  function onScopeOrOptionChange() {
    if (state.confTimer) {
      window.clearTimeout(state.confTimer);
      state.confTimer = null;
    }
    state.observations = [];
    state.skipped = [];
    state.matrixCharacters = [];
    state.sizeMeasurements = [];
    state.derivedRatios = [];
    state.matrixCatalogSig = "";
    state.matrixRegion = "all";
    state.stepData = null;
    state.choicesOrderKeys = null;
    state.choicesPanelUserToggled = false;
    state.choicesPanelOpen = false;
    state.pendingFocusKey = "";
    updateOptionsSummary();
    syncUrl();
    fetchStep();
  }

  function init() {
    state.scope = els.scopeInput ? els.scopeInput.value : "";
    state.sex = els.sexSelect ? els.sexSelect.value : "";
    updateOptionsSummary();

    if (els.scopeList) {
      els.scopeList.addEventListener("click", function (ev) {
        var btn = ev.target && ev.target.closest ? ev.target.closest(".tk-scope-opt") : null;
        if (!btn) return;
        selectScope(btn.getAttribute("data-scope-value") || "", btn.getAttribute("data-scope-label") || "All taxa");
      });
    }

    if (els.scopeSearch) {
      els.scopeSearch.addEventListener("input", function () {
        filterScopeList(els.scopeSearch.value);
      });
      els.scopeSearch.addEventListener("keydown", function (ev) {
        if (ev.key === "Enter") {
          ev.preventDefault();
          var firstOpt = els.scopeList ? els.scopeList.querySelector(".tk-scope-group .tk-scope-opt:not(.hidden)") : null;
          if (!firstOpt && els.scopeList) {
            firstOpt = els.scopeList.querySelector(".tk-scope-opt:not(.hidden)");
          }
          if (firstOpt) {
            selectScope(firstOpt.getAttribute("data-scope-value") || "", firstOpt.getAttribute("data-scope-label") || "All taxa");
          }
        }
      });
    }

    if (els.scopeDropdown) {
      els.scopeDropdown.addEventListener("toggle", function () {
        if (els.scopeDropdown.open) {
          if (els.optionsDetails) els.optionsDetails.open = false;
          if (els.scopeSearch && (!window.matchMedia || !window.matchMedia("(pointer: coarse)").matches)) {
            els.scopeSearch.focus();
          }
        }
      });
    }

    if (els.jumpCandidates && els.candidatesCard) {
      els.jumpCandidates.addEventListener("click", function () {
        els.candidatesCard.scrollIntoView({ behavior: "smooth", block: "start" });
      });
    }

    function endSliderDrag() {
      if (!state.draggingSlider) return;
      state.draggingSlider = false;
      if (state.deferredChoicesData) {
        var pendingData = state.deferredChoicesData;
        state.deferredChoicesData = null;
        renderChoicesPanel(pendingData);
      }
    }
    window.addEventListener("pointerup", endSliderDrag);
    window.addEventListener("pointercancel", endSliderDrag);
    window.addEventListener("touchend", endSliderDrag, { passive: true });
    window.addEventListener("touchcancel", endSliderDrag, { passive: true });

    if (els.optionsDetails) {
      els.optionsDetails.addEventListener("toggle", function () {
        if (els.optionsDetails.open && els.scopeDropdown) {
          els.scopeDropdown.open = false;
        }
      });
    }

    document.addEventListener("click", function (ev) {
      if (els.scopeDropdown && els.scopeDropdown.open && !els.scopeDropdown.contains(ev.target)) {
        els.scopeDropdown.open = false;
      }
      if (els.optionsDetails && els.optionsDetails.open && !els.optionsDetails.contains(ev.target)) {
        els.optionsDetails.open = false;
      }
    });

    document.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape") {
        if (els.scopeDropdown && els.scopeDropdown.open) els.scopeDropdown.open = false;
        if (els.optionsDetails && els.optionsDetails.open) els.optionsDetails.open = false;
      }
    });

    if (els.sexSelect) {
      els.sexSelect.addEventListener("change", function () {
        state.sex = els.sexSelect.value;
        if (els.optionsDetails) els.optionsDetails.open = false;
        onScopeOrOptionChange();
      });
    }

    if (els.matrixSearch) {
      els.matrixSearch.addEventListener("input", function () {
        renderMatrixPanel();
      });
    }

    if (els.choicesPanel) {
      els.choicesPanel.addEventListener("toggle", function () {
        if (state.choicesPanelExpectedOpen !== undefined && els.choicesPanel.open === state.choicesPanelExpectedOpen) {
          state.choicesPanelOpen = els.choicesPanel.open;
          return;
        }
        state.choicesPanelUserToggled = true;
        state.choicesPanelOpen = els.choicesPanel.open;
        state.choicesPanelExpectedOpen = els.choicesPanel.open;
      });
    }

    if (els.candidateSearch) {
      els.candidateSearch.addEventListener("input", function () {
        if (state.stepData) renderCandidatesList(state.stepData);
      });
    }

    if (els.glossaryAllWrap) {
      els.glossaryAllWrap.addEventListener("toggle", function () {
        if (els.glossaryAllWrap.open) {
          ensureFullGlossaryLoaded();
        }
      });
    }
    if (els.glossarySearch) {
      els.glossarySearch.addEventListener("input", filterFullGlossary);
    }

    window.addEventListener("pageshow", function (event) {
      if (event.persisted && !state.activeController) {
        setLoading(false);
      }
    });

    var embeddedStep = readEmbeddedInitialStep();
    if (embeddedStep) {
      setLoading(false);
      showError("");
      applyStepPayload(embeddedStep);
    } else {
      setLoading(true);
      fetchStep();
    }
  }

  init();
})();
