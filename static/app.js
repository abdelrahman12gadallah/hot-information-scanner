"use strict";

const form = document.querySelector("#scan-form");
const providerInput = document.querySelector("#provider");
const providerModel = document.querySelector("#provider-model bdi");
const providerKeyLink = document.querySelector("#provider-key-link");
const modeInput = document.querySelector("#mode");
const modeField = document.querySelector("#mode-field");
const fallbackSettings = document.querySelector("#fallback-settings");
const fallbackControls = document.querySelector("#fallback-controls");
const fallbackList = document.querySelector("#fallback-list");
const fallbackTemplate = document.querySelector("#fallback-template");
const addFallback = document.querySelector("#add-fallback");
const keyInput = document.querySelector("#api-key");
const showKey = document.querySelector("#show-key");
const startingPage = document.querySelector("#start-page");
const pageCount = document.querySelector("#page-count");
const submit = document.querySelector("#submit-scan");
const download = document.querySelector("#download-results");
const exportForm = document.querySelector("#export-form");
const exportReport = document.querySelector("#export-report");
const viewJson = document.querySelector("#view-json");
const jsonPreview = document.querySelector("#json-preview");
const jsonText = document.querySelector("#json-text");
const copyJson = document.querySelector("#copy-json");
const copyStatus = document.querySelector("#copy-status");
const progressBox = document.querySelector("#scan-progress");
const progress = document.querySelector("#progress-bar");
const status = document.querySelector("#scan-status");
const emptyState = document.querySelector("#empty-state");
const list = document.querySelector("#result-list");
const articleCount = document.querySelector("#article-count");
const successCount = document.querySelector("#success-count");
const successLabel = document.querySelector("#success-label");
const errorCount = document.querySelector("#error-count");
const number = new Intl.NumberFormat("ar-EG");
const providerNames = Object.fromEntries([...providerInput.options].map(option => [option.value, option.textContent]));
const statusLabels = {ok: "تم استخراج النص", no_text: "مفيش نص", no_opportunities: "مفيش عمليات مقروءة", error: "خطأ في الفحص"};
let report;

function selectedMode() {
  return modeField.hidden ? "raw" : modeInput.value;
}

function updateFallbacks() {
  const structured = selectedMode() === "structured";
  for (const select of fallbackList.querySelectorAll(".fallback-provider")) {
    for (const option of select.options) {
      option.disabled = structured && option.dataset.structured === "false" && !option.selected;
    }
    const option = select.selectedOptions[0];
    select.setCustomValidity(structured && option.dataset.structured === "false"
      ? "اختار Gemini أو OpenRouter كبديل للاستخراج المنظّم."
      : "");
    select.closest(".fallback-row").querySelector(".fallback-key").placeholder = option.dataset.placeholder;
  }
  addFallback.disabled = fallbackList.children.length >= Number(addFallback.dataset.max);
}

function updateProvider() {
  const option = providerInput.selectedOptions[0];
  modeField.hidden = option.dataset.structured !== "true";
  providerModel.textContent = selectedMode() === "structured" && option.value === "gemini"
    ? modeInput.selectedOptions[0].dataset.model : option.dataset.model;
  providerKeyLink.href = option.dataset.keyUrl;
  keyInput.placeholder = option.dataset.placeholder;
  updateFallbacks();
}

addFallback.addEventListener("click", () => {
  const row = fallbackTemplate.content.firstElementChild.cloneNode(true);
  const select = row.querySelector(".fallback-provider");
  const key = row.querySelector(".fallback-key");
  select.value = providerInput.value === "gemini" ? "openrouter" : "gemini";
  select.addEventListener("change", () => {
    key.value = "";
    updateFallbacks();
  });
  row.querySelector(".remove-fallback").addEventListener("click", () => {
    row.remove();
    updateFallbacks();
    addFallback.focus();
  });
  fallbackList.append(row);
  updateFallbacks();
  key.focus();
});

form.addEventListener("invalid", event => {
  if (fallbackList.contains(event.target)) fallbackSettings.open = true;
}, true);

providerInput.addEventListener("change", () => {
  keyInput.value = "";
  keyInput.type = "password";
  showKey.textContent = "إظهار";
  updateProvider();
});
modeInput.addEventListener("change", updateProvider);
updateProvider();

function updateStatus(text, isError = false) {
  status.hidden = false;
  status.classList.toggle("problem", isError);
  status.textContent = text;
}

