(() => {
  const form = document.getElementById("company-analysis-search-form");
  const input = document.getElementById("company-analysis-search");
  const suggestionList = document.getElementById("company-analysis-suggestions");
  if (!form || !input || !suggestionList) return;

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
      empty.className = "symbol-option-empty";
      empty.setAttribute("role", "status");
      empty.textContent = "No matching companies";
      suggestionList.append(empty);
    } else {
      suggestions.forEach((suggestion, index) => {
        const item = document.createElement("li");
        item.setAttribute("role", "presentation");
        const option = document.createElement("button");
        option.type = "button";
        option.id = `company-analysis-suggestion-${index}`;
        option.className = "symbol-option";
        option.setAttribute("role", "option");
        option.setAttribute("aria-selected", "false");
        option.dataset.symbol = suggestion.symbol;

        const symbol = document.createElement("strong");
        symbol.textContent = suggestion.symbol;
        const company = document.createElement("span");
        company.textContent = suggestion.company_name;
        option.append(symbol, company);
        item.append(option);
        suggestionList.append(item);
      });
    }
    suggestionList.hidden = false;
    input.setAttribute("aria-expanded", "true");
  }

  async function loadSuggestions() {
    if (activeController) activeController.abort();
    activeController = new AbortController();
    const controller = activeController;
    const currentRequest = ++requestSequence;
    const params = new URLSearchParams(new FormData(form));
    const query = (params.get("q") || "").trim();
    if (!query) {
      closeSuggestions();
      return;
    }
    params.set("live", "1");

    try {
      const response = await fetch(`${window.location.pathname}?${params.toString()}`, {
        credentials: "same-origin",
        headers: { "Accept": "application/json" },
        signal: controller.signal
      });
      if (!response.ok) throw new Error("Company search failed");
      const data = await response.json();
      if (currentRequest !== requestSequence) return;
      renderSuggestions(data.suggestions, query);
    } catch (error) {
      if (error.name !== "AbortError" && currentRequest === requestSequence) {
        renderSuggestions([], query);
        const empty = suggestionList.querySelector('[role="status"]');
        if (empty) empty.textContent = "Search unavailable. Try again.";
      }
    }
  }

  function selectSuggestion(option) {
    input.value = option.dataset.symbol;
    closeSuggestions();
    clearTimeout(debounceTimer);
    if (activeController) activeController.abort();
    form.requestSubmit();
  }

  input.addEventListener("input", () => {
    if (activeController) activeController.abort();
    requestSequence += 1;
    closeSuggestions();
    clearTimeout(debounceTimer);
    debounceTimer = setTimeout(loadSuggestions, 300);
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
})();
