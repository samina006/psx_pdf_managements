document.addEventListener("change", (event) => {
  const pageSize = event.target.closest("[data-pagination-size]");
  if (pageSize && pageSize.form) pageSize.form.requestSubmit();
});
