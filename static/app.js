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
const scanBy = document.querySelector("#scan-by");
const dateFields = document.querySelector("#date-fields");
const publicationDate = document.querySelector("#publication-date");
const dateHint = document.querySelector("#date-hint");
const showDateNotices = document.querySelector("#show-date-notices");
const dateScope = document.querySelector("#date-scope");
const noticeFields = document.querySelector("#notice-fields");
const selectedNotice = document.querySelector("#selected-notice");
const urlFields = document.querySelector("#url-fields");
const directUrl = document.querySelector("#direct-url");
const uploadFields = document.querySelector("#upload-fields");
const uploadScreenshot = document.querySelector("#upload-screenshot");
const noticeFile = document.querySelector("#notice-file");
const pageFields = document.querySelector("#page-fields");
const pageHint = document.querySelector("#page-hint");
const startingPage = document.querySelector("#start-page");
const pageCount = document.querySelector("#page-count");
const submit = document.querySelector("#submit-scan");
const download = document.querySelector("#download-results");
const downloadExcel = document.querySelector("#download-excel");
const downloadAmendments = document.querySelector("#download-amendments");
const amendmentsStatus = document.querySelector("#amendments-status");
const applicantSummary = document.querySelector("#applicant-summary");
const applicantSummaryRows = document.querySelector("#applicant-summary-rows");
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
const resumeScan = document.querySelector("#resume-scan");
const stopScan = document.querySelector("#stop-scan");
const retryErrors = document.querySelector("#retry-errors");
const archive = document.querySelector("#archive-notices");
const archiveTitle = document.querySelector("#archive-title");
const archiveList = document.querySelector("#archive-list");
const emptyState = document.querySelector("#empty-state");
const list = document.querySelector("#result-list");
const articleCount = document.querySelector("#article-count");
const successCount = document.querySelector("#success-count");
const successLabel = document.querySelector("#success-label");
const errorCount = document.querySelector("#error-count");
const number = new Intl.NumberFormat("ar-EG");
const dateFormat = new Intl.DateTimeFormat("ar-EG", {dateStyle: "long", timeZone: "UTC"});
const providerNames = Object.fromEntries([...providerInput.options].map(option => [option.value, option.textContent]));
const statusLabels = {ok: "تم استخراج النص", no_text: "لا يوجد نص مؤهل", no_opportunities: "لا توجد مناقصات أو ممارسات", partial: "استخراج جزئي", error: "خطأ في الفحص"};
const appRoot = form.dataset.appRoot;
const savedJobKey = appRoot === "/" ? "hot-information-scan-job" : `hot-information-scan-job:${appRoot}`;
const retryableScanStatuses = new Set([408, 429, 500, 502, 503, 504]);
let report;
let scanJob;
let archiveDate;
let archiveRequest;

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

function updateScanSelection() {
  const byDate = scanBy.value === "date";
  const byPages = scanBy.value === "pages";
  const byUrl = scanBy.value === "url";
  const byFile = scanBy.value === "file";
  const singleNotice = byDate && dateScope.value === "notice";
  dateFields.hidden = !byDate;
  pageFields.hidden = pageHint.hidden = !byPages;
  urlFields.hidden = !byUrl;
  uploadFields.hidden = !byFile;
  directUrl.disabled = !byUrl || submit.disabled;
  noticeFile.disabled = !byFile || submit.disabled;
  uploadScreenshot.disabled = submit.disabled;
  directUrl.required = byUrl;
  noticeFile.required = byFile;
  publicationDate.disabled = dateScope.disabled = !byDate || submit.disabled;
  noticeFields.hidden = !singleNotice;
  selectedNotice.required = singleNotice;
  selectedNotice.disabled = !singleNotice || submit.disabled || archiveDate !== publicationDate.value;
  startingPage.disabled = pageCount.disabled = !byPages || submit.disabled;
  dateHint.textContent = publicationDate.value
    ? `${formattedDate(publicationDate.value)} · توقيت القاهرة`
    : "اختاري تاريخ النشر بتوقيت القاهرة.";
}

function formattedDate(day) {
  return dateFormat.format(new Date(`${day}T00:00:00Z`));
}

