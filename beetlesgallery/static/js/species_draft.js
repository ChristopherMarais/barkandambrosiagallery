// Inline species & synonym draft editor for Taxonomy Edit mode (PR-T3+).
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
      ".sd-pill--split{background:#dbeafe;border-color:#93c5fd;color:#1e40af;}",
      ".sd-pill--remove{background:#fee2e2;border-color:#fca5a5;color:#991b1b;}",
      ".sd-new-species-list{display:flex;flex-wrap:wrap;gap:0.4rem;padding-top:0.45rem;border-top:1px solid #e5e7eb;}",
      ".sd-new-chip{display:inline-flex;flex-wrap:wrap;align-items:center;gap:0.4rem;padding:0.25rem 0.55rem;border:1px solid #bbf7d0;border-radius:0.5rem;background:#f0fdf4;font-size:0.8rem;color:#14532d;}",
      ".sd-new-chip--split{border-color:#bfdbfe;background:#eff6ff;color:#1e3a8a;}",
      ".sd-new-chip--merge{border-color:#fecaca;background:#fef2f2;color:#7f1d1d;}",
      ".sd-btn-xs{padding:0.2rem 0.55rem;font-size:0.75rem;line-height:1.25;border-radius:0.375rem;border:1px solid #d1d5db;background:#fff;color:#374151;font-weight:600;cursor:pointer;}",
      ".sd-btn-xs:hover:not(:disabled){background:#f3f4f6;color:#111827;}",
      ".sd-btn-xs:disabled{opacity:0.5;cursor:not-allowed;}",
      ".sd-btn-xs--danger{color:#991b1b;border-color:#fecaca;}",
      ".sd-btn-xs--danger:hover:not(:disabled){background:#fef2f2;color:#7f1d1d;}",
      ".sd-btn-sm{padding:0.35rem 0.7rem;font-size:0.8rem;line-height:1.25;}",
      ".sd-inline-toolbar{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:0.5rem;margin-bottom:0.55rem;padding-bottom:0.45rem;border-bottom:1px solid #f3f4f6;}",
      ".sd-inline-meta{display:flex;flex-wrap:wrap;align-items:center;gap:0.4rem;}",
      ".sd-inline-actions{display:inline-flex;flex-wrap:wrap;align-items:center;gap:0.35rem;}",
      ".sd-staged-preview{margin:0 0 0.6rem;padding:0.5rem 0.65rem;border:1px solid #fde68a;border-radius:0.5rem;background:#fffbeb;font-size:0.8rem;color:#78350f;}",
      ".sd-staged-preview--split{border-color:#bfdbfe;background:#eff6ff;color:#1e3a8a;}",
      ".sd-staged-preview--merge{border-color:#fecaca;background:#fef2f2;color:#7f1d1d;}",
      ".sd-staged-preview ul{list-style:none;margin:0.35rem 0 0;padding:0;}",
      ".sd-staged-preview li{padding:0.15rem 0;}",
      ".sd-syn-list{list-style:none;margin:0;padding:0;}",
      ".sd-syn-row{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:0.4rem 0.75rem;padding:0.4rem 0;border-bottom:1px solid #f3f4f6;font-size:0.85rem;color:#1f2937;}",
      ".sd-syn-row--removed{opacity:0.65;text-decoration:line-through;}",
      ".sd-syn-row--staged{background:#fffbeb;padding-left:0.45rem;padding-right:0.45rem;border-radius:0.375rem;}",
      ".sd-syn-row--added{background:#f0fdf4;padding-left:0.45rem;padding-right:0.45rem;border-radius:0.375rem;}",
      ".sd-syn-main{display:flex;flex-wrap:wrap;align-items:baseline;gap:0.35rem;min-width:0;flex:1 1 auto;}",
      ".sd-syn-actions{display:inline-flex;align-items:center;gap:0.3rem;flex-shrink:0;}",
      ".sd-dialog{width:min(44rem,calc(100vw - 1.5rem));max-height:min(88vh,54rem);max-height:min(88dvh,54rem);padding:0;border:0;border-radius:0.875rem;overflow:hidden;box-shadow:0 20px 50px rgba(0,0,0,0.28);background:#fff;color:#111827;}",
      ".sd-dialog[open]{display:flex;flex-direction:column;}",
      ".sd-dialog>form{display:flex;flex-direction:column;flex:1 1 auto;min-height:0;overflow:hidden;}",
      ".sd-dialog::backdrop{background:rgba(17,24,39,0.5);}",
      ".sd-dialog-head{flex:none;display:flex;align-items:center;justify-content:space-between;gap:0.75rem;padding:1rem 1.25rem;border-bottom:1px solid #e5e7eb;}",
      ".sd-dialog-head h3{margin:0;font-size:1.05rem;font-weight:700;color:#111827;}",
      ".sd-dialog-close{width:2rem;height:2rem;border:0;border-radius:999px;background:transparent;font-size:1.25rem;line-height:1;color:#6b7280;cursor:pointer;}",
      ".sd-dialog-close:hover{background:#f3f4f6;color:#111827;}",
      ".sd-dialog-body{padding:1rem 1.25rem;overflow-y:auto;overscroll-behavior:contain;flex:1 1 auto;min-height:0;}",
      ".sd-dialog-foot{flex:none;display:flex;flex-wrap:wrap;align-items:center;justify-content:flex-end;gap:0.5rem;padding:0.75rem 1.25rem;border-top:1px solid #e5e7eb;background:#f9fafb;border-radius:0 0 0.875rem 0.875rem;}",
      "@media (max-width:479px){.sd-dialog-head,.sd-dialog-body,.sd-dialog-foot{padding:0.75rem 1rem;}}",
      ".sd-form-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:0.75rem 1rem;}",
      "@media (max-width:639px){.sd-form-grid{grid-template-columns:1fr;}}",
      "@media (pointer:coarse){.sd-field input,.sd-field textarea,.sd-field select{font-size:1rem;}.sd-btn-xs{min-height:2.5rem;padding:0.4rem 0.7rem;}.sd-picker-opt{min-height:2.75rem;}}",
      ".sd-field{display:flex;flex-direction:column;gap:0.25rem;font-size:0.8125rem;color:#374151;}",
      ".sd-field--wide{grid-column:1 / -1;}",
      ".sd-field label{font-weight:600;color:#374151;}",
      ".sd-field input,.sd-field textarea,.sd-field select{width:100%;box-sizing:border-box;padding:0.45rem 0.65rem;font-size:0.875rem;color:#111827;background:#fff;border:1px solid #d1d5db;border-radius:0.5rem;}",
      ".sd-field input[readonly]{background:#f3f4f6;color:#6b7280;}",
      ".sd-field small{font-size:0.75rem;color:#6b7280;}",
      ".sd-details{margin-top:0.75rem;border:1px solid #e5e7eb;border-radius:0.5rem;padding:0.55rem 0.75rem;background:#f9fafb;}",
      ".sd-details summary{cursor:pointer;font-size:0.8125rem;font-weight:600;color:#374151;user-select:none;}",
      ".sd-details[open] summary{margin-bottom:0.65rem;}",
      ".sd-check-section{margin-top:0.75rem;}",
      ".sd-check-title{font-size:0.8125rem;font-weight:600;color:#374151;margin:0 0 0.35rem;}",
      ".sd-check-list{display:flex;flex-direction:column;gap:0.35rem;max-height:10.5rem;overflow-y:auto;padding:0.5rem 0.65rem;border:1px solid #e5e7eb;border-radius:0.5rem;background:#fff;}",
      ".sd-check-item{display:flex;align-items:flex-start;gap:0.5rem;font-size:0.82rem;color:#1f2937;cursor:pointer;line-height:1.35;}",
      ".sd-check-item input[type='checkbox']{width:auto;margin:0.15rem 0 0;flex-shrink:0;}",
      ".sd-picker-results{max-height:11.5rem;overflow-y:auto;border:1px solid #d1d5db;border-radius:0.5rem;background:#fff;margin-top:0.35rem;}",
      ".sd-picker-opt{display:flex;align-items:baseline;justify-content:space-between;gap:0.5rem;width:100%;text-align:left;padding:0.45rem 0.65rem;border:0;border-bottom:1px solid #f3f4f6;background:#fff;cursor:pointer;font-size:0.84rem;color:#111827;}",
      ".sd-picker-opt:last-child{border-bottom:0;}",
      ".sd-picker-opt:hover{background:#f3f4f6;}",
      ".sd-picker-opt--selected{background:#ecfdf5;color:#065f46;font-weight:600;}",
      ".sd-picker-opt--selected:hover{background:#d1fae5;}",
      ".sd-picker-meta{font-size:0.74rem;color:#6b7280;flex-shrink:0;}",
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

  function findStagedMergeForSource(speciesId) {
    var changes = getStagedChanges();
    for (var i = 0; i < changes.length; i++) {
      if (changes[i].kind === "merge_species" && changes[i].target_id === speciesId) {
        return changes[i];
      }
    }
    return null;
  }

  function findStagedSplitsForSource(speciesId) {
    var out = [];
    var changes = getStagedChanges();
    for (var i = 0; i < changes.length; i++) {
      var ch = changes[i];
      if (ch.kind === "split_species" && ch.after && ch.after.source_species_id === speciesId) {
        out.push(ch);
      }
    }
    return out;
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

  // ---------- Taxonomy autocomplete & autofill helpers ----------
  function parseBinomial(name) {
    var parts = String(name || "").trim().split(/\s+/).filter(Boolean);
    return {
      genus: parts[0] || "",
      species: parts[1] || "",
      subspecies: parts.length >= 3 ? parts.slice(2).join(" ") : ""
    };
  }

  function composeAuthority(auth, year) {
    var a = String(auth || "").trim();
    var y = String(year || "").trim();
    if (!a && !y) return "";
    if (a && y) {
      if (a.indexOf(y) !== -1) return a;
      if (a.charAt(0) === "(" && a.charAt(a.length - 1) === ")") {
        var inner = a.slice(1, -1).trim().replace(/,\s*$/, "");
        return inner ? "(" + inner + ", " + y + ")" : y;
      }
      return a.replace(/,\s*$/, "") + ", " + y;
    }
    return a || y;
  }

  function getTaxonLookup() {
    var browserData = typeof window.getTaxonomyBrowserData === "function"
      ? (window.getTaxonomyBrowserData() || {})
      : {};
    var speciesMap = browserData.speciesMap || {};
    var subfamilies = {};
    var tribes = {};
    var subtribes = {};
    var genera = {};
    var genusLineages = {};
    var allSpecies = [];
    var seenIds = {};

    function registerTaxon(id, rec, isStaged) {
      if (!rec) return;
      var sf = String(rec.subfamily || "").trim();
      var tr = String(rec.tribe || "").trim();
      var st = String(rec.subtribe || "").trim();
      var gn = String(rec.genus || "").trim();
      var sci = String(rec.scientificName || rec.scientific_name || "").trim();
      var auth = String(rec.scientificNameAuthority || rec.scientific_name_authority || "").trim();
      if (sf) subfamilies[sf] = true;
      if (tr) tribes[tr] = true;
      if (st) subtribes[st] = true;
      if (gn) {
        genera[gn] = true;
        var key = gn.toLowerCase();
        if (!genusLineages[key]) {
          genusLineages[key] = { sf: {}, tr: {}, st: {} };
        }
        if (sf) genusLineages[key].sf[sf] = true;
        if (tr) genusLineages[key].tr[tr] = true;
        if (st) genusLineages[key].st[st] = true;
      }
      if (id && !seenIds[id]) {
        seenIds[id] = true;
        allSpecies.push({
          id: String(id),
          name: sci || String(id),
          subfamily: sf,
          tribe: tr,
          subtribe: st,
          genus: gn,
          authority: auth,
          staged: Boolean(isStaged)
        });
      }
    }

    Object.keys(speciesMap).forEach(function (sid) {
      registerTaxon(sid, speciesMap[sid], false);
    });

    getStagedChanges().forEach(function (ch) {
      if ((ch.kind === "add_species" || ch.kind === "split_species") && ch.after) {
        registerTaxon(ch.target_id, ch.after, true);
      }
    });

    var genusToLineage = {};
    Object.keys(genusLineages).forEach(function (key) {
      var sfs = Object.keys(genusLineages[key].sf);
      var trs = Object.keys(genusLineages[key].tr);
      var sts = Object.keys(genusLineages[key].st);
      genusToLineage[key] = {
        subfamily: sfs.length === 1 ? sfs[0] : "",
        tribe: trs.length === 1 ? trs[0] : "",
        subtribe: sts.length === 1 ? sts[0] : ""
      };
    });

    allSpecies.sort(function (a, b) {
      return a.name.localeCompare(b.name);
    });

    return {
      subfamilies: Object.keys(subfamilies).sort(),
      tribes: Object.keys(tribes).sort(),
      subtribes: Object.keys(subtribes).sort(),
      genera: Object.keys(genera).sort(),
      genusToLineage: genusToLineage,
      allSpecies: allSpecies
    };
  }

  function findGroupAncestors(nodes, rank, name, path) {
    if (!Array.isArray(nodes)) return null;
    for (var i = 0; i < nodes.length; i++) {
      var n = nodes[i];
      if (n.level === rank && n.name === name) {
        return path.concat([n]);
      }
      if (n.children && n.children.length) {
        var found = findGroupAncestors(n.children, rank, name, path.concat([n]));
        if (found) return found;
      }
    }
    return null;
  }

  function getCurrentContextLineage() {
    var browserData = typeof window.getTaxonomyBrowserData === "function"
      ? (window.getTaxonomyBrowserData() || {})
      : {};
    var activeId = browserData.activeSpeciesId || currentOpenSpeciesId();
    var speciesMap = browserData.speciesMap || {};
    if (activeId) {
      var live = (state.speciesCache[activeId] && state.speciesCache[activeId].species) || speciesMap[activeId];
      if (live) {
        return {
          subfamily: live.subfamily || "",
          tribe: live.tribe || "",
          subtribe: live.subtribe || "",
          genus: live.genus || "",
          label: live.scientificName || live.scientific_name || activeId
        };
      }
    }
    var shown = browserData.shownTaxon;
    if (shown && String(shown).indexOf(":") > 0) {
      var idx = String(shown).indexOf(":");
      var rank = String(shown).slice(0, idx);
      var name = String(shown).slice(idx + 1);
      var chain = findGroupAncestors(browserData.tree || [], rank, name, []);
      if (chain) {
        var out = { subfamily: "", tribe: "", subtribe: "", genus: "", label: name };
        chain.forEach(function (node) {
          if (node.level === "subfamily") out.subfamily = node.name || "";
          else if (node.level === "tribe") out.tribe = node.name || "";
          else if (node.level === "subtribe") out.subtribe = node.name || "";
          else if (node.level === "genus") out.genus = node.name || "";
        });
        return out;
      }
    }
    return null;
  }

  function renderDatalistHtml(id, values) {
    return '<datalist id="' + esc(id) + '">' +
      (values || []).map(function (v) { return '<option value="' + esc(v) + '"></option>'; }).join("") +
    '</datalist>';
  }

  function lookupSpeciesLabel(speciesId) {
    if (!speciesId) return "";
    var cached = state.speciesCache[speciesId];
    if (cached && cached.species && cached.species.scientific_name) {
      return cached.species.scientific_name;
    }
    var browserData = typeof window.getTaxonomyBrowserData === "function"
      ? (window.getTaxonomyBrowserData() || {})
      : {};
    var rec = browserData.speciesMap && browserData.speciesMap[speciesId];
    if (rec && rec.scientificName) return rec.scientificName;
    var changes = getStagedChanges();
    for (var i = 0; i < changes.length; i++) {
      var ch = changes[i];
      if ((ch.kind === "add_species" || ch.kind === "split_species") && ch.target_id === speciesId && ch.after && ch.after.scientific_name) {
        return ch.after.scientific_name;
      }
    }
    return speciesId;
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

    var chipsHtml = "";
    if (st.is_mine) {
      var notable = changes.filter(function (c) {
        return c.kind === "add_species" || c.kind === "split_species" || c.kind === "merge_species";
      });
      if (notable.length > 0) {
        chipsHtml = '<div class="sd-new-species-list" data-testid="sd-staged-new-species">' +
          notable.map(function (ch) {
            var after = ch.after || {};
            if (ch.kind === "add_species") {
              var synCount = changes.filter(function (c) { return c.kind === "add_synonym" && c.species_id === ch.target_id; }).length;
              return '<div class="sd-new-chip">' +
                '<span class="sd-pill sd-pill--new">Draft: new</span>' +
                '<i>' + esc(after.scientific_name || ch.target_id) + '</i>' +
                '<span>(ID ' + esc(ch.target_id) + (synCount ? ', ' + synCount + ' syn.' : '') + ')</span>' +
                '<button type="button" class="sd-btn-xs" data-sd-action="edit-staged-species" data-species-id="' + esc(ch.target_id) + '">Edit</button>' +
                '<button type="button" class="sd-btn-xs" data-sd-action="add-synonym" data-species-id="' + esc(ch.target_id) + '">+ Synonym</button>' +
                '<button type="button" class="sd-btn-xs sd-btn-xs--danger" data-sd-action="unstage" data-change-id="' + esc(ch.id) + '">Undo</button>' +
              '</div>';
            }
            if (ch.kind === "split_species") {
              var sBefore = ch.before || {};
              var srcName = sBefore.source_scientific_name || after.source_species_name || lookupSpeciesLabel(after.source_species_id) || after.source_species_id || "";
              return '<div class="sd-new-chip sd-new-chip--split" data-testid="sd-staged-split-chip">' +
                '<span class="sd-pill sd-pill--split">Draft: split</span>' +
                '<i>' + esc(srcName) + '</i> &rarr; <i>' + esc(after.scientific_name || ch.target_id) + '</i>' +
                '<span>(ID ' + esc(ch.target_id) + ')</span>' +
                '<button type="button" class="sd-btn-xs sd-btn-xs--danger" data-sd-action="unstage" data-change-id="' + esc(ch.id) + '">Undo</button>' +
              '</div>';
            }
            var before = ch.before || {};
            var mergeSrc = before.scientific_name || lookupSpeciesLabel(ch.target_id) || ch.target_id;
            var mergeDst = after.merge_into_scientific_name || after.merge_into_species_name || lookupSpeciesLabel(after.merge_into_species_id) || after.merge_into_species_id || "";
            return '<div class="sd-new-chip sd-new-chip--merge" data-testid="sd-staged-merge-chip">' +
              '<span class="sd-pill sd-pill--remove">Draft: merge</span>' +
              '<i>' + esc(mergeSrc) + '</i> &rarr; <i>' + esc(mergeDst) + '</i>' +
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
      '</div>' + chipsHtml;
  }

  function currentOpenSpeciesId() {
    var panel = document.getElementById("species-detail-panel");
    if (!panel || panel.classList.contains("hidden")) return null;
    var code = panel.querySelector("#accepted-id-value");
    return code ? (code.textContent || "").trim() : null;
  }

  function cacheSpeciesFromStatus(speciesId, data) {
    if (!speciesId || !data) return;
    if (data.species !== undefined || data.synonyms !== undefined) {
      state.speciesCache[speciesId] = {
        species: data.species || null,
        synonyms: data.synonyms || [],
        roi_count: data.roi_count || 0,
        rois: data.rois || [],
        fact_count: data.fact_count || 0
      };
    }
  }

  function fetchSpeciesDetails(speciesId, force) {
    if (!speciesId) return Promise.resolve();
    if (!force && state.speciesCache[speciesId]) return Promise.resolve();
    if (state.speciesFetching[speciesId]) return state.speciesFetching[speciesId];
    if (!force && state.speciesFetchFailedAt[speciesId] &&
        (Date.now() - state.speciesFetchFailedAt[speciesId]) < FETCH_RETRY_COOLDOWN_MS) {
      return Promise.resolve();
    }
    var req = apiGet(STATUS_URL + "?species_id=" + encodeURIComponent(speciesId))
      .then(function (res) {
        delete state.speciesFetching[speciesId];
        if (!res.ok || !res.data || !res.data.can_edit_species) {
          state.speciesFetchFailedAt[speciesId] = Date.now();
          return;
        }
        delete state.speciesFetchFailedAt[speciesId];
        state.status = res.data;
        cacheSpeciesFromStatus(speciesId, res.data);
        renderBar();
        decorateDetailPanel();
      })
      .catch(function () {
        delete state.speciesFetching[speciesId];
        state.speciesFetchFailedAt[speciesId] = Date.now();
      });
    state.speciesFetching[speciesId] = req;
    return req;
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
    var stagedMerge = isMine ? findStagedMergeForSource(speciesId) : null;
    var stagedSplits = isMine ? findStagedSplitsForSource(speciesId) : [];

    var wantsEditPreview = Boolean(staged && staged.diffs && staged.diffs.length > 0);
    var wantsAnyPreview = wantsEditPreview || Boolean(stagedMerge) || stagedSplits.length > 0;
    var renderKey = JSON.stringify([
      speciesId,
      blocked ? 1 : 0,
      lockedBy,
      isMine ? 1 : 0,
      staged ? { id: staged.id, u: staged.updated_at || "", d: staged.diffs || [] } : null,
      stagedMerge ? { id: stagedMerge.id, a: stagedMerge.after || {} } : null,
      stagedSplits.map(function (sp) { return { id: sp.id, t: sp.target_id, a: sp.after || {} }; })
    ]);

    var oldBar = body.querySelector("[data-sd-species-toolbar]");
    var oldPreviews = body.querySelectorAll("[data-sd-species-preview]");
    if (oldBar && oldBar.getAttribute("data-sd-render-key") === renderKey &&
        wantsAnyPreview === (oldPreviews.length > 0)) {
      return;
    }

    if (oldBar) oldBar.remove();
    oldPreviews.forEach(function (el) { el.remove(); });

    var toolbar = document.createElement("div");
    toolbar.className = "sd-inline-toolbar";
    toolbar.setAttribute("data-sd-species-toolbar", speciesId);
    toolbar.setAttribute("data-sd-render-key", renderKey);

    var metaParts = [];
    if (stagedMerge) {
      var dstName = (stagedMerge.after && (stagedMerge.after.merge_into_scientific_name || stagedMerge.after.merge_into_species_name)) ||
        lookupSpeciesLabel(stagedMerge.after && stagedMerge.after.merge_into_species_id) || "";
      metaParts.push(
        '<span class="sd-pill sd-pill--remove" data-testid="sd-species-merge-badge">Draft: merging into ' + esc(dstName) + '</span>' +
        '<button type="button" class="sd-btn-xs sd-btn-xs--danger" data-sd-action="unstage" data-change-id="' + esc(stagedMerge.id) + '">Undo merge</button>'
      );
    } else if (staged) {
      metaParts.push(
        '<span class="sd-pill sd-pill--draft" data-testid="sd-species-draft-badge">Draft: ' + (staged.diffs || []).length + ' change' + ((staged.diffs || []).length === 1 ? '' : 's') + '</span>' +
        '<button type="button" class="sd-btn-xs sd-btn-xs--danger" data-sd-action="unstage" data-change-id="' + esc(staged.id) + '">Undo draft</button>'
      );
    }
    if (stagedSplits.length > 0) {
      metaParts.push(
        '<span class="sd-pill sd-pill--split" data-testid="sd-species-split-badge">Draft: ' + stagedSplits.length + ' split' + (stagedSplits.length === 1 ? '' : 's') + '</span>'
      );
    }
    if (metaParts.length === 0) {
      metaParts.push('<span style="font-size:0.78rem;color:#6b7280;">Accepted species record</span>');
    }

    var lockTitle = blocked ? (' title="Locked by ' + esc(lockedBy) + '"') : '';
    var disableEditOrSplit = blocked || Boolean(stagedMerge);
    var disableMerge = blocked || stagedSplits.length > 0;

    toolbar.innerHTML =
      '<div class="sd-inline-meta">' + metaParts.join("") + '</div>' +
      '<div class="sd-inline-actions">' +
        '<button type="button" class="sd-btn-xs" data-sd-action="edit-species" data-species-id="' + esc(speciesId) + '" data-testid="sd-edit-species-btn"' +
          (disableEditOrSplit ? ' disabled' + (stagedMerge ? ' title="Unstage merge first"' : lockTitle) : '') + '>Edit species</button>' +
        '<button type="button" class="sd-btn-xs" data-sd-action="split-species" data-species-id="' + esc(speciesId) + '" data-testid="sd-split-species-btn"' +
          (disableEditOrSplit ? ' disabled' + (stagedMerge ? ' title="Unstage merge first"' : lockTitle) : '') + '>Split</button>' +
        '<button type="button" class="sd-btn-xs sd-btn-xs--danger" data-sd-action="merge-species" data-species-id="' + esc(speciesId) + '" data-testid="sd-merge-species-btn"' +
          (disableMerge ? ' disabled' + (stagedSplits.length ? ' title="Unstage splits first"' : lockTitle) : '') + '>Join / Merge</button>' +
      '</div>';

    body.prepend(toolbar);

    var anchor = toolbar;

    if (stagedMerge) {
      var ma = stagedMerge.after || {};
      var mergePreview = document.createElement("div");
      mergePreview.className = "sd-staged-preview sd-staged-preview--merge";
      mergePreview.setAttribute("data-sd-species-preview", speciesId);
      mergePreview.innerHTML =
        '<strong>Staged merge (not live until published):</strong>' +
        '<ul>' +
          '<li>Merge into: <i>' + esc(ma.merge_into_scientific_name || ma.merge_into_species_name || ma.merge_into_species_id || "") + '</i> (ID ' + esc(ma.merge_into_species_id || "") + ')</li>' +
          '<li>Record as synonym: ' + (ma.add_as_synonym === false ? 'No' : 'Yes') + ' &middot; Move literature facts: ' + (ma.move_facts === false ? 'No' : 'Yes') + '</li>' +
        '</ul>';
      anchor.insertAdjacentElement("afterend", mergePreview);
      anchor = mergePreview;
    }

    if (stagedSplits.length > 0) {
      var splitPreview = document.createElement("div");
      splitPreview.className = "sd-staged-preview sd-staged-preview--split";
      splitPreview.setAttribute("data-sd-species-preview", speciesId);
      splitPreview.innerHTML =
        '<strong>Staged split(s) from this species (not live until published):</strong>' +
        '<ul>' + stagedSplits.map(function (sp) {
          var sa = sp.after || {};
          var movedSyns = (sa.move_synonym_ids || []).length;
          var movedRois = (sa.move_roi_ids || []).length;
          return '<li style="display:flex;align-items:center;justify-content:space-between;gap:0.5rem;">' +
            '<span>New species <i>' + esc(sa.scientific_name || sp.target_id) + '</i> (ID ' + esc(sp.target_id) + ')' +
            (movedSyns ? ', ' + movedSyns + ' syn.' : '') +
            (movedRois ? ', ' + movedRois + ' ROI' + (movedRois === 1 ? '' : 's') : '') + '</span>' +
            '<button type="button" class="sd-btn-xs sd-btn-xs--danger" data-sd-action="unstage" data-change-id="' + esc(sp.id) + '">Undo</button>' +
          '</li>';
        }).join("") + '</ul>';
      anchor.insertAdjacentElement("afterend", splitPreview);
      anchor = splitPreview;
    }

    if (wantsEditPreview) {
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
      anchor.insertAdjacentElement("afterend", preview);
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

  function wireSpeciesAutofill(form, lookup, options) {
    options = options || {};
    var sciEl = form.querySelector('input[name="scientific_name"]');
    var sfEl = form.querySelector('input[name="subfamily"]');
    var trEl = form.querySelector('input[name="tribe"]');
    var stEl = form.querySelector('input[name="subtribe"]');
    var gnEl = form.querySelector('input[name="genus"]');
    var spEl = form.querySelector('input[name="species"]');
    var sspEl = form.querySelector('input[name="subspecies"]');
    var authEl = form.querySelector('input[name="authority"]');
    var yrEl = form.querySelector('input[name="authority_year"]');
    var sciAuthEl = form.querySelector('input[name="scientific_name_authority"]');
    var touched = {};

    function markTouched(el, key) {
      if (!el) return;
      el.addEventListener("input", function () { touched[key] = true; });
    }
    markTouched(sfEl, "subfamily");
    markTouched(trEl, "tribe");
    markTouched(stEl, "subtribe");
    markTouched(gnEl, "genus");
    markTouched(spEl, "species");
    markTouched(sspEl, "subspecies");
    markTouched(sciAuthEl, "scientific_name_authority");

    function applyGenusLookup(genusVal) {
      var key = String(genusVal || "").trim().toLowerCase();
      if (!key || !lookup || !lookup.genusToLineage) return;
      var lineage = lookup.genusToLineage[key];
      if (!lineage) return;
      if (sfEl && !touched.subfamily && lineage.subfamily) sfEl.value = lineage.subfamily;
      if (trEl && !touched.tribe && lineage.tribe) trEl.value = lineage.tribe;
      if (stEl && !touched.subtribe && lineage.subtribe) stEl.value = lineage.subtribe;
    }

    function syncFromSciName() {
      if (!sciEl) return;
      var parsed = parseBinomial(sciEl.value);
      if (gnEl && !touched.genus) gnEl.value = parsed.genus;
      if (spEl && !touched.species) spEl.value = parsed.species;
      if (sspEl && !touched.subspecies) sspEl.value = parsed.subspecies;
      if (options.autoLookupGenus !== false && parsed.genus) {
        applyGenusLookup(parsed.genus);
      }
    }

    function syncAuthority() {
      if (!sciAuthEl || touched.scientific_name_authority) return;
      sciAuthEl.value = composeAuthority(authEl ? authEl.value : "", yrEl ? yrEl.value : "");
    }

    if (sciEl) sciEl.addEventListener("input", syncFromSciName);
    if (gnEl && options.autoLookupGenus !== false) {
      gnEl.addEventListener("input", function () { applyGenusLookup(gnEl.value); });
    }
    if (authEl) authEl.addEventListener("input", syncAuthority);
    if (yrEl) yrEl.addEventListener("input", syncAuthority);

    return { syncFromSciName: syncFromSciName, syncAuthority: syncAuthority, resetTouched: function () { touched = {}; } };
  }

  function openSpeciesDialog(mode, speciesId) {
    if (mode === "edit" && speciesId && !state.speciesCache[speciesId] && !findStagedSpeciesEdit(speciesId)) {
      fetchSpeciesDetails(speciesId, true).then(function () {
        renderSpeciesDialog(mode, speciesId);
      });
      return;
    }
    renderSpeciesDialog(mode, speciesId);
  }

  function renderSpeciesDialog(mode, speciesId) {
    var dlg = ensureDialog("sd-species-dialog", mode === "add" ? "Add species" : "Edit species");
    var lookup = getTaxonLookup();
    var initial = {};
    var prefilledFrom = "";

    if (mode === "edit") {
      var staged = findStagedSpeciesEdit(speciesId);
      var live = (state.speciesCache[speciesId] && state.speciesCache[speciesId].species) || {};
      initial = staged ? Object.assign({}, live, staged.after || {}) : Object.assign({}, live);
      initial.valid_species_id = speciesId;
    } else {
      var ctx = getCurrentContextLineage();
      if (ctx && (ctx.subfamily || ctx.tribe || ctx.subtribe || ctx.genus)) {
        initial.subfamily = ctx.subfamily || "";
        initial.tribe = ctx.tribe || "";
        initial.subtribe = ctx.subtribe || "";
        initial.genus = ctx.genus || "";
        prefilledFrom = ctx.label || "";
      }
    }

    var moreOpen = mode === "edit" && Boolean(initial.subtribe || initial.subspecies || initial.original_genus);
    var title = mode === "add" ? "Add new species to draft" : "Edit species in draft";
    dlg.innerHTML =
      '<div class="sd-dialog-head">' +
        '<h3>' + esc(title) + '</h3>' +
        '<button type="button" class="sd-dialog-close hit-area" data-sd-close aria-label="Close">&times;</button>' +
      '</div>' +
      '<form id="sd-species-form" novalidate>' +
        '<div class="sd-dialog-body">' +
          '<div id="sd-species-error" class="sd-alert sd-alert--error" style="display:none;" role="alert"></div>' +
          (prefilledFrom
            ? '<div class="sd-alert sd-alert--info" data-testid="sd-prefill-note">Hierarchy prefilled from <strong>' + esc(prefilledFrom) + '</strong>. Type a scientific name below and adjust any field if needed.</div>'
            : '') +
          '<div class="sd-form-grid">' +
            '<div class="sd-field sd-field--wide">' +
              '<label for="sd-sp-sci">Scientific name *</label>' +
              '<input id="sd-sp-sci" name="scientific_name" type="text" required value="' + esc(initial.scientific_name || "") + '" placeholder="e.g. Ips typographus">' +
              '<small>Genus, species epithet, and known subfamily/tribe fill automatically as you type.</small>' +
            '</div>' +
            '<div class="sd-field">' +
              '<label for="sd-sp-subfamily">Subfamily *</label>' +
              '<input id="sd-sp-subfamily" name="subfamily" type="text" required list="sd-dl-subfamily" value="' + esc(initial.subfamily || "") + '" placeholder="e.g. Scolytinae">' +
            '</div>' +
            '<div class="sd-field">' +
              '<label for="sd-sp-tribe">Tribe</label>' +
              '<input id="sd-sp-tribe" name="tribe" type="text" list="sd-dl-tribe" value="' + esc(initial.tribe || "") + '" placeholder="Optional">' +
            '</div>' +
            '<div class="sd-field">' +
              '<label for="sd-sp-authority">Authority</label>' +
              '<input id="sd-sp-authority" name="authority" type="text" value="' + esc(initial.authority || "") + '" placeholder="e.g. Linnaeus">' +
            '</div>' +
            '<div class="sd-field">' +
              '<label for="sd-sp-year">Authority year</label>' +
              '<input id="sd-sp-year" name="authority_year" type="text" value="' + esc(initial.authority_year || "") + '" placeholder="e.g. 1758">' +
            '</div>' +
          '</div>' +
          '<details class="sd-details" data-testid="sd-species-more-fields"' + (moreOpen ? ' open' : '') + '>' +
            '<summary>More taxonomy fields (optional)</summary>' +
            '<div class="sd-form-grid">' +
              '<div class="sd-field">' +
                '<label for="sd-sp-genus">Genus</label>' +
                '<input id="sd-sp-genus" name="genus" type="text" list="sd-dl-genus" value="' + esc(initial.genus || "") + '">' +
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
                '<label for="sd-sp-subtribe">Subtribe</label>' +
                '<input id="sd-sp-subtribe" name="subtribe" type="text" list="sd-dl-subtribe" value="' + esc(initial.subtribe || "") + '">' +
              '</div>' +
              '<div class="sd-field">' +
                '<label for="sd-sp-orig-genus">Original genus</label>' +
                '<input id="sd-sp-orig-genus" name="original_genus" type="text" value="' + esc(initial.original_genus || "") + '">' +
              '</div>' +
              '<div class="sd-field">' +
                '<label for="sd-sp-id">Valid species ID</label>' +
                '<input id="sd-sp-id" name="valid_species_id" type="text" value="' + esc(initial.valid_species_id || "") + '"' +
                  (mode === "edit" ? ' readonly' : ' placeholder="Auto-generated if blank"') + '>' +
              '</div>' +
              '<div class="sd-field sd-field--wide">' +
                '<label for="sd-sp-sci-auth">Formatted authority</label>' +
                '<input id="sd-sp-sci-auth" name="scientific_name_authority" type="text" value="' + esc(initial.scientific_name_authority || "") + '" placeholder="Auto-filled from authority and year">' +
              '</div>' +
            '</div>' +
          '</details>' +
          renderDatalistHtml("sd-dl-subfamily", lookup.subfamilies) +
          renderDatalistHtml("sd-dl-tribe", lookup.tribes) +
          renderDatalistHtml("sd-dl-subtribe", lookup.subtribes) +
          renderDatalistHtml("sd-dl-genus", lookup.genera) +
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
    wireSpeciesAutofill(form, lookup, { autoLookupGenus: mode === "add" });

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
    var sciInput = dlg.querySelector("#sd-sp-sci");
    if (sciInput && mode === "add" && !window.matchMedia("(pointer: coarse)").matches) sciInput.focus();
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

    var spLabel = lookupSpeciesLabel(speciesId);
    var title = mode === "add" ? "Add synonym to draft" : "Edit synonym in draft";
    dlg.innerHTML =
      '<div class="sd-dialog-head">' +
        '<h3>' + esc(title) + '</h3>' +
        '<button type="button" class="sd-dialog-close hit-area" data-sd-close aria-label="Close">&times;</button>' +
      '</div>' +
      '<form id="sd-synonym-form" novalidate>' +
        '<div class="sd-dialog-body">' +
          '<div class="sd-alert sd-alert--info">Target accepted species: <i>' + esc(spLabel) + '</i> (<code>' + esc(speciesId) + '</code>)</div>' +
          '<div id="sd-synonym-error" class="sd-alert sd-alert--error" style="display:none;" role="alert"></div>' +
          '<div class="sd-form-grid">' +
            '<div class="sd-field sd-field--wide">' +
              '<label for="sd-syn-name">Described scientific name *</label>' +
              '<input id="sd-syn-name" name="described_scientific_name" type="text" required value="' + esc(initial.described_scientific_name || "") + '" placeholder="e.g. Bostrichus typographus">' +
              '<small>Genus and species epithet fill automatically from the name.</small>' +
            '</div>' +
            '<div class="sd-field">' +
              '<label for="sd-syn-authority">Authority</label>' +
              '<input id="sd-syn-authority" name="authority" type="text" value="' + esc(initial.authority || "") + '" placeholder="e.g. Linnaeus">' +
            '</div>' +
            '<div class="sd-field">' +
              '<label for="sd-syn-year">Year</label>' +
              '<input id="sd-syn-year" name="year" type="text" value="' + esc(initial.year || "") + '" placeholder="e.g. 1758">' +
            '</div>' +
          '</div>' +
          '<details class="sd-details" data-testid="sd-synonym-more-fields">' +
            '<summary>More details (optional)</summary>' +
            '<div class="sd-form-grid">' +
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
                '<label for="sd-syn-id">Name ID</label>' +
                '<input id="sd-syn-id" name="name_id" type="text" value="' + esc(initial.name_id || "") + '"' +
                  (mode === "edit" ? ' readonly' : ' placeholder="Auto-generated if blank"') + '>' +
              '</div>' +
              '<div class="sd-field sd-field--wide">' +
                '<label for="sd-syn-auth-full">Described name authority</label>' +
                '<input id="sd-syn-auth-full" name="described_scientific_name_authority" type="text" value="' + esc(initial.described_scientific_name_authority || "") + '" placeholder="Auto-filled from authority and year">' +
              '</div>' +
            '</div>' +
          '</details>' +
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

    var nameEl = form.querySelector("#sd-syn-name");
    var gnEl = form.querySelector("#sd-syn-genus");
    var spEl = form.querySelector("#sd-syn-species");
    var sspEl = form.querySelector("#sd-syn-subspecies");
    var authEl = form.querySelector("#sd-syn-authority");
    var yrEl = form.querySelector("#sd-syn-year");
    var fullAuthEl = form.querySelector("#sd-syn-auth-full");
    var synTouched = {};
    [
      [gnEl, "genus"],
      [spEl, "species"],
      [sspEl, "subspecies"],
      [fullAuthEl, "full"]
    ].forEach(function (pair) {
      if (pair[0]) pair[0].addEventListener("input", function () { synTouched[pair[1]] = true; });
    });
    if (nameEl) {
      nameEl.addEventListener("input", function () {
        var parsed = parseBinomial(nameEl.value);
        if (gnEl && !synTouched.genus) gnEl.value = parsed.genus;
        if (spEl && !synTouched.species) spEl.value = parsed.species;
        if (sspEl && !synTouched.subspecies) sspEl.value = parsed.subspecies;
      });
    }
    function syncSynAuth() {
      if (fullAuthEl && !synTouched.full) {
        fullAuthEl.value = composeAuthority(authEl ? authEl.value : "", yrEl ? yrEl.value : "");
      }
    }
    if (authEl) authEl.addEventListener("input", syncSynAuth);
    if (yrEl) yrEl.addEventListener("input", syncSynAuth);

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
    if (nameEl && mode === "add" && !window.matchMedia("(pointer: coarse)").matches) nameEl.focus();
  }

  // ---------- Split Species dialog ----------
  function openSplitDialog(speciesId) {
    if (!speciesId) return;
    if (!state.speciesCache[speciesId] || state.speciesCache[speciesId].rois === undefined) {
      fetchSpeciesDetails(speciesId, true).then(function () {
        renderSplitDialog(speciesId);
      });
      return;
    }
    renderSplitDialog(speciesId);
  }

  function renderSplitDialog(speciesId) {
    var dlg = ensureDialog("sd-split-dialog", "Split species");
    var cached = state.speciesCache[speciesId] || {};
    var src = cached.species || {};
    var liveSynonyms = cached.synonyms || [];
    var rois = cached.rois || [];
    var roiCount = cached.roi_count || 0;
    var lookup = getTaxonLookup();

    // Exclude synonyms already staged to move in another split
    var claimedSynIds = {};
    getStagedChanges().forEach(function (ch) {
      if (ch.kind === "split_species" && ch.after) {
        (ch.after.move_synonym_ids || []).forEach(function (id) { claimedSynIds[String(id)] = true; });
        if (ch.after.promote_synonym_id) claimedSynIds[String(ch.after.promote_synonym_id)] = true;
      }
    });
    var availableSyns = liveSynonyms.filter(function (s) { return !claimedSynIds[String(s.name_id)]; });

    var promoteHtml = "";
    if (availableSyns.length > 0) {
      promoteHtml =
        '<div class="sd-field sd-field--wide">' +
          '<label for="sd-split-promote">Start from an existing synonym (optional)</label>' +
          '<select id="sd-split-promote" name="promote_synonym_id" data-testid="sd-split-promote">' +
            '<option value="">Enter a new scientific name below</option>' +
            availableSyns.map(function (syn) {
              var tail = formatSynonymAuthority(syn);
              return '<option value="' + esc(syn.name_id) + '">' +
                esc(syn.described_scientific_name || syn.name_id) + (tail ? ' (' + esc(tail) + ')' : '') +
              '</option>';
            }).join("") +
          '</select>' +
          '<small>Pick a synonym to reinstate it as a valid species and prefill its name and authority.</small>' +
        '</div>';
    }

    var synsCheckHtml = "";
    if (availableSyns.length > 0) {
      synsCheckHtml =
        '<div class="sd-check-section">' +
          '<div class="sd-check-title">Move synonyms to the new species (optional)</div>' +
          '<div class="sd-check-list" data-testid="sd-split-synonyms">' +
            availableSyns.map(function (syn) {
              var tail = formatSynonymAuthority(syn);
              return '<label class="sd-check-item">' +
                '<input type="checkbox" name="move_synonym_ids" value="' + esc(syn.name_id) + '">' +
                '<span><i>' + esc(syn.described_scientific_name || syn.name_id) + '</i>' +
                (tail ? ' <span style="color:#6b7280;">' + esc(tail) + '</span>' : '') + '</span>' +
              '</label>';
            }).join("") +
          '</div>' +
        '</div>';
    }

    var roisCheckHtml = "";
    if (roiCount > 0 && rois.length > 0) {
      roisCheckHtml =
        '<details class="sd-details" data-testid="sd-split-rois">' +
          '<summary>Reassign specimen ROIs to the new species (optional, ' + esc(roiCount) + ' on source)</summary>' +
          '<div class="sd-check-list">' +
            rois.map(function (r) {
              var meta = [r.specimen_id, r.aspect].filter(Boolean).map(esc).join(" &middot; ");
              return '<label class="sd-check-item">' +
                '<input type="checkbox" name="move_roi_ids" value="' + esc(r.id) + '">' +
                '<span><code>' + esc(r.alias_id) + '</code>' + (meta ? ' <span style="color:#6b7280;">' + meta + '</span>' : '') + '</span>' +
              '</label>';
            }).join("") +
          '</div>' +
          (roiCount > rois.length
            ? '<p style="font-size:0.75rem;color:#6b7280;margin:0.4rem 0 0;">Showing first ' + esc(rois.length) + ' of ' + esc(roiCount) + ' ROIs. Remaining ROIs can be reassigned later in Multi-validate.</p>'
            : '') +
        '</details>';
    }

    dlg.innerHTML =
      '<div class="sd-dialog-head">' +
        '<h3>Split species into a new species</h3>' +
        '<button type="button" class="sd-dialog-close hit-area" data-sd-close aria-label="Close">&times;</button>' +
      '</div>' +
      '<form id="sd-split-form" novalidate>' +
        '<div class="sd-dialog-body">' +
          '<div class="sd-alert sd-alert--info">Splitting from <i>' + esc(src.scientific_name || speciesId) + '</i> (<code>' + esc(speciesId) + '</code>). Subfamily, tribe, and genus are inherited automatically.</div>' +
          '<div id="sd-split-error" class="sd-alert sd-alert--error" style="display:none;" role="alert"></div>' +
          '<div class="sd-form-grid">' +
            promoteHtml +
            '<div class="sd-field sd-field--wide">' +
              '<label for="sd-split-sci">New species scientific name *</label>' +
              '<input id="sd-split-sci" name="scientific_name" type="text" required value="" placeholder="e.g. ' + esc((src.genus || "Ips") + " novus") + '">' +
            '</div>' +
            '<div class="sd-field">' +
              '<label for="sd-split-auth">Authority</label>' +
              '<input id="sd-split-auth" name="authority" type="text" value="" placeholder="Optional">' +
            '</div>' +
            '<div class="sd-field">' +
              '<label for="sd-split-year">Authority year</label>' +
              '<input id="sd-split-year" name="authority_year" type="text" value="" placeholder="Optional">' +
            '</div>' +
          '</div>' +
          synsCheckHtml +
          roisCheckHtml +
          '<details class="sd-details" data-testid="sd-split-more-fields">' +
            '<summary>Taxonomy placement &amp; ID (inherited from source)</summary>' +
            '<div class="sd-form-grid">' +
              '<div class="sd-field">' +
                '<label for="sd-split-subfamily">Subfamily *</label>' +
                '<input id="sd-split-subfamily" name="subfamily" type="text" list="sd-dl-split-subfamily" value="' + esc(src.subfamily || "") + '">' +
              '</div>' +
              '<div class="sd-field">' +
                '<label for="sd-split-tribe">Tribe</label>' +
                '<input id="sd-split-tribe" name="tribe" type="text" list="sd-dl-split-tribe" value="' + esc(src.tribe || "") + '">' +
              '</div>' +
              '<div class="sd-field">' +
                '<label for="sd-split-subtribe">Subtribe</label>' +
                '<input id="sd-split-subtribe" name="subtribe" type="text" list="sd-dl-split-subtribe" value="' + esc(src.subtribe || "") + '">' +
              '</div>' +
              '<div class="sd-field">' +
                '<label for="sd-split-genus">Genus</label>' +
                '<input id="sd-split-genus" name="genus" type="text" list="sd-dl-split-genus" value="' + esc(src.genus || "") + '">' +
              '</div>' +
              '<div class="sd-field">' +
                '<label for="sd-split-species">Species epithet</label>' +
                '<input id="sd-split-species" name="species" type="text" value="">' +
              '</div>' +
              '<div class="sd-field">' +
                '<label for="sd-split-subspecies">Subspecies</label>' +
                '<input id="sd-split-subspecies" name="subspecies" type="text" value="">' +
              '</div>' +
              '<div class="sd-field">' +
                '<label for="sd-split-orig-genus">Original genus</label>' +
                '<input id="sd-split-orig-genus" name="original_genus" type="text" value="">' +
              '</div>' +
              '<div class="sd-field">' +
                '<label for="sd-split-new-id">New species ID</label>' +
                '<input id="sd-split-new-id" name="new_valid_species_id" type="text" value="" placeholder="Auto-generated if blank">' +
              '</div>' +
              '<div class="sd-field sd-field--wide">' +
                '<label for="sd-split-sci-auth">Formatted authority</label>' +
                '<input id="sd-split-sci-auth" name="scientific_name_authority" type="text" value="" placeholder="Auto-filled from authority and year">' +
              '</div>' +
            '</div>' +
          '</details>' +
          renderDatalistHtml("sd-dl-split-subfamily", lookup.subfamilies) +
          renderDatalistHtml("sd-dl-split-tribe", lookup.tribes) +
          renderDatalistHtml("sd-dl-split-subtribe", lookup.subtribes) +
          renderDatalistHtml("sd-dl-split-genus", lookup.genera) +
        '</div>' +
        '<div class="sd-dialog-foot">' +
          '<button type="button" class="btn-secondary sd-btn-sm" data-sd-close>Cancel</button>' +
          '<button type="submit" class="btn-primary sd-btn-sm" data-testid="sd-split-submit">Stage split</button>' +
        '</div>' +
      '</form>';

    dlg.querySelectorAll("[data-sd-close]").forEach(function (btn) {
      btn.addEventListener("click", function () { dlg.close(); });
    });

    var form = dlg.querySelector("#sd-split-form");
    var errEl = dlg.querySelector("#sd-split-error");
    var submitBtn = dlg.querySelector('[data-testid="sd-split-submit"]');
    var autofill = wireSpeciesAutofill(form, lookup, { autoLookupGenus: false });

    var promoteSel = form.querySelector("#sd-split-promote");
    if (promoteSel) {
      promoteSel.addEventListener("change", function () {
        var synId = promoteSel.value;
        if (!synId) return;
        var chosen = null;
        for (var i = 0; i < availableSyns.length; i++) {
          if (String(availableSyns[i].name_id) === synId) { chosen = availableSyns[i]; break; }
        }
        if (!chosen) return;
        autofill.resetTouched();
        var sciEl = form.querySelector("#sd-split-sci");
        var authEl = form.querySelector("#sd-split-auth");
        var yrEl = form.querySelector("#sd-split-year");
        var sciAuthEl = form.querySelector("#sd-split-sci-auth");
        var origEl = form.querySelector("#sd-split-orig-genus");
        var name = chosen.described_scientific_name || [chosen.genus, chosen.species].filter(Boolean).join(" ");
        if (sciEl) sciEl.value = name;
        if (authEl) authEl.value = chosen.authority || "";
        if (yrEl) yrEl.value = chosen.year || "";
        if (origEl && chosen.genus) origEl.value = chosen.genus;
        autofill.syncFromSciName();
        if (sciAuthEl) sciAuthEl.value = chosen.described_scientific_name_authority || composeAuthority(chosen.authority, chosen.year);
        form.querySelectorAll('input[name="move_synonym_ids"]').forEach(function (cb) {
          if (cb.value === synId) cb.checked = true;
        });
      });
    }

    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      errEl.style.display = "none";
      var fields = {};
      [
        "scientific_name", "scientific_name_authority", "subfamily", "tribe", "subtribe",
        "genus", "species", "subspecies", "authority", "authority_year", "original_genus"
      ].forEach(function (k) {
        var el = form.querySelector('[name="' + k + '"]');
        if (el) fields[k] = String(el.value || "").trim();
      });
      var moveSynIds = [];
      form.querySelectorAll('input[name="move_synonym_ids"]:checked').forEach(function (el) {
        moveSynIds.push(el.value);
      });
      var moveRoiIds = [];
      form.querySelectorAll('input[name="move_roi_ids"]:checked').forEach(function (el) {
        moveRoiIds.push(String(el.value));
      });
      var newIdEl = form.querySelector("#sd-split-new-id");
      var payload = {
        kind: "split_species",
        target_id: speciesId,
        fields: fields,
        new_valid_species_id: newIdEl ? String(newIdEl.value || "").trim() : "",
        promote_synonym_id: promoteSel ? promoteSel.value : "",
        move_synonym_ids: moveSynIds,
        move_roi_ids: moveRoiIds
      };
      submitBtn.disabled = true;
      apiPost(STAGE_URL, payload).then(function (res) {
        submitBtn.disabled = false;
        if (!res.ok || !res.data || !res.data.ok) {
          errEl.textContent = (res.data && res.data.error) || "Could not stage species split.";
          errEl.style.display = "";
          return;
        }
        applyStatusUpdate(res.data.status, speciesId);
        dlg.close();
      }).catch(function () {
        submitBtn.disabled = false;
        errEl.textContent = "Network error while staging species split.";
        errEl.style.display = "";
      });
    });

    if (!dlg.open) dlg.showModal();
    var sciFocus = dlg.querySelector("#sd-split-sci");
    if (sciFocus && !window.matchMedia("(pointer: coarse)").matches) sciFocus.focus();
  }

  // ---------- Join / Merge Species dialog ----------
  function openMergeDialog(speciesId) {
    if (!speciesId) return;
    if (!state.speciesCache[speciesId] || state.speciesCache[speciesId].fact_count === undefined) {
      fetchSpeciesDetails(speciesId, true).then(function () {
        renderMergeDialog(speciesId);
      });
      return;
    }
    renderMergeDialog(speciesId);
  }

  function renderMergeDialog(speciesId) {
    var dlg = ensureDialog("sd-merge-dialog", "Join or merge species");
    var cached = state.speciesCache[speciesId] || {};
    var src = cached.species || {};
    var srcName = src.scientific_name || lookupSpeciesLabel(speciesId) || speciesId;
    var synCount = (cached.synonyms || []).length;
    var roiCount = cached.roi_count || 0;
    var factCount = cached.fact_count || 0;
    var lookup = getTaxonLookup();

    var mergeSources = {};
    getStagedChanges().forEach(function (ch) {
      if (ch.kind === "merge_species") mergeSources[String(ch.target_id)] = true;
    });
    var candidates = lookup.allSpecies.filter(function (sp) {
      return sp.id !== String(speciesId) && !mergeSources[sp.id];
    });

    var existingMerge = findStagedMergeForSource(speciesId);
    var selectedId = (existingMerge && existingMerge.after && existingMerge.after.merge_into_species_id) || "";
    var addAsSynDefault = existingMerge && existingMerge.after ? (existingMerge.after.add_as_synonym !== false) : true;
    var moveFactsDefault = existingMerge && existingMerge.after ? (existingMerge.after.move_facts !== false) : true;

    dlg.innerHTML =
      '<div class="sd-dialog-head">' +
        '<h3>Join / merge species</h3>' +
        '<button type="button" class="sd-dialog-close hit-area" data-sd-close aria-label="Close">&times;</button>' +
      '</div>' +
      '<form id="sd-merge-form" novalidate>' +
        '<div class="sd-dialog-body">' +
          '<div class="sd-alert sd-alert--warn">' +
            '<strong>Merging <i>' + esc(srcName) + '</i> (<code>' + esc(speciesId) + '</code>):</strong> ' +
            'this species will be merged into the target species you select below and removed as a separate accepted species when published.<br>' +
            '<span style="font-size:0.78rem;">Records on this species: <strong>' + esc(roiCount) + '</strong> specimen ROI' + (roiCount === 1 ? '' : 's') +
            ' &middot; <strong>' + esc(synCount) + '</strong> synonym' + (synCount === 1 ? '' : 's') +
            ' &middot; <strong>' + esc(factCount) + '</strong> literature fact' + (factCount === 1 ? '' : 's') + '.</span>' +
          '</div>' +
          '<div id="sd-merge-error" class="sd-alert sd-alert--error" style="display:none;" role="alert"></div>' +
          '<div class="sd-field">' +
            '<label for="sd-merge-search">Target species to keep *</label>' +
            '<input id="sd-merge-search" type="search" autocomplete="off" data-testid="sd-merge-search" placeholder="Search by species name, genus, or ID...">' +
            '<input id="sd-merge-target-id" name="merge_into_species_id" type="hidden" value="' + esc(selectedId) + '">' +
            '<div id="sd-merge-selected" data-testid="sd-merge-selected" style="font-size:0.8rem;color:#065f46;min-height:1.2rem;"></div>' +
            '<div id="sd-merge-results" class="sd-picker-results" role="listbox" aria-label="Target species matches"></div>' +
          '</div>' +
          '<div class="sd-check-section">' +
            '<div class="sd-check-list">' +
              '<label class="sd-check-item">' +
                '<input type="checkbox" name="add_as_synonym"' + (addAsSynDefault ? ' checked' : '') + '>' +
                '<span>Record <i>' + esc(srcName) + '</i> as a synonym of the target species</span>' +
              '</label>' +
              '<label class="sd-check-item">' +
                '<input type="checkbox" name="move_facts"' + (moveFactsDefault ? ' checked' : '') + '>' +
                '<span>Move literature facts and descriptions to the target species (duplicate facts merge cleanly)</span>' +
              '</label>' +
            '</div>' +
            '<p style="font-size:0.75rem;color:#6b7280;margin:0.4rem 0 0;">All specimen ROIs and existing synonyms always transfer to the target species so no records are orphaned.</p>' +
          '</div>' +
        '</div>' +
        '<div class="sd-dialog-foot">' +
          '<button type="button" class="btn-secondary sd-btn-sm" data-sd-close>Cancel</button>' +
          '<button type="submit" class="btn-primary sd-btn-sm" data-testid="sd-merge-submit">Stage merge</button>' +
        '</div>' +
      '</form>';

    dlg.querySelectorAll("[data-sd-close]").forEach(function (btn) {
      btn.addEventListener("click", function () { dlg.close(); });
    });

    var form = dlg.querySelector("#sd-merge-form");
    var errEl = dlg.querySelector("#sd-merge-error");
    var submitBtn = dlg.querySelector('[data-testid="sd-merge-submit"]');
    var searchEl = dlg.querySelector("#sd-merge-search");
    var hiddenEl = dlg.querySelector("#sd-merge-target-id");
    var selectedEl = dlg.querySelector("#sd-merge-selected");
    var resultsEl = dlg.querySelector("#sd-merge-results");

    function updateSelectedLabel() {
      var sid = hiddenEl.value;
      if (!sid) {
        selectedEl.textContent = "Select a target species from the list below.";
        selectedEl.style.color = "#6b7280";
        return;
      }
      var found = null;
      for (var i = 0; i < candidates.length; i++) {
        if (candidates[i].id === sid) { found = candidates[i]; break; }
      }
      var label = found ? found.name : lookupSpeciesLabel(sid);
      selectedEl.style.color = "#065f46";
      selectedEl.innerHTML = 'Selected target: <i>' + esc(label) + '</i> (ID <code>' + esc(sid) + '</code>)';
    }

    function renderCandidates(query) {
      var q = String(query || "").trim().toLowerCase();
      var sameGenus = String(src.genus || "").toLowerCase();
      var matches = candidates.filter(function (sp) {
        if (!q) return true;
        return sp.name.toLowerCase().indexOf(q) !== -1 ||
          sp.id.toLowerCase().indexOf(q) !== -1 ||
          sp.genus.toLowerCase().indexOf(q) !== -1;
      });
      if (!q && sameGenus) {
        matches.sort(function (a, b) {
          var ag = a.genus.toLowerCase() === sameGenus ? 0 : 1;
          var bg = b.genus.toLowerCase() === sameGenus ? 0 : 1;
          if (ag !== bg) return ag - bg;
          return a.name.localeCompare(b.name);
        });
      }
      var slice = matches.slice(0, 40);
      if (slice.length === 0) {
        resultsEl.innerHTML = '<div style="padding:0.55rem 0.65rem;font-size:0.82rem;color:#6b7280;font-style:italic;">No matching species found.</div>';
        return;
      }
      resultsEl.innerHTML = slice.map(function (sp) {
        var isSel = sp.id === hiddenEl.value;
        var meta = [sp.subfamily, "ID " + sp.id].filter(Boolean).map(esc).join(" &middot; ");
        return '<button type="button" role="option" aria-selected="' + (isSel ? 'true' : 'false') + '" class="sd-picker-opt' + (isSel ? ' sd-picker-opt--selected' : '') + '" data-sd-pick-target="' + esc(sp.id) + '">' +
          '<span><i>' + esc(sp.name) + '</i>' + (sp.staged ? ' <span class="sd-pill sd-pill--new">staged</span>' : '') + '</span>' +
          '<span class="sd-picker-meta">' + meta + '</span>' +
        '</button>';
      }).join("");
      if (matches.length > slice.length) {
        resultsEl.innerHTML += '<div style="padding:0.35rem 0.65rem;font-size:0.75rem;color:#6b7280;background:#f9fafb;">Showing first ' + slice.length + ' of ' + matches.length + ' matches. Type more to narrow down.</div>';
      }
    }

    resultsEl.addEventListener("click", function (ev) {
      var opt = ev.target.closest("[data-sd-pick-target]");
      if (!opt) return;
      hiddenEl.value = opt.getAttribute("data-sd-pick-target") || "";
      updateSelectedLabel();
      renderCandidates(searchEl.value);
    });

    searchEl.addEventListener("input", function () {
      renderCandidates(searchEl.value);
    });

    updateSelectedLabel();
    renderCandidates("");

    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      errEl.style.display = "none";
      var destId = String(hiddenEl.value || "").trim();
      if (!destId) {
        errEl.textContent = "Please choose a target species to keep.";
        errEl.style.display = "";
        searchEl.focus();
        return;
      }
      var addSynEl = form.querySelector('input[name="add_as_synonym"]');
      var moveFactsEl = form.querySelector('input[name="move_facts"]');
      var payload = {
        kind: "merge_species",
        target_id: speciesId,
        merge_into_species_id: destId,
        add_as_synonym: addSynEl ? addSynEl.checked : true,
        move_facts: moveFactsEl ? moveFactsEl.checked : true
      };
      submitBtn.disabled = true;
      apiPost(STAGE_URL, payload).then(function (res) {
        submitBtn.disabled = false;
        if (!res.ok || !res.data || !res.data.ok) {
          errEl.textContent = (res.data && res.data.error) || "Could not stage species merge.";
          errEl.style.display = "";
          return;
        }
        applyStatusUpdate(res.data.status, speciesId);
        dlg.close();
      }).catch(function () {
        submitBtn.disabled = false;
        errEl.textContent = "Network error while staging species merge.";
        errEl.style.display = "";
      });
    });

    if (!dlg.open) dlg.showModal();
    if (!window.matchMedia("(pointer: coarse)").matches) searchEl.focus();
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
          var pillClass = "sd-pill sd-pill--draft";
          if (item.kind === "add_species" || item.kind === "add_synonym") {
            pillClass = "sd-pill sd-pill--new";
          } else if (item.kind === "split_species") {
            pillClass = "sd-pill sd-pill--split";
          } else if (item.kind === "delete_synonym" || item.kind === "merge_species") {
            pillClass = "sd-pill sd-pill--remove";
          }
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
        '<button type="button" class="sd-dialog-close hit-area" data-sd-close aria-label="Close">&times;</button>' +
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
        '<button type="button" class="sd-dialog-close hit-area" data-sd-close aria-label="Close">&times;</button>' +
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
    cacheSpeciesFromStatus(speciesId, newStatus);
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
    } else if (action === "split-species") {
      openSplitDialog(btn.getAttribute("data-species-id") || "");
    } else if (action === "merge-species") {
      openMergeDialog(btn.getAttribute("data-species-id") || "");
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
      cacheSpeciesFromStatus(openId, res.data);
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
