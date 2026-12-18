(function () {
  "use strict";

  var rootEl = document.getElementById("taxonomy-key-page");
  if (!rootEl) return;

  var STEP_URL = rootEl.getAttribute("data-step-url") || "";
  var TREE_URL = rootEl.getAttribute("data-tree-url") || "";
  var GLOSSARY_URL = rootEl.getAttribute("data-glossary-url") || "";
  var INITIAL_VIEW = rootEl.getAttribute("data-initial-view") || "step";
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
    modeStepBtn: document.getElementById("tk-mode-step"),
    modeTreeBtn: document.getElementById("tk-mode-tree"),
    loading: document.getElementById("tk-loading"),
    error: document.getElementById("tk-error"),
    stepView: document.getElementById("tk-step-view"),
    treeView: document.getElementById("tk-tree-view"),
    selectedBar: document.getElementById("tk-selected-bar"),
    noveltyAlert: document.getElementById("tk-novelty-alert"),
    resultCard: document.getElementById("tk-result-card"),
    coupletCard: document.getElementById("tk-couplet-card"),
    matrixDetails: document.getElementById("tk-matrix-details"),
    matrixCount: document.getElementById("tk-matrix-count"),
    matrixSearch: document.getElementById("tk-matrix-search"),
    matrixRegions: document.getElementById("tk-matrix-regions"),
    matrixList: document.getElementById("tk-matrix-list"),
    emptyWrap: document.getElementById("tk-empty-wrap"),
    candidatesCount: document.getElementById("tk-candidates-count"),
    candidateSearch: document.getElementById("tk-candidate-search"),
    candidateList: document.getElementById("tk-candidate-list"),
    runnerupsWrap: document.getElementById("tk-runnerups-wrap"),
    runnerupsList: document.getElementById("tk-runnerups-list"),
    candidateNote: document.getElementById("tk-candidate-note"),
    treeHeading: document.getElementById("tk-tree-heading"),
    treeSubtitle: document.getElementById("tk-tree-subtitle"),
    copyTreeBtn: document.getElementById("tk-copy-tree-btn"),
    treeNotice: document.getElementById("tk-tree-notice"),
    treeList: document.getElementById("tk-tree-list"),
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
    view: INITIAL_VIEW === "tree" ? "tree" : "step",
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
    matrixTouched: false,
    stepData: null,
    treeData: null,
    treeCache: {},
    fullGlossaryTerms: null,
    requestSeq: 0,
    activeController: null,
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

  function speciesPageHref(sp) {
    var spId = sp && sp.species_id ? String(sp.species_id) : "";
    return spId ? "/taxonomy/species/" + encodeURIComponent(spId) + "/" : "/taxonomy/";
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

  function cancelInFlightRequest() {
    state.requestSeq += 1;
    if (state.activeController) {
      try {
        state.activeController.abort();
      } catch (_err) {
        // Ignore abort errors from already-settled controllers.
      }
      state.activeController = null;
    }
    setLoading(false);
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
    if (state.view === "tree") params.set("view", "tree");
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

  function fetchStep() {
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
      observations: state.observations,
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

  function treeSignature() {
    return [
      state.scope,
      state.sex,
      state.candidateSubjects ? state.candidateSubjects.join(",") : "",
    ].join("|");
  }

  function fetchTree() {
    var sig = treeSignature();
    if (state.treeCache[sig]) {
      cancelInFlightRequest();
      showError("");
      state.treeData = state.treeCache[sig];
      renderTreeView();
      return Promise.resolve();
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
    var payload = {
      scope: state.scope,
      sex: state.sex,
      source_mode: "all",
      include_unrecorded: false,
    };
    if (state.candidateSubjects) {
      payload.candidate_subjects = state.candidateSubjects;
    }
    return postJson(TREE_URL, payload, controller ? controller.signal : null)
      .then(function (data) {
        if (seq !== state.requestSeq) return;
        var safeData = data || {};
        state.treeCache[sig] = safeData;
        state.treeData = safeData;
        renderTreeView();
      })
      .catch(function (err) {
        if (seq !== state.requestSeq || (err && err.name === "AbortError")) return;
        showError((err && err.message) || "Could not build the full bracketed key.");
      })
      .finally(function () {
        if (state.activeController === controller) {
          state.activeController = null;
        }
        if (seq === state.requestSeq) setLoading(false);
      });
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
    fetchStep();
  }

  function removeObservationAt(idx) {
    state.observations = state.observations.filter(function (_item, i) {
      return i !== idx;
    });
    state.skipped = [];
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
      var isConflict = Boolean(obs.suspected_conflict || suspectedSet[obs.char_id]);
      var chip = el("button", "tk-obs-chip" + (isConflict ? " tk-obs-chip--conflict" : ""));
      chip.type = "button";
      chip.setAttribute("data-testid", "tk-obs-chip");
      if (isConflict) {
        chip.setAttribute("data-conflict", "true");
        chip.title = "Conflicts with top candidates; click to clear";
      } else {
        chip.title = "Remove " + (obs.char_label || "description");
      }
      chip.appendChild(el("span", "tk-obs-chip-char", (obs.char_label || obs.char_id) + ":"));
      chip.appendChild(el("span", "tk-obs-chip-val", obs.label || ""));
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
      statusOk.appendChild(el("span", "", "Top match"));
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

      var pageLink = el("a", "btn-secondary");
      pageLink.href = speciesPageHref(topMatch);
      pageLink.textContent = "Species page";
      links.appendChild(pageLink);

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
      parts.push("Body ratio " + fmtRatio(vals["size:body length"] / vals["size:body width"]));
    }
    if (vals["val:pronotum|length"] && vals["val:pronotum|width"]) {
      if (hasDerive("val:pronotum|ratio")) {
        parts.push("Pronotum ratio " + fmtRatio(vals["val:pronotum|length"] / vals["val:pronotum|width"]));
      } else if (hasDerive("cmp:pronotum length|pronotum width")) {
        var pl = vals["val:pronotum|length"];
        var pw = vals["val:pronotum|width"];
        var pOp = Math.abs(pl - pw) / Math.max(pl, pw) <= 0.03 ? "=" : (pl < pw ? "<" : ">");
        parts.push("Pronotum length " + pOp + " width");
      }
    }
    if (vals["val:elytra|length"] && vals["val:elytra|width"]) {
      if (hasDerive("val:elytra|ratio")) {
        parts.push("Elytra ratio " + fmtRatio(vals["val:elytra|length"] / vals["val:elytra|width"]));
      } else if (hasDerive("cmp:elytra length|elytra width")) {
        var elen = vals["val:elytra|length"];
        var ewid = vals["val:elytra|width"];
        var eOp = Math.abs(elen - ewid) / Math.max(elen, ewid) <= 0.03 ? "=" : (elen < ewid ? "<" : ">");
        parts.push("Elytra length " + eOp + " width");
      }
    }
    if (vals["val:elytral declivity|length"] && vals["val:elytra|length"] && hasDerive("val:elytral declivity|ratio")) {
      parts.push("Declivity ratio " + fmtRatio(vals["val:elytral declivity|length"] / vals["val:elytra|length"]));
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

    if (!state.matrixTouched && window.innerWidth >= 1024) {
      els.matrixDetails.open = true;
    }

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
  function renderCandidateItem(sp, obsCount) {
    var row = el("li", "tk-candidate-row");
    var main = el("div", "tk-candidate-main");
    main.appendChild(createSpeciesLink(sp, "tk-candidate-link"));

    var meta = el("span", "tk-candidate-meta");
    if (obsCount > 0) {
      var evalC = Number(sp.evaluated_count || 0);
      var matchC = Number(sp.matched_count || 0);
      var mmC = Number(sp.mismatch_count || 0);
      var pct = Number(sp.score_pct || 0);

      if (evalC > 0) {
        var pillClass = mmC > 0 ? "tk-pill tk-pill-amber" : (matchC === evalC && pct >= 50 ? "tk-pill tk-pill-ok" : "tk-pill tk-pill-neutral");
        var badgeTxt = fmtNum(matchC) + "/" + fmtNum(evalC);
        if (pct >= 5) {
          badgeTxt += " · " + String(Math.round(pct)) + "%";
        }
        meta.appendChild(el("span", pillClass, badgeTxt));
      } else {
        meta.appendChild(el("span", "tk-pill tk-pill-neutral", "Unrecorded"));
      }
    }
    main.appendChild(meta);
    row.appendChild(main);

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
    var obsCount = Array.isArray(data.observations) ? data.observations.length : 0;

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
    clearNode(els.candidateList);

    if (!filtered.length) {
      var li = el("li", "tk-candidate-row");
      li.appendChild(el("span", "tk-muted", q ? "No species match this search." : "No matching species."));
      els.candidateList.appendChild(li);
    } else {
      filtered.forEach(function (sp) {
        if (!sp) return;
        els.candidateList.appendChild(renderCandidateItem(sp, obsCount));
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
          els.runnerupsList.appendChild(renderCandidateItem(sp, obsCount));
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
    renderMatrixPanel();
    renderCandidatesList(data);
  }

  // --- Full bracketed tree rendering ---
  function renderTreeLead(lead) {
    var row = el("div", "tk-tree-lead");
    if (!lead) return row;
    var left = el("div", "tk-tree-lead-text");
    left.appendChild(el("span", "tk-tree-code", lead.code || ""));
    left.appendChild(el("span", "", lead.label || ""));
    row.appendChild(left);

    var dest = el("div", "tk-tree-dest");
    if (lead.target_type === "couplet") {
      var jumpBtn = el("button", "tk-jump-btn");
      jumpBtn.type = "button";
      jumpBtn.appendChild(el("span", "", "Couplet " + lead.target_couplet));
      jumpBtn.appendChild(icon("fi-rr-angle-small-right"));
      jumpBtn.addEventListener("click", function () {
        var targetEl = document.getElementById("tk-couplet-" + lead.target_couplet);
        if (!targetEl) return;
        targetEl.scrollIntoView({ behavior: "smooth", block: "center" });
        targetEl.classList.add("is-highlighted");
        window.setTimeout(function () {
          targetEl.classList.remove("is-highlighted");
        }, 1600);
      });
      dest.appendChild(jumpBtn);
      dest.appendChild(el("span", "tk-muted", "(" + plural(Number(lead.species_count || 0), "species", "species") + ")"));
    } else if (lead.target_type === "species" && lead.species) {
      dest.appendChild(createSpeciesLink(lead.species, "tk-species-leaf"));
    } else if (lead.target_type === "cluster" && lead.cluster) {
      var det = el("details", "tk-cluster-details");
      var sum = el("summary", "", "Unresolved group (" + plural(lead.cluster.length, "species", "species") + ")");
      det.appendChild(sum);
      var ul = el("ul", "tk-cluster-list");
      lead.cluster.forEach(function (sp) {
        var li = el("li", "");
        li.appendChild(createSpeciesLink(sp, "tk-candidate-link"));
        ul.appendChild(li);
      });
      det.appendChild(ul);
      dest.appendChild(det);
    }
    row.appendChild(dest);
    return row;
  }

  function renderTreeView() {
    var data = state.treeData;
    if (!data) return;

    if (els.treeHeading) {
      els.treeHeading.textContent = "Full bracketed key: " + (data.scope_label || "All taxa");
    }
    var subParts = [];
    if (data.sex) subParts.push("Sex: " + data.sex);
    if (data.diagnostics && data.diagnostics.couplet_count) {
      subParts.push(plural(data.diagnostics.couplet_count, "couplet", "couplets"));
    }
    if (els.treeSubtitle) {
      els.treeSubtitle.textContent = subParts.join(" · ");
    }

    clearNode(els.treeNotice);
    clearNode(els.treeList);
    if (els.treeNotice) els.treeNotice.classList.add("hidden");
    if (els.copyTreeBtn) els.copyTreeBtn.classList.add("hidden");

    if (data.too_large) {
      if (els.treeNotice) {
        els.treeNotice.classList.remove("hidden");
        els.treeNotice.appendChild(el("p", "", data.message || "This scope exceeds the maximum size for a full bracketed key."));
        var switchBtn = el("button", "btn-secondary", "Switch to Identify");
        switchBtn.type = "button";
        switchBtn.addEventListener("click", function () {
          if (els.modeStepBtn) els.modeStepBtn.click();
        });
        els.treeNotice.appendChild(switchBtn);
      }
    } else if (data.empty) {
      if (els.treeNotice) {
        els.treeNotice.classList.remove("hidden");
        els.treeNotice.appendChild(el("p", "", "No species with structured description or size records match this scope."));
      }
    } else {
      if (data.plain_text && els.copyTreeBtn) {
        els.copyTreeBtn.classList.remove("hidden");
      }

      if (data.single_species) {
        if (els.treeNotice) {
          els.treeNotice.classList.remove("hidden");
          var p = el("p", "");
          p.appendChild(document.createTextNode("Only one species with descriptions is present in this scope: "));
          p.appendChild(createSpeciesLink(data.single_species, "tk-species-leaf"));
          els.treeNotice.appendChild(p);
        }
      } else if (data.root_cluster) {
        if (els.treeNotice) {
          els.treeNotice.classList.remove("hidden");
          els.treeNotice.appendChild(
            el("p", "", "No single character separates the " + plural(data.root_cluster.length, "species", "species") + " in this scope.")
          );
        }
      } else if (els.treeList) {
        (data.couplets || []).forEach(function (c) {
          if (!c) return;
          var box = el("article", "tk-tree-couplet");
          box.id = "tk-couplet-" + c.number;

          var head = el("div", "tk-tree-couplet-head");
          var title = el("div", "tk-tree-couplet-title");
          title.appendChild(el("span", "tk-tree-num", String(c.number)));
          title.appendChild(el("span", "", c.char_label || ""));
          title.appendChild(createGlossaryButton(c.char_label || "", c.glossary));
          head.appendChild(title);

          if (!c.is_visible) {
            var badges = el("div", "tk-badges");
            badges.appendChild(el("span", "tk-pill tk-pill-amber", "Internal"));
            head.appendChild(badges);
          }
          box.appendChild(head);

          var leads = el("div", "tk-tree-leads");
          if (c.lead_a) leads.appendChild(renderTreeLead(c.lead_a));
          if (c.lead_b) leads.appendChild(renderTreeLead(c.lead_b));
          box.appendChild(leads);

          els.treeList.appendChild(box);
        });
      }
    }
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

  // --- View switcher & event wiring ---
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

  function setView(mode) {
    state.view = mode === "tree" ? "tree" : "step";
    var isTree = state.view === "tree";

    if (els.stepView) {
      els.stepView.classList.toggle("hidden", isTree);
      els.stepView.hidden = isTree;
    }
    if (els.treeView) {
      els.treeView.classList.toggle("hidden", !isTree);
      els.treeView.hidden = !isTree;
    }

    if (els.modeStepBtn) {
      els.modeStepBtn.classList.toggle("tab-segment-active", !isTree);
      els.modeStepBtn.classList.toggle("tab-segment-inactive", isTree);
      els.modeStepBtn.setAttribute("aria-selected", String(!isTree));
    }

    if (els.modeTreeBtn) {
      els.modeTreeBtn.classList.toggle("tab-segment-active", isTree);
      els.modeTreeBtn.classList.toggle("tab-segment-inactive", !isTree);
      els.modeTreeBtn.setAttribute("aria-selected", String(isTree));
    }

    syncUrl();
    if (isTree) {
      fetchTree();
    } else if (!state.stepData) {
      fetchStep();
    } else {
      cancelInFlightRequest();
      showError("");
    }
  }

  function onScopeOrOptionChange() {
    state.observations = [];
    state.skipped = [];
    state.matrixCharacters = [];
    state.sizeMeasurements = [];
    state.derivedRatios = [];
    state.matrixCatalogSig = "";
    state.matrixRegion = "all";
    state.stepData = null;
    state.treeData = null;
    updateOptionsSummary();
    syncUrl();
    if (state.view === "tree") {
      fetchTree();
    } else {
      fetchStep();
    }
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
          if (els.scopeSearch) els.scopeSearch.focus();
        }
      });
    }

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

    if (els.modeStepBtn) {
      els.modeStepBtn.addEventListener("click", function () {
        setView("step");
      });
    }
    if (els.modeTreeBtn) {
      els.modeTreeBtn.addEventListener("click", function () {
        setView("tree");
      });
    }

    if (els.matrixDetails) {
      els.matrixDetails.addEventListener("toggle", function () {
        state.matrixTouched = true;
      });
    }

    if (els.matrixSearch) {
      els.matrixSearch.addEventListener("input", function () {
        renderMatrixPanel();
      });
    }

    if (els.candidateSearch) {
      els.candidateSearch.addEventListener("input", function () {
        if (state.stepData) renderCandidatesList(state.stepData);
      });
    }

    if (els.copyTreeBtn) {
      els.copyTreeBtn.addEventListener("click", function () {
        if (!state.treeData || !state.treeData.plain_text) return;
        var text = state.treeData.plain_text;
        if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
          navigator.clipboard
            .writeText(text)
            .then(function () {
              clearNode(els.copyTreeBtn);
              els.copyTreeBtn.appendChild(icon("fi-rr-check"));
              els.copyTreeBtn.appendChild(el("span", "", "Copied"));
              window.setTimeout(function () {
                clearNode(els.copyTreeBtn);
                els.copyTreeBtn.appendChild(icon("fi-rr-copy"));
                els.copyTreeBtn.appendChild(el("span", "", "Copy key as text"));
              }, 2000);
            })
            .catch(function () {
              // Ignore clipboard rejection in restricted contexts.
            });
        }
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

    if (state.view === "tree") {
      setLoading(true);
      fetchTree();
    } else {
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
  }

  init();
})();