function cancelArchiveRequest() {
  archiveRequest?.abort();
  archiveRequest = null;
}

function changeDateSelection() {
  if (archiveRequest) status.hidden = true;
  cancelArchiveRequest();
  if (archiveDate !== publicationDate.value) {
    archiveDate = undefined;
    selectedNotice.replaceChildren(new Option("اختاري إعلان من اليوم", ""));
    archive.hidden = true;
  }
  updateScanSelection();
  if (report) updateAmendmentExport();
  if (scanBy.value === "date" && dateScope.value === "notice"
      && archiveDate !== publicationDate.value && publicationDate.validity.valid) {
    loadDateNotices();
  }
}

scanBy.addEventListener("change", changeDateSelection);
uploadScreenshot.addEventListener("click", () => {
  scanBy.value = "file";
  changeDateSelection();
  noticeFile.click();
});

document.addEventListener("paste", (event) => {
  if (submit.disabled || !event.clipboardData) return;
  const image = Array.from(event.clipboardData.files)
    .find(file => ["image/png", "image/jpeg", "image/webp"].includes(file.type));
  if (!image) return;
  event.preventDefault();
  scanBy.value = "file";
  changeDateSelection();
  const transfer = new DataTransfer();
  transfer.items.add(image);
  noticeFile.files = transfer.files;
  noticeFile.dispatchEvent(new Event("change", {bubbles: true}));
  noticeFile.focus();
  noticeFile.reportValidity();
});

noticeFile.addEventListener("change", () => {
  const tooLarge = noticeFile.files[0]?.size > Number(noticeFile.dataset.maxBytes);
  noticeFile.setCustomValidity(tooLarge ? "الحد الأقصى لملف الإعلان 12 ميجابايت." : "");
});
publicationDate.addEventListener("input", changeDateSelection);
dateScope.addEventListener("change", changeDateSelection);
updateScanSelection();

function updateStatus(text, isError = false) {
  status.hidden = false;
  status.classList.toggle("problem", isError);
  status.textContent = text;
}

function renderArchive(day, notices, chosenUrl = archiveDate === day ? selectedNotice.value : "") {
  const scopeLabels = {tender: "العنوان يشير لمناقصة", practice: "العنوان يشير لممارسة",
    mixed: "مذكور مزايدة · الصورة قيد التحقق", unverified: "النوع يتحدد من الصورة"};
  archiveTitle.textContent = `إعلانات ${formattedDate(day)} (${number.format(notices.length)})`;
  archiveList.replaceChildren(...notices.map(notice => {
    const item = document.createElement("li");
    const link = document.createElement("a");
    const type = document.createElement("span");
    link.href = notice.article_url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.textContent = notice.title;
    type.className = "hint";
    type.textContent = scopeLabels[notice.scope] ?? "";
    item.append(link, type);
    return item;
  }));
  archive.hidden = !notices.length;
  archive.open = Boolean(notices.length);
  if (notices.length) emptyState.hidden = true;
  archiveDate = day;
  selectedNotice.replaceChildren(new Option(notices.length ? "اختاري إعلان من اليوم" : "مفيش إعلانات في اليوم ده", ""),
    ...notices.map(notice => new Option(notice.title, notice.article_url)));
  selectedNotice.value = notices.some(notice => notice.article_url === chosenUrl) ? chosenUrl : "";
  updateScanSelection();
}

function emptyDateMessage(day) {
  return `مفيش إعلانات في أرشيف يوم ${formattedDate(day)}.`;
}

