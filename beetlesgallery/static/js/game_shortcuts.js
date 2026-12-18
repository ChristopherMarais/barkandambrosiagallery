/* Shared `?` shortcut controller opening each game's Info / How to play modal across all 4 game shells. */
(function () {
  "use strict";

  var MODAL_IDS = [
    "help-sheet",
    "og-info-dialog",
    "mg-info-dialog",
    "fg-info-dialog",
    "game-shortcuts-dialog",
  ];

  function isTyping(target) {
    if (!target) return false;
    if (target.isContentEditable) return true;
    var tag = target.tagName || "";
    if (tag === "TEXTAREA" || tag === "SELECT") return true;
    if (tag === "INPUT") {
      var type = (target.type || "text").toLowerCase();
      return type !== "radio" && type !== "checkbox" && type !== "button" && type !== "submit";
    }
    return false;
  }

  function isDialogElement(el) {
    return Boolean(el && String(el.tagName || "").toUpperCase() === "DIALOG");
  }

  function isModalOpen(el) {
    if (!el) return false;
    if (isDialogElement(el)) return Boolean(el.open);
    return !el.classList.contains("hidden");
  }

  function closeOverlaysBeforeOpen() {
    try {
      if (typeof CustomEvent === "function") {
        document.dispatchEvent(new CustomEvent("game:close-overlays"));
      }
    } catch (_err) {
      /* ignore in minimal test DOMs */
    }
  }

  function openModal(el) {
    if (!el || isModalOpen(el)) return;
    closeOverlaysBeforeOpen();
    if (isDialogElement(el)) {
      if (typeof el.showModal === "function") {
        el.showModal();
      } else {
        el.setAttribute("open", "");
        el.open = true;
      }
    } else {
      el.classList.remove("hidden");
      el.classList.add("flex");
    }
  }

  function closeModal(el) {
    if (!el || !isModalOpen(el)) return;
    if (isDialogElement(el)) {
      if (typeof el.close === "function") {
        el.close();
      } else {
        el.removeAttribute("open");
        el.open = false;
      }
    } else {
      el.classList.add("hidden");
      el.classList.remove("flex");
    }
  }

  function findModal() {
    for (var i = 0; i < MODAL_IDS.length; i += 1) {
      var el = document.getElementById(MODAL_IDS[i]);
      if (el) return el;
    }
    return null;
  }

  function init() {
    var modal = findModal();
    if (!modal) return;

    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && isModalOpen(modal)) {
        if (!isDialogElement(modal) && document.querySelector("dialog[open]")) {
          return;
        }
        event.preventDefault();
        event.stopImmediatePropagation();
        closeModal(modal);
        return;
      }
      if (event.ctrlKey || event.metaKey || event.altKey || event.defaultPrevented) {
        return;
      }
      if (isTyping(event.target)) {
        return;
      }
      if (event.key !== "?") {
        return;
      }
      var modePicker = document.getElementById("game-mode-picker");
      if (modePicker && modePicker.open) {
        return;
      }
      if (isModalOpen(modal)) {
        if (!isDialogElement(modal) && document.querySelector("dialog[open]")) {
          return;
        }
        event.preventDefault();
        if (!event.repeat) closeModal(modal);
        return;
      }
      var otherOpen = document.querySelector("dialog[open]");
      if (otherOpen) {
        return;
      }
      var classicLightbox = document.getElementById("lightbox");
      if (classicLightbox && !classicLightbox.classList.contains("hidden")) {
        return;
      }
      var focusSheet = document.getElementById("focus-sheet");
      if (focusSheet && !focusSheet.classList.contains("hidden")) {
        return;
      }
      var previousSheet = document.getElementById("previous");
      if (previousSheet && !previousSheet.classList.contains("hidden")) {
        return;
      }
      event.preventDefault();
      if (!event.repeat) openModal(modal);
    }, true);

    window.GameShortcutsModal = {
      open: function () { openModal(modal); },
      close: function () { closeModal(modal); },
      isOpen: function () { return isModalOpen(modal); },
    };
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
