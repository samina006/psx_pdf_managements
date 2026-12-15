(function () {
  "use strict";

  const form = document.getElementById("search-screener-form");
  const input = document.getElementById("search-screener-search");
  const suggestionList = document.getElementById("search-screener-suggestions");
  if (!form || !input || !suggestionList) return;

  let debounceTimer;
  let requestSequence = 0;
  let activeSuggestion = -1;

  function closeSuggestions() {
    suggestionList.hidden = true;
    input.setAttribute("aria-expanded", "false");
    activeSuggestion = -1;
  }

  function setActive(index) {
    const options = suggestionList.querySelectorAll('[role="option"]');
    if (!options.length) return;
    activeSuggestion = (index + options.length) % options.length;
    options.forEach((option, optionIndex) => {
      option.classList.toggle("active", optionIndex === activeSuggestion);
    });
    input.setAttribute("aria-activedescendant", options[activeSuggestion].id);
  }

  function renderSuggestions(suggestions) {
    suggestionList.replaceChildren();
    if (!suggestions.length) {
      const empty = document.createElement("li");
      empty.className = "search-screener-suggestion-empty";
      empty.setAttribute("role", "status");
      empty.textContent = "No matching stocks.";
      suggestionList.append(empty);
    } else {
      suggestions.forEach((suggestion, index) => {
        const item = document.createElement("li");
        item.className = "search-screener-suggestion";
        item.id = `search-screener-suggestion-${index}`;
        item.dataset.symbol = suggestion.symbol;
        item.setAttribute("role", "option");
        item.setAttribute("tabindex", "-1");
        const symbol = document.createElement("strong");
        symbol.textContent = suggestion.symbol;
        const company = document.createElement("span");
        company.textContent = suggestion.company_name || "";
        item.append(symbol, company);
        suggestionList.append(item);
      });
    }
    suggestionList.hidden = false;
    input.setAttribute("aria-expanded", "true");
  }

  async function loadSuggestions(query) {
    const sequence = ++requestSequence;
    const params = new URLSearchParams(new FormData(form));
    params.set("q", query);
    params.set("live", "1");
    params.delete("page");
    try {
      const response = await fetch(`${form.action || window.location.pathname}?${params}`, {
        headers: { "X-Requested-With": "XMLHttpRequest" },
        credentials: "same-origin",
      });
      if (!response.ok) throw new Error("Suggestion request failed.");
      const data = await response.json();
      if (sequence !== requestSequence) return;
      renderSuggestions(data.suggestions || []);
    } catch (_error) {
      if (sequence === requestSequence) closeSuggestions();
    }
  }

  input.addEventListener("input", () => {
    clearTimeout(debounceTimer);
    activeSuggestion = -1;
    const query = input.value.trim();
    if (!query) {
      ++requestSequence;
      closeSuggestions();
      form.requestSubmit();
      return;
    }
    debounceTimer = setTimeout(() => loadSuggestions(query), 300);
  });

  input.addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      if (suggestionList.hidden) return;
      event.preventDefault();
      setActive(activeSuggestion + (event.key === "ArrowDown" ? 1 : -1));
    } else if (event.key === "Enter" && activeSuggestion >= 0) {
      event.preventDefault();
      const option = suggestionList.querySelectorAll('[role="option"]')[activeSuggestion];
      input.value = option.dataset.symbol;
      closeSuggestions();
      form.requestSubmit();
    } else if (event.key === "Escape") {
      closeSuggestions();
    }
  });

  suggestionList.addEventListener("click", (event) => {
    const option = event.target.closest('[role="option"]');
    if (!option) return;
    input.value = option.dataset.symbol;
    closeSuggestions();
    form.requestSubmit();
  });

  document.addEventListener("click", (event) => {
    if (!form.contains(event.target)) closeSuggestions();
  });
})();