async function loadDateNotices(manual = false) {
  if (submit.disabled || scanBy.value !== "date" || !publicationDate.reportValidity()) return;
  const day = publicationDate.value;
  cancelArchiveRequest();
  const request = new AbortController();
  archiveRequest = request;
  const timeout = setTimeout(() => request.abort(), 20000);
  updateStatus(`جاري جلب إعلانات ${formattedDate(day)}…`);
  try {
    const response = await fetch(`${appRoot}api/notices?publication_date=${encodeURIComponent(day)}`, {
      cache: "no-store", signal: request.signal,
    });
    const payload = await response.json();
    if (archiveRequest !== request) return;
    if (!response.ok) throw new ScanRequestError(payload.error);
    if (payload.publication_date !== day || !Array.isArray(payload.notices)) throw new ScanRequestError();
    if (manual && report?.publication_date !== day) {
      resetResults(selectedMode());
      report.publication_date = day;
      report.status = "listed";
      scanJob = null;
      saveScanJob();
    }
    if (manual && report.status === "listed") articleCount.textContent = number.format(payload.notices.length);
    renderArchive(day, payload.notices);
    if (payload.notices.length) status.hidden = true;
    else updateStatus(emptyDateMessage(day));
  } catch (error) {
    if (archiveRequest === request) {
      updateStatus(error instanceof ScanRequestError && error.message ? error.message : "تعذّر جلب إعلانات التاريخ. جرّبي تاني.", true);
    }
  } finally {
    clearTimeout(timeout);
    if (archiveRequest === request) archiveRequest = null;
  }
}

showDateNotices.addEventListener("click", () => loadDateNotices(true));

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
  item.append(title, description);
  if (opportunity.amendment_source_note) {
    const note = document.createElement("p");
    note.className = "hint";
    note.textContent = opportunity.amendment_source_note;
    item.append(note);
  }
  item.append(copy, feedback, cell);
  return item;
}

function countResult(result) {
  if (result.status === "ok" || result.status === "partial") report.summary.extracted += 1;
  if (result.status === "error" || result.status === "partial") report.summary.errors += 1;
  if (result.status === "no_text") report.summary.no_text += 1;
  if (report.mode === "structured") {
    const opportunities = result.opportunities ?? [];
    report.summary.opportunities += opportunities.length;
    report.summary.import_ready += opportunities.filter(opportunity => opportunity.import_ready !== false).length;
    report.summary.amendments += opportunities.filter(opportunity => opportunity.amendment).length;
    if (result.status === "no_opportunities") report.summary.no_opportunities += 1;
  }
}

function renderResultCounters() {
  if (report.mode === "structured") {
    download.disabled = downloadExcel.disabled = viewJson.disabled = report.summary.import_ready === 0;
  }
  successCount.textContent = number.format(report.summary.opportunities ?? report.summary.extracted);
  errorCount.textContent = number.format(report.summary.errors);
}

function renderResult(result) {
  const details = document.createElement("details");
  const summary = document.createElement("summary");
  const label = document.createElement("span");
  details.className = "result";
  details.open = result.status === "error" || result.status === "partial";
  summary.textContent = result.title + " ";
  label.textContent = result.opportunities?.length
    ? `عدد العمليات ${number.format(result.opportunities.length)}${result.status === "partial" ? " · استخراج جزئي" : ""}`
    : statusLabels[result.status];
  summary.append(label);
  details.append(summary);

  for (const issue of result.issues ?? []) {
    const message = document.createElement("p");
    message.textContent = issue;
    details.append(message);
  }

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
  return details;
}

function addResult(result) {
  report.results.push(result);
  emptyState.hidden = true;
  countResult(result);
  renderResultCounters();
  if (result.opportunities?.length) updateApplicantSummary(result.opportunities);
  list.append(renderResult(result));
}

function replaceResult(targetId, results) {
  const index = report.results.findIndex(result => result.result_id === targetId);
  if (index === -1) return;
  report.results.splice(index, 1, ...results);
  list.children[index].replaceWith(...results.map(renderResult));
  Object.assign(report.summary, {extracted: 0, errors: 0, no_text: 0});
  if (report.mode === "structured") {
    Object.assign(report.summary, {opportunities: 0, import_ready: 0, amendments: 0, no_opportunities: 0, applicant_categories: {}});
    const opportunities = report.results.flatMap(result => result.opportunities ?? []);
    updateApplicantSummary(opportunities);
    applicantSummary.hidden = opportunities.length === 0;
  }
  report.results.forEach(countResult);
  renderResultCounters();
}

