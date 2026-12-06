import "./category-picker.js";

const form = document.querySelector("[data-plan-form]");
const frequency = form.elements.frequency;
const kind = form.elements.kind;

function showField(name, visible) {
  const field = form.querySelector(`[data-field="${name}"]`);
  field.hidden = !visible;
  for (const control of field.querySelectorAll("input, select, button")) {
    control.disabled = !visible;
  }
}

function updateFields() {
  showField("weekday", frequency.value === "weekly");
  showField("month_days", frequency.value === "monthly");
  showField("end_date", frequency.value !== "once");
  showField("category", kind.value === "expense");
  showField("income_type", kind.value === "income");
  const start = form.querySelector('[data-field="start_date"]');
  start.querySelector("label").textContent = frequency.value === "once" ? "Дата операции" : "Дата начала";
  start.querySelector(".field-help").hidden = frequency.value !== "yearly";
}

frequency.addEventListener("change", updateFields);
kind.addEventListener("change", updateFields);
updateFields();
