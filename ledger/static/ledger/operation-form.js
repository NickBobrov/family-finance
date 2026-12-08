import { prepareCategoryPicker } from "./category-picker.js";

document.addEventListener("submit", async (event) => {
  const form = event.target;
  if (!form.matches("[data-save-operation]")) return;
  event.preventDefault();
  if (form.getAttribute("aria-busy") === "true") return;

  const feedback = form.querySelector("[data-save-error]");
  const button = form.querySelector('button[type="submit"]');
  const data = new FormData(form);
  const controller = new AbortController();
  const timeout = window.setTimeout(() => controller.abort(), 15000);
  feedback.hidden = true;
  form.setAttribute("aria-busy", "true");
  button.disabled = true;
  try {
    const response = await fetch(form.action, {
      method: "POST",
      body: data,
      headers: { "X-Budget-Form": "1" },
      signal: controller.signal,
    });
    if (response.redirected || response.status === 403) {
      feedback.textContent = "Сохранение недоступно. Проверьте вход и права доступа, затем повторите попытку.";
      feedback.hidden = false;
      return;
    }
    if (response.ok && response.headers.get("Content-Type")?.includes("application/json")) {
      const { location } = await response.json();
      window.location.assign(location);
      return;
    }
    if (response.status >= 500) throw new Error("Unconfirmed save");
    const page = new DOMParser().parseFromString(await response.text(), "text/html");
    const content = page.querySelector("main");
    if (!content) throw new Error("Missing form response");
    document.querySelector("main").replaceWith(content);
    prepareCategoryPicker(content);
    content.querySelector("[role=alert]:not([hidden]), .errorlist")?.scrollIntoView({ block: "nearest" });
  } catch (error) {
    feedback.textContent = "Связь с сервером прервалась. Проверьте соединение и повторите отправку формы.";
    feedback.hidden = false;
  } finally {
    window.clearTimeout(timeout);
    form.removeAttribute("aria-busy");
    button.disabled = false;
  }
});