async function copyText(textarea, feedback, message) {
  try {
    await navigator.clipboard.writeText(textarea.value);
    feedback.textContent = message;
  } catch {
    textarea.hidden = false;
    textarea.focus();
    textarea.select();
    feedback.textContent = "النص اتحدّد. تقدر تنسخه يدويًا.";
  }
}

function renderOpportunity(opportunity) {
  const item = document.createElement("li");
  const title = document.createElement("strong");
  const description = document.createElement("p");
  const copy = document.createElement("button");
  const feedback = document.createElement("span");
  const cell = document.createElement("textarea");
  title.textContent = opportunity.title;
  description.textContent = opportunity.description;
  copy.type = "button";
  copy.className = "download";
  copy.textContent = "نسخ للخلية";
  feedback.className = "hint copy-feedback";
  feedback.setAttribute("role", "status");
  cell.className = "cell-text";
  cell.rows = 4;
  cell.readOnly = true;
  cell.hidden = true;
  cell.setAttribute("aria-label", "نص خلية Excel");
  cell.value = opportunity.cell_text;
  copy.addEventListener("click", () => copyText(cell, feedback, "تم النسخ. افتح الخلية للتحرير والصق النص."));
  item.append(title, description, copy, feedback, cell);
  return item;
}

function addResult(result) {
  report.results.push(result);
  emptyState.hidden = true;
  if (result.status === "ok") report.summary.extracted += 1;
  if (result.status === "error") report.summary.errors += 1;
  if (result.status === "no_text") report.summary.no_text += 1;
  if (report.mode === "structured") {
    report.summary.opportunities += result.opportunities?.length ?? 0;
    if (result.status === "no_opportunities") report.summary.no_opportunities += 1;
  }
  successCount.textContent = number.format(report.summary.opportunities ?? report.summary.extracted);
  errorCount.textContent = number.format(report.summary.errors);

  const details = document.createElement("details");
  const summary = document.createElement("summary");
  const label = document.createElement("span");
  details.className = "result";
  details.open = result.status === "error";
  summary.textContent = result.title + " ";
  label.textContent = result.opportunities?.length
    ? `عدد العمليات ${number.format(result.opportunities.length)}`
    : statusLabels[result.status];
  summary.append(label);
  details.append(summary);

  if (result.ocr_route > 1 || (result.ocr_model && result.ocr_model !== report.ocr_model)) {
    const model = document.createElement("p");
    const provider = providerNames[result.ocr_provider];
    model.textContent = `المزوّد المستخدم ${provider}${result.ocr_model ? ` · ${result.ocr_model}` : ""}`;
    details.append(model);
  }

  if (result.opportunities?.length) {
    const items = document.createElement("ol");
    items.className = "opportunities";
    items.append(...result.opportunities.map(renderOpportunity));
    details.append(items);
  } else {
    const paragraph = document.createElement("p");
    paragraph.dir = "auto";
    paragraph.textContent = result.error || result.text || statusLabels[result.status];
    details.append(paragraph);
  }

  for (const [url, title] of [[result.article_url, "الإعلان"], [result.image_url, "الصورة"]]) {
    if (!url) continue;
    const link = document.createElement("a");
    link.href = url;
    link.textContent = title + " ↗";
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    details.append(link);
  }
  list.append(details);
}

function applyEvent(event) {
  switch (event.type) {
    case "start": {
      const {type, ...metadata} = event;
      Object.assign(report, metadata);
      download.disabled = viewJson.disabled = false;
      break;
    }
    case "discovered":
      report.pages_scanned = event.pages;
      report.summary.articles = event.total;
      articleCount.textContent = number.format(event.total);
      progress.max = Math.max(1, event.total);
      progress.value = 0;
      break;
    case "progress":
      progress.value = event.current;
      updateStatus(`جاري فحص إعلان ${number.format(event.current)} من ${number.format(report.summary.articles)} · ${event.title}`);
      break;
    case "failover":
      updateStatus(`${event.reason} جاري المحاولة بالمزوّد رقم ${number.format(event.position)} · ${event.provider}.`);
      break;
    case "result":
      addResult(event.result);
      break;
    case "warning":
      report.warnings.push({url: event.url, message: event.message});
      updateStatus(event.message, true);
      break;
    case "fatal":
      report.status = "stopped";
      report.error = event.message;
      updateStatus(event.message, true);
      break;
    case "done":
      report.status = report.warnings.length || report.summary.errors ? "completed_with_errors" : "completed";
      if (report.warnings.length) {
        updateStatus(report.warnings.map(item => item.message).join(" "), true);
      } else if (report.summary.errors) {
        updateStatus("الفحص خلص. راجع تفاصيل الصور اللي حصل فيها خطأ.", true);
      } else {
        updateStatus("الفحص خلص. تقدر تنزّل ملف JSON.");
      }
      break;
  }
  if (!jsonPreview.hidden) jsonText.value = formatReport();
}

