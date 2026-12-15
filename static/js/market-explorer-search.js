(function () {
  "use strict";

  const form = document.getElementById("market-explorer-filter-form");
  const input = document.getElementById("market-explorer-search");
  const list = document.getElementById("market-explorer-suggestions");
  if (!form || !input || !list) return;

  let timer;
  let sequence = 0;
  let active = -1;

  function closeList() {
    list.hidden = true;
    input.setAttribute("aria-expanded", "false");
    active = -1;
  }

  function setActive(index) {
    const options = list.querySelectorAll('[role="option"]');
    if (!options.length) return;
    active = (index + options.length) % options.length;
    options.forEach((option, optionIndex) => {
      option.classList.toggle("active", optionIndex === active);
    });
    input.setAttribute("aria-activedescendant", options[active].id);
  }

  function render(suggestions) {
    list.replaceChildren();
    if (!suggestions.length) {
      const empty = document.createElement("li");
      empty.className = "explorer-suggestion-empty";
      empty.setAttribute("role", "status");
      empty.textContent = "No matching stocks.";
      list.append(empty);
    } else {
      suggestions.forEach((suggestion, index) => {
        const option = document.createElement("li");
        option.id = `market-explorer-suggestion-${index}`;
        option.className = "explorer-suggestion";
        option.dataset.symbol = suggestion.symbol;
        option.setAttribute("role", "option");
        option.setAttribute("tabindex", "-1");
        const symbol = document.createElement("strong");
        symbol.textContent = suggestion.symbol;
        const company = document.createElement("span");
        company.textContent = suggestion.company_name || "";
        option.append(symbol, company);
        list.append(option);
      });
    }
    list.hidden = false;
    input.setAttribute("aria-expanded", "true");
  }

  async function load(query) {
    const current = ++sequence;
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
      if (current !== sequence) return;
      render(data.suggestions || []);
    } catch (_error) {
      if (current === sequence) closeList();
    }
  }

  input.addEventListener("input", () => {
    clearTimeout(timer);
    const query = input.value.trim();
    if (!query) {
      ++sequence;
      closeList();
      form.requestSubmit();
      return;
    }
    timer = setTimeout(() => load(query), 300);
  });

  input.addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      if (list.hidden) return;
      event.preventDefault();
      setActive(active + (event.key === "ArrowDown" ? 1 : -1));
    } else if (event.key === "Enter" && active >= 0) {
      event.preventDefault();
      input.value = list.querySelectorAll('[role="option"]')[active].dataset.symbol;
      closeList();
      form.requestSubmit();
    } else if (event.key === "Escape") {
      closeList();
    }
  });

  list.addEventListener("click", (event) => {
    const option = event.target.closest('[role="option"]');
    if (!option) return;
    input.value = option.dataset.symbol;
    closeList();
    form.requestSubmit();
  });

  document.addEventListener("click", (event) => {
    if (!form.contains(event.target)) closeList();
  });
})();
