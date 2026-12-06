(() => {
  const editor = document.querySelector("[data-inline-catalog]");
  if (!editor) return;

  const entries = editor.querySelector("[data-inline-list]");
  const status = editor.querySelector("[data-inline-status]");
  const savedFields = new WeakMap();
  const saving = new WeakSet();
  const waiting = new WeakSet();
  let feedbackTimer;

  function announce(message) {
    window.clearTimeout(feedbackTimer);
    status.textContent = message;
    if (message) feedbackTimer = window.setTimeout(() => { status.textContent = ""; }, 2500);
  }

  function showError(form, message, field = "name") {
    const error = form.querySelector("[data-inline-error]");
    form.querySelector("[aria-invalid]")?.removeAttribute("aria-invalid");
    error.textContent = message;
    error.hidden = !message;
    if (message) form.elements.namedItem(field)?.setAttribute("aria-invalid", "true");
  }

  function expand(toggle, expanded) {
    toggle.setAttribute("aria-expanded", String(expanded));
    document.getElementById(toggle.getAttribute("aria-controls")).hidden = !expanded;
  }

  function fieldValue(field) {
    return field.name === "name" ? field.value.trim() : field.value;
  }

  function readFields(form) {
    return Object.fromEntries(Array.from(form.querySelectorAll("[data-inline-field]"), (field) => [field.name, fieldValue(field)]));
  }

  function prepareEntries(container) {
    for (const form of container.querySelectorAll("form[data-inline-save]:not([data-inline-new])")) {
      savedFields.set(form, readFields(form));
    }
    for (const toggle of container.querySelectorAll("[data-tree-toggle]")) {
      expand(toggle, toggle.getAttribute("aria-expanded") === "true");
      toggle.hidden = false;
    }
  }

  function fragment(html) {
    const template = document.createElement("template");
    template.innerHTML = html.trim();
    return template.content.firstElementChild;
  }

  function updateRootChoice(id, name) {
    for (const select of editor.querySelectorAll("select[name=parent]")) {
      const option = Array.from(select.options).find((item) => item.value === String(id));
      if (option) option.textContent = name;
      else select.add(new Option(name, String(id)));
    }
  }

  function displayedParent(form) {
    return form.closest("[data-tree-children]")?.dataset.treeChildren ?? "";
  }

  function insertEntry(form, { category, row_html }, submittedName) {
    const row = fragment(row_html);
    form.closest("[data-inline-draft]").before(row);
    prepareEntries(row);
    if (category && !category.parent_id) {
      updateRootChoice(category.id, category.name);
    }
    editor.querySelector("[data-inline-empty]")?.remove();
    const input = form.elements.namedItem("name");
    if (input.value.trim() === submittedName) form.reset();
    if (document.activeElement === input) input.scrollIntoView({ block: "nearest" });
  }

  function moveSubcategory(form, category, branchHtml) {
    let destination = document.getElementById(`category-children-${category.parent_id}`);
    if (!destination && branchHtml) {
      const branch = fragment(branchHtml);
      branch.querySelector(`[data-tree-node="${category.id}"]`)?.remove();
      entries.lastElementChild.before(branch);
      prepareEntries(branch);
      destination = document.getElementById(`category-children-${category.parent_id}`);
    }
    if (!destination) return;

    const focused = form.contains(document.activeElement);
    destination.lastElementChild.before(form.closest("[data-tree-node]"));
    expand(destination.parentElement.querySelector("[data-tree-toggle]"), true);
    form.querySelector("[data-inline-options]").open = false;
    if (focused) form.elements.namedItem("name").focus();
  }

  function applySavedEntry(form, result, submitted, conflict) {
    const { category } = result;
    const record = category ?? result.record;
    const previous = conflict ? savedFields.get(form) : submitted;
    const next = { ...record, parent: String(record.parent_id ?? "") };
    const baseline = {};
    if (category?.parent_id) {
      updateRootChoice(category.parent_id, category.parent_name);
    }
    for (const field of form.querySelectorAll("[data-inline-field]")) {
      const value = next[field.name];
      baseline[field.name] = value;
      if (fieldValue(field) === previous[field.name]) {
        field.value = value;
      }
    }
    savedFields.set(form, baseline);
    form.elements.namedItem("revision").value = record.revision;
    form.querySelector("[data-inline-hidden]").hidden = record.active;

    if (!category) return;
    if (category.parent_id) {
      if (next.parent !== displayedParent(form)) moveSubcategory(form, category, result.branch_html);
    } else {
      const toggle = form.closest("[data-tree-node]").querySelector("[data-tree-toggle]");
      toggle.setAttribute("aria-label", `Подкатегории «${category.name}»`);
      updateRootChoice(category.id, category.name);
    }
  }

  async function save(form) {
    if (saving.has(form)) {
      waiting.add(form);
      return;
    }

    const input = form.elements.namedItem("name");
    const creating = form.hasAttribute("data-inline-new");
    const submitted = readFields(form);
    if (!submitted.name) {
      if (creating) input.value = "";
      showError(form, creating ? "" : "Введите название.");
      return;
    }
    if (creating && !form.checkValidity()) return;
    if (!creating && Object.keys(submitted).every((field) => submitted[field] === savedFields.get(form)[field])) {
      input.value = submitted.name;
      showError(form, "");
      return;
    }

    const data = new FormData(form);
    data.set("name", submitted.name);
    data.set("tree_parent", displayedParent(form));
    saving.add(form);
    form.setAttribute("aria-busy", "true");
    showError(form, "");
    let saved = false;
    try {
      const response = await fetch(form.dataset.inlineSave, { method: "POST", body: data, keepalive: true });
      if (response.redirected) {
        showError(form, "Сеанс завершён. Войдите в приложение снова, чтобы сохранить правку.");
        return;
      }
      const result = await response.json();
      if (!response.ok) {
        if (response.status === 409) applySavedEntry(form, result, submitted, true);
        showError(form, result.message, result.field);
        return;
      }

      if (creating) insertEntry(form, result, submitted.name);
      else applySavedEntry(form, result, submitted, false);
      saved = true;
      announce(creating ? "Запись добавлена" : "Изменения сохранены");
    } catch (error) {
      showError(form, "Не удалось подтвердить сохранение. Повторите попытку по Enter.");
    } finally {
      form.removeAttribute("aria-busy");
      saving.delete(form);
      if (waiting.delete(form) && saved) void save(form);
    }
  }

  prepareEntries(entries);
  editor.dataset.ready = "true";

  editor.addEventListener("submit", (event) => {
    const form = event.target.closest("form[data-inline-save]");
    if (form) {
      event.preventDefault();
      void save(form);
    }
  });

  editor.addEventListener("change", (event) => {
    const form = event.target.closest("form[data-inline-save]");
    if (form) void save(form);
  });

  editor.addEventListener("click", (event) => {
    const toggle = event.target.closest("[data-tree-toggle]");
    if (toggle) expand(toggle, toggle.getAttribute("aria-expanded") !== "true");
  });

  document.addEventListener("click", (event) => {
    const selected = event.target.closest("[data-inline-options]");
    for (const options of editor.querySelectorAll("[data-inline-options][open]")) {
      if (options !== selected) options.open = false;
    }
  });
})();
