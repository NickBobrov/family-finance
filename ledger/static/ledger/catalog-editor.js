(() => {
  const editor = document.querySelector("[data-inline-catalog]");
  if (!editor) return;

  const entries = editor.querySelector("[data-inline-list]");
  const status = editor.querySelector("[data-inline-status]");
  const empty = editor.querySelector("[data-inline-empty]");
  const savedFields = new WeakMap();
  const saving = new WeakSet();
  const waiting = new WeakSet();
  const deleting = new WeakSet();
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
    if (empty) empty.hidden = true;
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
    const deleteForm = form.querySelector('[name="confirm_delete"]')?.form;
    if (deleteForm) {
      deleteForm.elements.namedItem("revision").value = record.revision;
      form.querySelector("[data-delete-name]").textContent = record.name;
    }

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
      if (!form.isConnected) return;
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

  function removeEntry(row) {
    if (row.classList.contains("category-tree-branch")) {
      for (const select of editor.querySelectorAll("select[name=parent]")) {
        const option = Array.from(select.options).find(item => item.value === row.dataset.treeNode);
        if (!option) continue;
        const selected = option.selected;
        option.remove();
        if (selected) select.value = savedFields.get(select.form)?.parent ?? "";
      }
    }
    const next = row.nextElementSibling ?? row.previousElementSibling;
    row.remove();
    if (empty) empty.hidden = Boolean(entries.querySelector(":scope > :not([data-inline-draft])"));
    return next?.querySelector('input[name="name"]') ?? document.getElementById("catalog-query");
  }

  async function requestDeletion(submit, data) {
    const form = submit.form;
    if (deleting.has(form)) return;
    const panel = submit.closest("[data-delete-confirmation]");
    const message = panel.querySelector("[data-delete-message]");
    const dependencies = panel.querySelector("[data-delete-dependencies]");
    function showMessage(text) {
      message.textContent = text;
      message.hidden = !text;
    }

    deleting.add(form);
    submit.disabled = true;
    showMessage(data ? "Удаляем запись…" : "Проверяем запись…");
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), 12000);
    try {
      const response = await fetch(form.action, {
        method: data ? "POST" : "GET",
        body: data,
        headers: { Accept: "application/json" },
        signal: controller.signal,
      });
      if (response.redirected || response.status === 403) {
        submit.hidden = true;
        showMessage("Проверьте вход в приложение и право на удаление записи.");
        return;
      }
      if (!response.ok && response.status !== 409) throw new Error("Unconfirmed removal");
      const result = await response.json();
      if (!panel.isConnected) return;
      if (result.deleted) {
        const row = panel.closest("[data-tree-node], .catalog-inline-item");
        const focusWasInRow = row.contains(document.activeElement) || document.activeElement === document.body;
        const next = removeEntry(row);
        if (focusWasInRow) next?.focus({ preventScroll: true });
        announce(result.message);
        return;
      }
      panel.querySelector("[data-delete-name]").textContent = result.name;
      form.elements.namedItem("revision").value = result.revision;
      dependencies.replaceChildren(...result.dependencies.map(label => {
        const item = document.createElement("li");
        item.textContent = label;
        return item;
      }));
      const blocked = result.dependencies.length > 0;
      dependencies.hidden = !blocked;
      showMessage(blocked ? "Запись используется в других данных." : result.message);
      submit.hidden = blocked;
    } catch {
      showMessage(data ? "Не удалось подтвердить удаление. Повторите попытку."
        : "Не удалось проверить связи. Сервер проверит их при подтверждении.");
    } finally {
      window.clearTimeout(timeout);
      deleting.delete(form);
      submit.disabled = false;
    }
  }

  prepareEntries(entries);
  editor.dataset.ready = "true";

  editor.addEventListener("submit", (event) => {
    if (event.target.matches("[data-delete-form]")) {
      event.preventDefault();
      const submit = event.target.elements.namedItem("confirm_delete");
      if (!submit.hidden && !submit.disabled) void requestDeletion(submit, new FormData(event.target));
      return;
    }
    const form = event.target.closest("form[data-inline-save]");
    if (form) {
      event.preventDefault();
      void save(form);
    }
  });

  editor.addEventListener("toggle", (event) => {
    const panel = event.target;
    if (panel.matches("[data-delete-confirmation]") && panel.open) {
      void requestDeletion(panel.querySelector('[name="confirm_delete"]'));
    }
    if (panel.matches("[data-inline-options]") && !panel.open) {
      panel.querySelector("[data-delete-confirmation]").open = false;
    }
  }, true);

  editor.addEventListener("change", (event) => {
    const form = event.target.closest("form[data-inline-save]");
    if (form) void save(form);
  });

  editor.addEventListener("click", (event) => {
    const toggle = event.target.closest("[data-tree-toggle]");
    if (toggle) expand(toggle, toggle.getAttribute("aria-expanded") !== "true");
  });

  editor.addEventListener("keydown", (event) => {
    const options = event.target.closest("[data-inline-options][open]");
    if (event.key === "Escape" && options) {
      options.open = false;
      options.querySelector("summary").focus();
    }
  });

  document.addEventListener("click", (event) => {
    const selected = event.target.closest("[data-inline-options]");
    for (const options of editor.querySelectorAll("[data-inline-options][open]")) {
      if (options !== selected) options.open = false;
    }
  });
})();