function updateApplicantSummary(opportunities) {
  const counts = report.summary.applicant_categories;
  for (const opportunity of opportunities) {
    const category = opportunity.import_row["Eligible Applicant Category"];
    counts[category] = (counts[category] ?? 0) + 1;
  }
  applicantSummaryRows.replaceChildren();
  for (const [category, count] of Object.entries(counts).sort(([left], [right]) => left.localeCompare(right))) {
    const row = document.createElement("tr");
    const label = document.createElement("td");
    const total = document.createElement("td");
    label.dir = "ltr";
    label.textContent = category;
    total.textContent = number.format(count);
    row.append(label, total);
    applicantSummaryRows.append(row);
  }
  applicantSummary.hidden = false;
}

function applyEvent(event) {
  switch (event.type) {
    case "start": {
      const {type, ...metadata} = event;
      Object.assign(report, metadata);
      stopScan.hidden = !metadata.can_stop;
      if (metadata.direct_url) {
        scanBy.value = "url";
        directUrl.value = metadata.direct_url;
        updateScanSelection();
      } else if (metadata.upload_name) {
        scanBy.value = "file";
        updateScanSelection();
      } else if (metadata.publication_date) {
        scanBy.value = "date";
        publicationDate.value = metadata.publication_date;
        dateScope.value = metadata.notice_url ? "notice" : "day";
        updateScanSelection();
      } else if (metadata.start_page) {
        scanBy.value = "pages";
        startingPage.value = metadata.start_page;
        pageCount.value = metadata.pages_requested;
        updateScanSelection();
      }
      if (report.mode === "raw") download.disabled = viewJson.disabled = false;
      break;
    }
    case "discovered":
      report.pages_scanned = event.pages;
      report.summary.articles = event.total;
      articleCount.textContent = number.format(event.total);
      progress.max = Math.max(1, event.total);
      progress.value = 0;
      if (report.publication_date && Array.isArray(event.notices)) {
        renderArchive(report.publication_date, event.notices, report.notice_url);
      }
      break;
    case "progress":
      progress.value = event.current;
      updateStatus(`جاري فحص إعلان ${number.format(event.current)} من ${number.format(report.summary.articles)} · ${event.title}`);
      break;
    case "provider_wait":
      updateStatus(`${event.reason} هنستنى ${number.format(event.seconds)} ثانية قبل المحاولة الجاية.`);
      break;
    case "failover":
      updateStatus(`${event.reason} جاري المحاولة بالمزوّد رقم ${number.format(event.position)} · ${event.provider}.`);
      break;
    case "result":
      addResult(event.result);
      break;
    case "retry_start":
      report.retrying = true;
      report.status = "running";
      stopScan.hidden = false;
      progress.max = event.total;
      progress.value = 0;
      break;
    case "retry_progress":
      progress.value = event.current;
      updateStatus(`جاري إعادة فحص حالة ${number.format(event.current)} من ${number.format(event.total)} · ${event.title}`);
      break;
    case "retry_result":
      replaceResult(event.target_id, event.results);
      break;
    case "warning":
      report.warnings.push({url: event.url, message: event.message});
      updateStatus(event.message, true);
      break;
    case "fatal":
      if (!report.retrying) report.initialScanIncomplete = true;
      report.retrying = false;
      report.status = "stopped";
      report.error = event.message;
      updateStatus(event.message, true);
      break;
    case "stopped":
      if (!report.retrying) report.initialScanIncomplete = true;
      report.retrying = false;
      report.status = "stopped";
      stopScan.hidden = true;
      updateStatus(report.summary.extracted
        ? "تم إيقاف الفحص. تقدري تنزّلي النتائج اللي خلصت."
        : "تم إيقاف الفحص.");
      break;
    case "done":
      report.retrying = false;
      report.status = report.warnings.length || report.summary.errors || report.initialScanIncomplete ? "completed_with_errors" : "completed";
      if (report.warnings.length) {
        updateStatus(report.warnings.map(item => item.message).join(" "), true);
      } else if (report.summary.errors) {
        updateStatus("الفحص خلص. راجع تفاصيل الصور اللي حصل فيها خطأ.", true);
      } else if (report.initialScanIncomplete) {
        updateStatus("اتراجعت الأخطاء المتاحة. الفحص الأول وقف قبل ما يخلص كل الإعلانات.", true);
      } else if ((report.mode === "structured" || report.publication_date)
          && report.summary.articles && !(report.summary.opportunities ?? report.summary.extracted)) {
        updateStatus("تم فحص الصور، ومفيش مناقصات أو ممارسات للتنزيل في الاختيار ده.");
      } else if (!report.summary.articles) {
        download.disabled = viewJson.disabled = false;
        updateStatus(report.publication_date
          ? emptyDateMessage(report.publication_date)
          : "مفيش مناقصات أو ممارسات مؤهلة في الصفحات المختارة.");
      } else if (report.summary.amendments && !report.summary.import_ready) {
        updateStatus("الفحص خلص. تقدري تنزّلي ملف التأجيلات والاستدراكات.");
      } else {
        updateStatus("الفحص خلص. تقدر تنزّل ملف JSON.");
      }
      break;
  }
  updateAmendmentExport();
  if (!jsonPreview.hidden) jsonText.value = formatReport();
}

