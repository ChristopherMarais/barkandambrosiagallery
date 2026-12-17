/* Shared `?` Keyboard shortcuts dialog controller across game_play, orient_game, morph_game, and fact_game. */
(function () {
  "use strict";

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

  function openDialog(dlg) {
    if (!dlg) return;
    if (typeof dlg.showModal === "function") {
      if (!dlg.open) dlg.showModal();
    } else {
      dlg.setAttribute("open", "");
    }
  }

  function closeDialog(dlg) {
    if (!dlg) return;
    if (typeof dlg.close === "function") {
      if (dlg.open) dlg.close();
    } else {
      dlg.removeAttribute("open");
    }
  }

  function init() {
    var dlg = document.getElementById("game-shortcuts-dialog");
    if (!dlg) return;

    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && dlg.open) {
        event.preventDefault();
        event.stopImmediatePropagation();
        closeDialog(dlg);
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
      if (dlg.open) {
        event.preventDefault();
        if (!event.repeat) closeDialog(dlg);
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
      event.preventDefault();
      if (!event.repeat) openDialog(dlg);
    }, true);

    window.GameShortcutsModal = {
      open: function () { openDialog(dlg); },
      close: function () { closeDialog(dlg); },
      isOpen: function () { return Boolean(dlg.open); },
    };
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
