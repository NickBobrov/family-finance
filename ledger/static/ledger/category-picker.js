function normalizeCategory(text) {
  return text.normalize("NFC").toLocaleLowerCase("ru").replaceAll("ё", "е");
}

function enhanceCategoryPicker(select, template) {
  const picker = template.content.firstElementChild.cloneNode(true);
  const input = picker.querySelector("input");
  const clear = picker.querySelector("button");
  const menu = picker.querySelector(".category-picker-menu");
  const list = picker.querySelector(".category-picker-list");
  const empty = picker.querySelector(".category-picker-empty");
  const collator = new Intl.Collator("ru", { sensitivity: "base" });
  const categories = Array.from(select.options)
    .filter((option) => option.value && !option.disabled)
    .map((option) => ({
      value: option.value,
      label: option.text,
      searchText: normalizeCategory(option.text),
    }))
    .sort((left, right) => collator.compare(left.label, right.label));
  const labels = new Map(categories.map(({ value, label }) => [value, label]));

  input.id = select.id;
  list.id = `${input.id}-options`;
  input.setAttribute("aria-controls", list.id);
  for (const attribute of ["aria-describedby", "aria-invalid"]) {
    if (select.hasAttribute(attribute)) {
      input.setAttribute(attribute, select.getAttribute(attribute));
    }
  }
  input.required = select.required;
  input.value = labels.get(select.value) || "";
  clear.hidden = !input.value;
  select.after(picker);
  select.removeAttribute("id");
  select.required = false;
  select.hidden = true;

  let confirmedValue = select.value;
  let matches = [];
  let activeIndex = -1;

  function setActive(index) {
    list.children[activeIndex]?.setAttribute("aria-selected", "false");
    activeIndex = index;
    const option = list.children[activeIndex];
    if (option) {
      option.setAttribute("aria-selected", "true");
      input.setAttribute("aria-activedescendant", option.id);
      option.scrollIntoView({ block: "nearest" });
    } else {
      input.removeAttribute("aria-activedescendant");
    }
  }

  function showOptions(query) {
    const words = normalizeCategory(query).trim().split(/\s+/).filter(Boolean);
    matches = categories.filter((category) =>
      words.every((word) => category.searchText.includes(word))
    );
    list.replaceChildren(...matches.map((category, index) => {
      const option = document.createElement("li");
      option.id = `${list.id}-${index}`;
      option.setAttribute("role", "option");
      option.setAttribute("aria-selected", "false");
      option.dataset.value = category.value;
      option.textContent = category.label;
      return option;
    }));

    empty.hidden = matches.length > 0;
    menu.hidden = false;
    input.setAttribute("aria-expanded", "true");
    activeIndex = -1;
    list.scrollTop = 0;
    const selectedIndex = matches.findIndex((category) => category.value === select.value);
    setActive(words.length && matches.length ? 0 : selectedIndex);
  }

  function openPicker() {
    if (menu.hidden) {
      showOptions(select.value ? "" : input.value);
    }
  }

  function closePicker() {
    menu.hidden = true;
    input.setAttribute("aria-expanded", "false");
    setActive(-1);
  }

  function updateValidation() {
    clear.hidden = !input.value;
    input.setCustomValidity(
      input.value.trim() && !select.value ? "Выберите категорию из списка." : ""
    );
  }

  function chooseCategory(value) {
    select.value = value;
    confirmedValue = select.value;
    input.value = labels.get(confirmedValue) || "";
    updateValidation();
    closePicker();
  }

  input.addEventListener("focus", openPicker);
  input.addEventListener("click", () => {
    openPicker();
    if (select.value) input.select();
  });
  input.addEventListener("input", () => {
    select.value = "";
    updateValidation();
    showOptions(input.value);
  });

  input.addEventListener("keydown", (event) => {
    if (event.isComposing) return;
    switch (event.key) {
      case "ArrowDown":
      case "ArrowUp": {
        event.preventDefault();
        openPicker();
        if (!matches.length) return;
        const direction = event.key === "ArrowDown" ? 1 : -1;
        const start = activeIndex < 0 && direction < 0 ? 0 : activeIndex;
        setActive((start + direction + matches.length) % matches.length);
        break;
      }
      case "Enter":
        if (!menu.hidden) {
          event.preventDefault();
          if (activeIndex >= 0) chooseCategory(matches[activeIndex].value);
        }
        break;
      case "Escape":
        if (!menu.hidden) {
          event.preventDefault();
          chooseCategory(confirmedValue);
        }
        break;
      case "Tab":
        closePicker();
        break;
    }
  });

  clear.addEventListener("click", () => {
    chooseCategory("");
    input.focus({ preventScroll: true });
    openPicker();
  });
  list.addEventListener("mousedown", (event) => {
    if (event.target.closest("[role='option']")) event.preventDefault();
  });
  list.addEventListener("click", (event) => {
    const option = event.target.closest("[role='option']");
    if (option) chooseCategory(option.dataset.value);
  });
  document.addEventListener("pointerdown", (event) => {
    if (!picker.contains(event.target)) closePicker();
  });
}

export function prepareCategoryPicker(root = document) {
  const field = root.querySelector("select[data-category-picker]:not([hidden])");
  const template = document.getElementById("category-picker-template");
  if (field && template) enhanceCategoryPicker(field, template);
}

prepareCategoryPicker();