function updateAmendmentExport() {
  const count = report?.summary.amendments ?? 0;
  const differentDate = scanBy.value === "date" && report?.publication_date !== publicationDate.value;
  const matchesSelection = report?.mode === "structured" && !differentDate && report.status !== "listed";
  const incomplete = matchesSelection && ["completed_with_errors", "stopped", "interrupted"].includes(report.status);
  const available = matchesSelection && count > 0;
  downloadAmendments.hidden = downloadAmendments.disabled = !available;
  amendmentsStatus.hidden = !available && !incomplete;
  if (available) {
    amendmentsStatus.textContent = `عدد نتائج ملف التأجيلات والاستدراكات وإعادة الطرح ${number.format(count)}.`
      + (incomplete ? " الفحص فيه إعلانات لسه محتاجة مراجعة." : "");
  } else if (incomplete) {
    amendmentsStatus.textContent = "الفحص مش كامل. راجعي الإعلانات اللي ما اتفحصتش قبل التأكد من نتيجة اليوم.";
  } else {
    amendmentsStatus.textContent = "";
  }
  return available;
}

showKey.addEventListener("click", () => {
  const reveal = keyInput.type === "password";
  keyInput.type = reveal ? "text" : "password";
  showKey.textContent = reveal ? "إخفاء" : "إظهار";
});

function resetResults(mode) {
  report = {
    mode,
    status: "running",
    pages_scanned: 0,
    summary: {articles: 0, extracted: 0, no_text: 0, errors: 0},
    warnings: [],
    results: [],
  };
  if (mode === "structured") Object.assign(report.summary, {
    opportunities: 0, import_ready: 0, amendments: 0, no_opportunities: 0, applicant_categories: {},
  });
  successLabel.textContent = mode === "structured" ? "عمليات مستخرجة" : "نصوص مستخرجة";
  download.disabled = downloadExcel.disabled = viewJson.disabled = true;
  updateAmendmentExport();
  exportReport.value = "";
  jsonPreview.hidden = true;
  archive.hidden = true;
  archiveList.replaceChildren();
  stopScan.hidden = resumeScan.hidden = retryErrors.hidden = true;
  applicantSummary.hidden = true;
  applicantSummary.open = false;
  applicantSummaryRows.replaceChildren();
  viewJson.setAttribute("aria-expanded", "false");
  jsonText.value = copyStatus.textContent = "";
  list.replaceChildren();
  emptyState.hidden = false;
  articleCount.textContent = successCount.textContent = errorCount.textContent = number.format(0);
  progress.removeAttribute("value");
}

function saveScanJob() {
  try {
    if (scanJob) {
      sessionStorage.setItem(savedJobKey, JSON.stringify({id: scanJob.id, mode: report.mode}));
    } else {
      sessionStorage.removeItem(savedJobKey);
    }
  } catch {
    // The active page can still follow its scan if browser storage is unavailable.
  }
}

function restoreScan() {
  let saved;
  try {
    saved = JSON.parse(sessionStorage.getItem(savedJobKey));
  } catch {
    return;
  }
  if (!saved || typeof saved.id !== "string" || !/^[a-f0-9]{32}$/.test(saved.id)
    || !["raw", "structured"].includes(saved.mode)) return;
  resetResults(saved.mode);
  scanJob = {id: saved.id, after: 0};
  followScan();
}

