// Small image first, then the full one (#607). An <img data-full-src="..."> starts with its thumbnail, sized by the
// page to the photo's own shape so nothing moves; once visible (or near the viewport), the full photo loads in the
// background (at most MAX_CONCURRENT at a time) and replaces it once decoded, so photos sharpen smoothly without
// flooding the network on large grids. Hidden images wait until revealed and window.progressiveImages(root) runs again.
(function () {
  const MAX_CONCURRENT = 4;
  const observed = new WeakSet();
  const queue = [];
  let active = 0;

  // Only a web address on http(s) is ever loaded (never javascript: or data:), resolved against the page
  function safeUrl(value) {
    try {
      const u = new URL(value, window.location.href);
      return u.protocol === "https:" || u.protocol === "http:" ? u.href : null;
    } catch (e) {
      return null;
    }
  }

  function isHidden(img) {
    return Boolean(img.hidden || (img.closest && img.closest("[hidden]")));
  }

  function upgrade(img) {
    const url = safeUrl(img.getAttribute("data-full-src") || "");
    img.removeAttribute("data-full-src");
    if (!url) {
      pump();
      return;
    }
    active++;
    let finished = false;
    const finish = () => {
      if (finished) return;
      finished = true;
      active--;
      pump();
    };
    const full = new Image();
    full.decoding = "async";
    full.onerror = finish;
    full.src = url;
    const swap = () => {
      if (img.isConnected) {
        img.src = url;
        img.removeAttribute("data-thumb");
      }
      finish();
    };
    (full.decode ? full.decode() : Promise.reject()).then(swap, () => {
      if (full.complete) {
        if (full.naturalWidth) swap();
        else finish();
      } else {
        full.onload = swap;
      }
    });
  }

  function pump() {
    while (active < MAX_CONCURRENT && queue.length) {
      const img = queue.shift();
      if (!img.isConnected) {
        observed.delete(img);
        continue;
      }
      if (isHidden(img)) {
        observed.delete(img);
        continue;
      }
      if (!img.hasAttribute("data-full-src")) continue;
      upgrade(img);
    }
  }

  function enqueue(img) {
    if (!img.isConnected || isHidden(img)) {
      observed.delete(img);
      return;
    }
    queue.push(img);
    pump();
  }

  const observer = typeof IntersectionObserver === "function"
    ? new IntersectionObserver((entries) => {
        entries.forEach((entry) => {
          if (!entry.isIntersecting) return;
          const img = entry.target;
          observer.unobserve(img);
          enqueue(img);
        });
      }, { rootMargin: "250px 0px" })
    : null;

  function run(root) {
    (root || document).querySelectorAll("img[data-full-src]").forEach((img) => {
      if (observed.has(img) || isHidden(img)) return;
      observed.add(img);
      if (observer) observer.observe(img);
      else enqueue(img);
    });
  }

  window.progressiveImages = run;
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", () => run());
  else run();
})();
