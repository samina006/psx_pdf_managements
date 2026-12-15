(() => {
  document.querySelectorAll("button[data-psx-submit]").forEach((button) => {
    if (button.form) {
      button.form.addEventListener("submit", () => {
        button.textContent = button.dataset.loadingLabel;
        button.setAttribute("aria-label", button.dataset.loadingLabel);
      });
    }
  });

  let activeRequest;
  let requestSequence = 0;

  const currentSection = () => document.getElementById("import-history");

  async function refreshHistory(url, pushState) {
    if (activeRequest) activeRequest.abort();
    activeRequest = new AbortController();
    const controller = activeRequest;
    const requestId = ++requestSequence;
    const focusedId = document.activeElement && document.activeElement.id;
    const section = currentSection();
    if (section) section.setAttribute("aria-busy", "true");

    try {
      const response = await fetch(url, {
        credentials: "same-origin",
        headers: { "X-Requested-With": "XMLHttpRequest" },
        signal: controller.signal
      });
      if (!response.ok) throw new Error("History filter request failed");
      const html = await response.text();
      const parsed = new DOMParser().parseFromString(html, "text/html");
      const replacement = parsed.getElementById("import-history");
      const current = currentSection();
      if (!replacement || !current || requestId !== requestSequence) return;
      current.replaceWith(replacement);
      const stateUrl = new URL(url, window.location.href);
      stateUrl.hash = "import-history";
      window.history[pushState ? "pushState" : "replaceState"]({}, "", stateUrl);
      if (focusedId) {
        const nextFocus = document.getElementById(focusedId);
        if (nextFocus) nextFocus.focus({ preventScroll: true });
      }
    } catch (error) {
      if (error.name !== "AbortError" && requestId === requestSequence) window.location.assign(url);
    } finally {
      const latest = currentSection();
      if (latest && requestId === requestSequence) latest.removeAttribute("aria-busy");
    }
  }

  function submitFilters(pushState) {
    const section = currentSection();
    const form = section && section.querySelector(".history-filter-form");
    if (!form || !section) return;
    const params = new URLSearchParams(new FormData(form));
    params.set("history_page", "1");
    if (!params.get("date")) params.delete("date");
    refreshHistory(`${section.dataset.historyUrl}?${params.toString()}`, pushState);
  }

  document.addEventListener("change", (event) => {
    if (event.target.matches("#history-date")) submitFilters(true);
  });

  document.addEventListener("submit", (event) => {
    if (!event.target.matches("#import-history .history-filter-form")) return;
    event.preventDefault();
    submitFilters(true);
  });

  document.addEventListener("click", (event) => {
    const link = event.target.closest("#import-history .filter-chip, #import-history .history-reset, #import-history .history-pagination a");
    if (!link || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    refreshHistory(link.href, true);
  });

  window.addEventListener("popstate", () => refreshHistory(window.location.href, false));
})();