class ScanRequestError extends Error {
  constructor(message, statusCode = 0) {
    super(message);
    this.statusCode = statusCode;
  }
}

function delay(milliseconds) {
  return new Promise(resolve => setTimeout(resolve, milliseconds));
}

async function requestScan(body, retry = false) {
  const path = `${appRoot}api/scan-jobs/${scanJob.id}`;
  const url = body ? (retry ? `${path}/retry` : path) : `${path}?after=${scanJob.after}`;
  let lastError;
  for (const pause of [0, 1000, 3000, 6000]) {
    if (pause) {
      updateStatus("الاتصال بخدمة الفحص انقطع مؤقتًا. جاري إعادة الاتصال…");
      await delay(pause);
    }
    try {
      const response = await fetch(url, {
        method: body ? "POST" : "GET",
        headers: typeof body === "string" ? {"Content-Type": "application/json"} : {},
        cache: "no-store",
        signal: AbortSignal.timeout(body instanceof FormData ? 45000 : 12000),
        body,
      });
      if (response.redirected || response.status === 401 || response.status === 403) {
        throw new ScanRequestError("تعذّر الوصول للموقع. افتح رابط المعاينة من حسابك وحاول تتابع الفحص.", 401);
      }
      const data = response.headers.get("Content-Type")?.includes("application/json")
        ? await response.json() : null;
      if (!response.ok) {
        const message = response.status === 404 ? "الفحص السابق مش متاح. ابدأ فحص جديد." : "خدمة الفحص مش متاحة مؤقتًا.";
        throw new ScanRequestError(data?.error || message, response.status);
      }
      if (body ? data?.accepted !== true : !Array.isArray(data?.events) ||
        data.next !== scanJob.after + data.events.length || typeof data.done !== "boolean") {
        throw new ScanRequestError("خدمة الفحص رجّعت ردّ غير متوقع.");
      }
      if (pause) updateStatus("تم الاتصال. جاري متابعة الفحص…");
      return data;
    } catch (error) {
      if (error instanceof ScanRequestError && error.statusCode && !retryableScanStatuses.has(error.statusCode)) {
        throw error;
      }
      lastError = error;
    }
  }
  if (lastError instanceof ScanRequestError) throw lastError;
  throw new ScanRequestError("تعذّر متابعة الفحص. اضغط «متابعة الفحص» لإعادة الاتصال.");
}

async function followScan(body, retry = false) {
  cancelArchiveRequest();
  submit.disabled = providerInput.disabled = modeInput.disabled = fallbackControls.disabled = scanBy.disabled = true;
  showDateNotices.disabled = true;
  stopScan.hidden = !report.can_stop;
  updateScanSelection();
  resumeScan.hidden = retryErrors.hidden = true;
  progressBox.hidden = false;
  report.status = "running";
  delete report.error;
  updateStatus(retry ? "جاري إعادة فحص الأخطاء فقط…" : body ? "جاري قراءة إعلانات المناقصات…" : "جاري متابعة الفحص…");

  try {
    if (body) await requestScan(body, retry);
    while (true) {
      const snapshot = await requestScan();
      snapshot.events.forEach(applyEvent);
      scanJob.after = snapshot.next;
      if (snapshot.done) break;
      if (!snapshot.events.length) await delay(1500);
    }
    if (report.status === "running") {
      report.status = "interrupted";
      report.error = "الفحص وقف قبل ما يكتمل.";
      updateStatus(report.error, true);
    }
  } catch (error) {
    report.status = "interrupted";
    report.error = error instanceof ScanRequestError ? error.message : "حصل خطأ أثناء عرض النتائج.";
    if (error.statusCode === 404 || (!retry && [400, 413, 422].includes(error.statusCode))) {
      scanJob = null;
      saveScanJob();
    }
    resumeScan.hidden = !scanJob;
    updateStatus(report.error, true);
  } finally {
    submit.disabled = providerInput.disabled = modeInput.disabled = fallbackControls.disabled = scanBy.disabled = false;
    showDateNotices.disabled = false;
    stopScan.hidden = !(scanJob && report.can_stop && report.status === "interrupted");
    updateScanSelection();
    progressBox.hidden = true;
    retryErrors.hidden = !scanJob || !report.summary.errors;
    updateAmendmentExport();
    if (!jsonPreview.hidden) jsonText.value = formatReport();
  }
}

