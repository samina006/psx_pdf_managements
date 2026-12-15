(() => {
  const form = document.getElementById("pdf-record-search-form");
  const input = document.getElementById("extracted-record-search");
  const suggestionList = document.getElementById("extracted-record-suggestions");
  const results = document.getElementById("extracted-record-results");
  const count = document.getElementById("record-count");
  const clearButton = document.getElementById("clear-extracted-search");
  if (!form || !input || !suggestionList || !results || !count) return;

  let debounceTimer;
  let activeController;
  let requestSequence = 0;
  let activeSuggestion = -1;
  let suggestionsDismissed = false;

  function closeSuggestions() {
    suggestionList.hidden = true;
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
    activeSuggestion = -1;
  }

  function setActiveSuggestion(index) {
    const options = suggestionList.querySelectorAll('[role="option"]');
    if (!options.length) return;
    activeSuggestion = (index + options.length) % options.length;
    options.forEach((option, optionIndex) => {
      const selected = optionIndex === activeSuggestion;
      option.setAttribute("aria-selected", selected ? "true" : "false");
      option.classList.toggle("active", selected);
    });
    input.setAttribute("aria-activedescendant", options[activeSuggestion].id);
    options[activeSuggestion].scrollIntoView({ block: "nearest" });
  }

  function renderSuggestions(suggestions, query) {
    suggestionList.replaceChildren();
    activeSuggestion = -1;
    if (!query) {
      closeSuggestions();
      return;
    }

    if (!suggestions.length) {
      const empty = document.createElement("li");
      empty.className = "extracted-search-empty";
      empty.setAttribute("role", "status");
      empty.textContent = "No matching records";
      suggestionList.append(empty);
    } else {
      suggestions.forEach((suggestion, index) => {
        const item = document.createElement("li");
        item.setAttribute("role", "presentation");
        const option = document.createElement("button");
        option.type = "button";
        option.id = `extracted-record-suggestion-${index}`;
        option.className = "extracted-search-option";
        option.setAttribute("role", "option");
        option.setAttribute("aria-selected", "false");
        option.dataset.search = suggestion.symbol || suggestion.company_name;

        const identity = document.createElement("span");
        identity.className = "extracted-search-identity";
        const symbol = document.createElement("strong");
        symbol.textContent = suggestion.symbol || "—";
        const company = document.createElement("span");
        company.textContent = suggestion.company_name;
        identity.append(symbol, company);

        const sector = document.createElement("small");
        sector.className = "extracted-search-sector";
        sector.textContent = suggestion.sector || "";
        option.append(identity, sector);
        item.append(option);
        suggestionList.append(item);
      });
    }
    suggestionList.hidden = false;
    input.setAttribute("aria-expanded", "true");
  }

  async function updateResults(showSuggestions) {
    if (activeController) activeController.abort();
    activeController = new AbortController();
    const controller = activeController;
    const currentRequest = ++requestSequence;
    const params = new URLSearchParams(new FormData(form));
    const query = (params.get("q") || "").trim();
    params.set("live", "1");
    params.set("page", "1");
    if (!query) params.delete("q");
    const visibleParams = new URLSearchParams(params);
    visibleParams.delete("live");
    const visibleQuery = visibleParams.toString();
    const visibleUrl = `${window.location.pathname}${visibleQuery ? `?${visibleQuery}` : ""}${window.location.hash}`;
    results.setAttribute("aria-busy", "true");

    try {
      const response = await fetch(`${window.location.pathname}?${params.toString()}`, {
        credentials: "same-origin",
        headers: { "Accept": "application/json" },
        signal: controller.signal
      });
      if (!response.ok) throw new Error("Extracted record search failed");
      const data = await response.json();
      if (currentRequest !== requestSequence) return;
      results.innerHTML = data.html;
      count.textContent = `${data.count} records`;
      if (clearButton) clearButton.hidden = !query;
      if (showSuggestions && !suggestionsDismissed) renderSuggestions(data.suggestions, query);
      else closeSuggestions();
      window.history.replaceState({}, "", visibleUrl);
    } catch (error) {
      if (error.name !== "AbortError" && currentRequest === requestSequence) window.location.assign(visibleUrl);
    } finally {
      if (currentRequest === requestSequence) results.removeAttribute("aria-busy");
    }
  }

  function selectSuggestion(option) {
    input.value = option.dataset.search;
    suggestionsDismissed = true;
    closeSuggestions();
    input.focus();
    updateResults(false);
  }

  input.addEventListener("input", () => {
    suggestionsDismissed = false;
    input.removeAttribute("aria-activedescendant");
    if (activeController) activeController.abort();
    requestSequence += 1;
    closeSuggestions();
    clearTimeout(debounceTimer);
    debounceTimer = setTimeout(() => updateResults(true), 300);
  });

  input.addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown" && !suggestionList.hidden) {
      event.preventDefault();
      setActiveSuggestion(activeSuggestion + 1);
    } else if (event.key === "ArrowUp" && !suggestionList.hidden) {
      event.preventDefault();
      setActiveSuggestion(activeSuggestion < 0
        ? suggestionList.querySelectorAll('[role="option"]').length - 1
        : activeSuggestion - 1);
    } else if (event.key === "Escape") {
      suggestionsDismissed = true;
      closeSuggestions();
    } else if (event.key === "Enter" && activeSuggestion >= 0) {
      event.preventDefault();
      const option = suggestionList.querySelectorAll('[role="option"]')[activeSuggestion];
      if (option) selectSuggestion(option);
    }
  });

  suggestionList.addEventListener("click", (event) => {
    const option = event.target.closest('[role="option"]');
    if (option) selectSuggestion(option);
  });

  document.addEventListener("click", (event) => {
    if (!form.contains(event.target)) {
      suggestionsDismissed = true;
      closeSuggestions();
    }
  });

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    suggestionsDismissed = false;
    clearTimeout(debounceTimer);
    updateResults(true);
  });

  if (clearButton) {
    clearButton.addEventListener("click", () => {
      clearTimeout(debounceTimer);
      suggestionsDismissed = true;
      input.value = "";
      closeSuggestions();
      input.focus();
      updateResults(false);
    });
  }
})();
