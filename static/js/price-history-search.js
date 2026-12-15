(() => {
  const form = document.getElementById("price-history-search-form");
  const input = document.getElementById("price-history-search");
  const selectedSymbol = document.getElementById("price-history-selected-symbol");
  const suggestionList = document.getElementById("price-history-suggestions");
  const clearButton = document.getElementById("clear-price-history-search");
  if (!form || !input || !selectedSymbol || !suggestionList || !clearButton) return;

  let debounceTimer;
  let activeController;
  let requestSequence = 0;
  let activeSuggestion = -1;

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
      const active = optionIndex === activeSuggestion;
      option.setAttribute("aria-selected", active ? "true" : "false");
      option.classList.toggle("active", active);
    });
    input.setAttribute("aria-activedescendant", options[activeSuggestion].id);
    options[activeSuggestion].scrollIntoView({ block: "nearest" });
  }

  function renderSuggestions(suggestions, query, message) {
    suggestionList.replaceChildren();
    activeSuggestion = -1;
    if (!query) {
      closeSuggestions();
      return;
    }

    if (!suggestions.length) {
      const empty = document.createElement("li");
      empty.className = "price-history-suggestion-empty";
      empty.setAttribute("role", "status");
      empty.textContent = message || "No matching stocks";
      suggestionList.append(empty);
    } else {
      suggestions.forEach((suggestion, index) => {
        const item = document.createElement("li");
        item.setAttribute("role", "presentation");
        const option = document.createElement("button");
        option.type = "button";
        option.id = `price-history-suggestion-${index}`;
        option.className = "price-history-suggestion";
        option.setAttribute("role", "option");
        option.setAttribute("aria-selected", "false");
        option.dataset.symbol = suggestion.symbol;

        const symbol = document.createElement("strong");
        symbol.textContent = suggestion.symbol;
        const company = document.createElement("span");
        company.textContent = suggestion.company_name || "";
        option.append(symbol, company);
        item.append(option);
        suggestionList.append(item);
      });
    }
    suggestionList.hidden = false;
    input.setAttribute("aria-expanded", "true");
  }

  async function loadSuggestions(query) {
    if (activeController) activeController.abort();
    activeController = new AbortController();
    const controller = activeController;
    const currentRequest = ++requestSequence;
    const params = new URLSearchParams(new FormData(form));
    params.set("live", "1");
    input.setAttribute("aria-busy", "true");

    try {
      const response = await fetch(`${window.location.pathname}?${params.toString()}`, {
        credentials: "same-origin",
        headers: { "Accept": "application/json" },
        signal: controller.signal
      });
      if (!response.ok) throw new Error("Price history search failed");
      const data = await response.json();
      if (currentRequest !== requestSequence) return;
      renderSuggestions(data.suggestions, query);
    } catch (error) {
      if (error.name !== "AbortError" && currentRequest === requestSequence) {
        renderSuggestions([], query, "Search unavailable. Try again.");
      }
    } finally {
      if (currentRequest === requestSequence) input.removeAttribute("aria-busy");
    }
  }

  function selectSuggestion(option) {
    input.value = option.dataset.symbol;
    selectedSymbol.value = option.dataset.symbol;
    clearTimeout(debounceTimer);
    if (activeController) activeController.abort();
    requestSequence += 1;
    closeSuggestions();
    form.requestSubmit();
  }

  input.addEventListener("input", () => {
    selectedSymbol.value = "";
    if (activeController) activeController.abort();
    requestSequence += 1;
    closeSuggestions();
    clearTimeout(debounceTimer);
    const query = input.value.trim();
    if (query) {
      debounceTimer = setTimeout(() => loadSuggestions(query), 300);
    } else {
      debounceTimer = setTimeout(() => form.requestSubmit(), 300);
    }
  });

  input.addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown" && !suggestionList.hidden) {
      event.preventDefault();
      setActiveSuggestion(activeSuggestion + 1);
    } else if (event.key === "ArrowUp" && !suggestionList.hidden) {
      event.preventDefault();
      const count = suggestionList.querySelectorAll('[role="option"]').length;
      setActiveSuggestion(activeSuggestion < 0 ? count - 1 : activeSuggestion - 1);
    } else if (event.key === "Escape") {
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
    if (!form.contains(event.target)) closeSuggestions();
  });

  form.addEventListener("submit", () => {
    clearTimeout(debounceTimer);
    closeSuggestions();
  });

  clearButton.addEventListener("click", () => {
    input.value = "";
    selectedSymbol.value = "";
    clearTimeout(debounceTimer);
    if (activeController) activeController.abort();
    requestSequence += 1;
    closeSuggestions();
    form.requestSubmit();
  });
})();