function scanCredentials() {
  return {
    provider: providerInput.value,
    api_key: keyInput.value.trim(),
    fallbacks: [...fallbackList.children].map(row => ({
      provider: row.querySelector(".fallback-provider").value,
      api_key: row.querySelector(".fallback-key").value.trim(),
    })),
  };
}

function newJobId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, "0")).join("");
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  if (submit.disabled) return;

  const mode = selectedMode();
  const byFile = scanBy.value === "file";
  let selection = {};
  if (scanBy.value === "date") selection = {publication_date: publicationDate.value};
  if (scanBy.value === "pages") selection = {start_page: Number(startingPage.value), page_count: Number(pageCount.value)};
  if (scanBy.value === "url") selection = {direct_url: directUrl.value.trim()};
  if (selection.publication_date && dateScope.value === "notice") {
    if (archiveDate !== publicationDate.value || !selectedNotice.value) {
      updateStatus("اختاري إعلان من قائمة إعلانات اليوم الأول.", true);
      return;
    }
    selection.notice_url = selectedNotice.value;
  }
  const settings = JSON.stringify({
    ...scanCredentials(),
    mode,
    ...selection,
  });
  let body = settings;
  if (byFile) {
    if (!noticeFile.files[0]) return;
    body = new FormData();
    body.append("settings", settings);
    body.append("notice_file", noticeFile.files[0]);
  }
  resetResults(mode);
  const id = newJobId();
  scanJob = {id, after: 0};
  saveScanJob();
  followScan(body);
});

retryErrors.addEventListener("click", () => {
  if (!scanJob || submit.disabled || !report.summary.errors || !keyInput.reportValidity()) return;
  const body = JSON.stringify({...scanCredentials(), retry_token: newJobId(), after: scanJob.after});
  followScan(body, true);
});

resumeScan.addEventListener("click", () => {
  if (scanJob && !submit.disabled) followScan();
});

stopScan.addEventListener("click", async () => {
  if (!scanJob || stopScan.disabled) return;
  const job = scanJob;
  stopScan.disabled = true;
  try {
    const response = await fetch(`${appRoot}api/scan-jobs/${job.id}`, {
      method: "DELETE", cache: "no-store", signal: AbortSignal.timeout(12000),
    });
    if (!response.ok || (await response.json()).accepted !== true) throw new ScanRequestError();
    if (scanJob === job && report.status === "interrupted" && !submit.disabled) followScan();
    else if (scanJob === job && report.status === "running") updateStatus("جاري إيقاف الفحص…");
  } catch {
    if (scanJob === job && !stopScan.hidden) updateStatus("تعذّر إرسال طلب الإيقاف. جرّبي تاني.", true);
  } finally {
    stopScan.disabled = false;
  }
});

function formatReport(amendmentsOnly = false) {
  if (report.mode === "structured") {
    const rows = report.results.flatMap(result => (result.opportunities ?? [])
      .filter(opportunity => amendmentsOnly ? opportunity.amendment : opportunity.import_ready !== false)
      .map(opportunity => amendmentsOnly ? (opportunity.amendment_row ?? opportunity.import_row) : opportunity.import_row));
    return JSON.stringify(rows, null, 2) + "\n";
  }
  const snapshot = {...report, exported_at: new Date().toISOString()};
  return JSON.stringify(snapshot, null, 2) + "\n";
}

exportForm.addEventListener("submit", (event) => {
  const amendmentsOnly = event.submitter === downloadAmendments;
  const canDownload = amendmentsOnly ? updateAmendmentExport()
    : !(event.submitter === downloadExcel ? downloadExcel : download).disabled;
  if (!canDownload) {
    event.preventDefault();
    return;
  }
  exportReport.value = formatReport(amendmentsOnly);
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
restoreScan();
