(function () {
  "use strict";
  if (window.__bagModeModalsInit) return;
  window.__bagModeModalsInit = true;

  document.addEventListener("click", function (event) {
    var opener = event.target.closest("[data-mode-modal-open]");
    if (opener) {
      var id = opener.getAttribute("data-mode-modal-open");
      var dlg = id ? document.getElementById(id) : null;
      if (dlg && typeof dlg.showModal === "function" && !dlg.open) {
        dlg.showModal();
      }
      return;
    }
    var closer = event.target.closest("[data-mode-modal-close]");
    if (closer) {
      var parentDlg = closer.closest("dialog");
      if (parentDlg && parentDlg.open) {
        parentDlg.close();
      }
      return;
    }
    if (event.target && event.target.matches && event.target.matches("dialog.mode-summary-dialog[open]")) {
      event.target.close();
    }
  });
})();