showKey.addEventListener("click", () => {
  const reveal = keyInput.type === "password";
  keyInput.type = reveal ? "text" : "password";
  showKey.textContent = reveal ? "إخفاء" : "إظهار";
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (submit.disabled) return;

  const mode = selectedMode();
  const body = JSON.stringify({
    provider: providerInput.value,
    mode,
    api_key: keyInput.value.trim(),
    fallbacks: [...fallbackList.children].map(row => ({
      provider: row.querySelector(".fallback-provider").value,
      api_key: row.querySelector(".fallback-key").value.trim(),
    })),
    start_page: Number(startingPage.value),
    page_count: Number(pageCount.value),
  });
  report = {
    mode,
    status: "running",
    pages_scanned: 0,
    summary: {articles: 0, extracted: 0, no_text: 0, errors: 0},
    warnings: [],
    results: [],
  };
  if (mode === "structured") Object.assign(report.summary, {opportunities: 0, no_opportunities: 0});
  successLabel.textContent = mode === "structured" ? "عمليات مستخرجة" : "نصوص مستخرجة";
  submit.disabled = true;
  providerInput.disabled = true;
  modeInput.disabled = true;
  fallbackControls.disabled = true;
  download.disabled = viewJson.disabled = true;
  exportReport.value = "";
  jsonPreview.hidden = true;
  viewJson.setAttribute("aria-expanded", "false");
  jsonText.value = copyStatus.textContent = "";
  list.replaceChildren();
  emptyState.hidden = false;
  articleCount.textContent = successCount.textContent = errorCount.textContent = number.format(0);
  progressBox.hidden = false;
  progress.removeAttribute("value");
  updateStatus("جاري قراءة صفحات المناقصات…");

  try {
    const response = await fetch("/api/scan", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      cache: "no-store",
      body,
    });
    if (!response.ok) {
      let error;
      if (response.headers.get("Content-Type")?.includes("application/json")) {
        error = (await response.json()).error;
      }
      throw new Error(error || "تعذّر بدء الفحص.");
    }

    const reader = response.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let pending = "";
    while (true) {
      const {value, done} = await reader.read();
      if (done) break;
      pending += decoder.decode(value, {stream: true});
      let end;
      while ((end = pending.indexOf("\n")) !== -1) {
        const line = pending.slice(0, end);
        pending = pending.slice(end + 1);
        if (line) applyEvent(JSON.parse(line));
      }
    }
    if (report.status === "running") throw new Error("الاتصال اتقطع قبل ما الفحص يخلص.");
  } catch (error) {
    report.status = "interrupted";
    report.error = error instanceof TypeError || error instanceof SyntaxError
      ? "تعذّر الاتصال بخدمة الفحص."
      : error.message;
    updateStatus(report.error, true);
  } finally {
    submit.disabled = false;
    providerInput.disabled = false;
    modeInput.disabled = false;
    fallbackControls.disabled = false;
    progressBox.hidden = true;
    download.disabled = viewJson.disabled = false;
    if (!jsonPreview.hidden) jsonText.value = formatReport();
  }
});

function formatReport() {
  if (report.mode === "structured") {
    const rows = report.results.flatMap(result => result.opportunities?.map(opportunity => opportunity.import_row) ?? []);
    return JSON.stringify(rows, null, 2) + "\n";
  }
  const snapshot = {...report, exported_at: new Date().toISOString()};
  return JSON.stringify(snapshot, null, 2) + "\n";
}

exportForm.addEventListener("submit", (event) => {
  if (download.disabled) {
    event.preventDefault();
    return;
  }
  exportReport.value = formatReport();
});

viewJson.addEventListener("click", () => {
  jsonPreview.hidden = !jsonPreview.hidden;
  viewJson.setAttribute("aria-expanded", String(!jsonPreview.hidden));
  if (!jsonPreview.hidden) {
    jsonText.value = formatReport();
    copyStatus.textContent = "";
  }
});

copyJson.addEventListener("click", () => copyText(jsonText, copyStatus, "تم نسخ JSON."));
