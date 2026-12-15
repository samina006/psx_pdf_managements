(() => {
  const filters = document.querySelector("[data-comparison-filters]");
  if (!filters) return;

  filters.addEventListener("change", (event) => {
    if (event.target.matches("[data-comparison-submit]")) {
      filters.requestSubmit();
    }
  });
})();
