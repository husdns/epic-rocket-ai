"use strict";
/* EPIC ROCKET AI: Arabic RTL screenshot-analysis page.
 * Flow: choose screenshots -> OCR draft (/api/images/analyze, saves nothing) -> review & correct ->
 * server validation (/api/images/review) -> confirm (/api/images/confirm, saves UNVERIFIED rounds).
 * Nothing is guessed in the browser either: empty stays empty until the user types a value. */

const $ = (id) => document.getElementById(id);
function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "text") e.textContent = v;
    else if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (v === true) e.setAttribute(k, "");
    else e.setAttribute(k, v);
  }
  for (const k of kids.flat()) if (k !== null && k !== undefined) e.append(k);
  return e;
}
const LIMITS = { files: 10, fileBytes: 10 * 1024 * 1024, totalBytes: 40 * 1024 * 1024, types: ["image/png", "image/jpeg", "image/webp"] };
const fmtX = (v, d = 2) => (v === null || v === undefined || !isFinite(v) ? "—" : `${Number(v).toFixed(d)}×`);
const fmtP = (p, d = 1) => (p === null || p === undefined ? "—" : `${(p * 100).toFixed(d)}%`);
const fmtN = (v, d = 2) => (v === null || v === undefined ? "—" : Number(v).toLocaleString("en-US", { maximumFractionDigits: d }));
const num = (s) => el("span", { class: "num", text: s });

function toast(msg, kind = "info") {
  const t = el("div", { class: `toast ${kind}`, text: msg, role: kind === "error" ? "alert" : "status" });
  $("toast").append(t);
  setTimeout(() => t.remove(), kind === "error" ? 8000 : 4500);
}
async function api(method, path, body) {
  const opts = { method, headers: {} };
  if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
  let res;
  try { res = await fetch(path, opts); } catch { throw new Error("تعذّر الاتصال بخادم EPIC ROCKET AI."); }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const e = new Error(typeof data.detail === "string" ? data.detail : `فشل الطلب (${res.status})`);
    e.status = res.status; e.data = data; throw e;
  }
  return data;
}
async function busy(btn, fn) {
  const old = btn.disabled; btn.disabled = true;
  try { return await fn(); } catch (e) { toast(e.message, "error"); } finally { btn.disabled = old; }
}

// ------------------------------------------------------------------ texts
const FLAG_AR = {
  unreadable: "تعذّرت قراءة المضاعف. أدخله يدوياً.",
  ambiguous_separator: "الفاصل العشري غير واضح. اختر القيمة الصحيحة أو اكتبها.",
  below_one: "قُرئت قيمة أقل من 1.00×، وهذا مستحيل. صحّحها.",
  above_max: "قُرئت قيمة أكبر من 1,000,000×. صحّحها.",
  low_confidence: "ثقة القراءة الآلية منخفضة. قارن القيمة بالصورة.",
  ocr_chars_corrected: "حُوِّلت أحرف متشابهة (مثل O إلى 0 أو l إلى 1). تحقّق من القيمة.",
  no_decimal_point: "لم تظهر فاصلة عشرية. تحقّق من القيمة.",
  unusual_precision: "قُرئت أكثر من خانتين عشريتين. تحقّق من القيمة.",
  merged_text: "قُرئ رقم الجولة والوقت كنص واحد، فالفصل بينهما غير مؤكد.",
  ambiguous_date: "التاريخ قد يكون يوم/شهر أو شهر/يوم. اختر التاريخ الصحيح.",
  possibly_live_round: "أكبر بكثير من بقية المضاعفات: غالباً الجولة الجارية وليست جولة مكتملة. مستبعدة ما لم تضمّنها.",
};
const BLOCKING = new Set(["unreadable", "ambiguous_separator", "below_one", "above_max"]);
const ISSUE_AR = {
  missing_multiplier: "أدخل المضاعف النهائي (تعذّرت قراءته).",
  invalid_multiplier: "المضاعف يجب أن يكون رقماً من 1.00 إلى 1,000,000.",
  needs_review: "قيمة مبنية على قراءة غير مؤكدة: صحّحها أو ضع «تم التحقق» بعد مقارنتها بالصورة.",
  invalid_round_id: "رقم الجولة يقبل الحروف والأرقام و _ - : # . (حتى 64 حرفاً).",
  duplicate_stored: "رقم الجولة هذا محفوظ مسبقاً. استبعد الصف.",
  duplicate_in_batch: "رقم الجولة مكرر في هذه الدفعة. استبعد أحد الصفين.",
  possible_duplicate: "تكرر نهاية اللقطة السابقة (لقطات متداخلة؟). استبعدها، أو ضع «تم التحقق» إن كانت جولات جديدة فعلاً.",
  possible_duplicate_stored: "تكرر آخر الجولات المحفوظة. استبعدها، أو ضع «تم التحقق» إن كانت جولات جديدة فعلاً.",
  invalid_date: "التاريخ غير صحيح.",
  invalid_time: "الوقت يجب أن يكون HH:MM أو HH:MM:SS.",
  future_time: "هذا الطابع الزمني في المستقبل.",
  time_without_date: "الوقت معروف دون تاريخ: لن يُخزَّن طابع زمني ما لم تضف التاريخ.",
  date_without_time: "التاريخ معروف دون وقت: لن يُخزَّن طابع زمني ما لم تضف الوقت.",
  out_of_order: "هذا الطابع الزمني أقدم من الصف السابق. تحقّق من الترتيب.",
  older_than_stored: "أقدم من أحدث جولة محفوظة؛ ستُضاف بعدها، ما يؤثر في تحليل السلاسل.",
  order_not_confirmed: "حدّد ترتيب الجولات داخل اللقطات، وأكّد أن اللقطات مرتبة من الأقدم إلى الأحدث.",
  nothing_selected: "لم يُحدَّد أي صف للحفظ.",
  image_already_imported: "بعض هذه اللقطات استُوردت من قبل؛ جولاتها غالباً محفوظة.",
};
const SOURCE_AR = { image: "صورة", manual: "يدوي", csv: "CSV", feed: "تغذية معتمدة", synthetic: "اصطناعي" };
const MODEL_AR = {
  historical_all: "التوزيع التاريخي الكامل", theoretical: "النموذج النظري (هامش المنزل)",
  recent_window: "نافذة الجولات الأخيرة", streak_conditional: "مشروط بالسلسلة الحالية",
  volatility_conditional: "مشروط بالتقلب الأخير",
};
const VERDICT_AR = {
  insufficient_data: "عدد الجولات المقيَّمة خارج العيّنة قليل جداً للحكم على ما إذا كانت الجولات السابقة تحمل أي معلومات. اعتبر التقدير مجرد التوزيع التاريخي.",
  consistent_with_independence: "البيانات متسقة مع جولات عشوائية مستقلة: النماذج التي تعتمد على الجولات السابقة (السلاسل، التقلب، الجولات الأخيرة) لم تتفوق على التوزيع التاريخي في الاختبار خارج العيّنة، واختبار التتابعات لم يجد اعتماداً. الجولات السابقة لا تتنبأ بشكل موثوق بالجولة التالية؛ التقدير هو فعلياً التوزيع طويل المدى.",
  possible_structure: "ظهرت بعض المؤشرات على نمط ما، لكن مع تعدد الاختبارات قد يكون ذلك صدفة. تحقّق منه على جولات جديدة قبل الاعتماد عليه؛ اللعبة العادلة مصممة بحيث لا تحمل الجولات السابقة أي معلومات.",
};

// ------------------------------------------------------------------ state
const state = { files: [], images: [], rows: [], order: null, report: null, dirty: true, activeKey: null,
  previewIndex: 0, engine: null, hist: { offset: 0, rows: [] } };
let seq = 0;
const newKey = (p) => `${p}${++seq}`;

// ------------------------------------------------------------------ 1. upload
async function loadOcrStatus() {
  try {
    const st = await api("GET", "/api/images/status");
    state.engine = st;
    const tag = $("ocr-status");
    if (st.available) { tag.className = "status-tag tag-good"; tag.textContent = `● محرك القراءة جاهز: ${st.engine}`; }
    else { tag.className = "status-tag tag-warn"; tag.textContent = "! محرك القراءة الآلية غير مثبت — الإدخال اليدوي متاح"; tag.title = st.message || ""; }
  } catch (e) { $("ocr-status").textContent = "تعذّر فحص محرك القراءة"; }
}

function addFiles(list) {
  const incoming = [...list];
  let total = state.files.reduce((s, f) => s + f.size, 0);
  for (const f of incoming) {
    if (state.files.length >= LIMITS.files) { toast(`الحد الأقصى ${LIMITS.files} صور في كل تحليل.`, "error"); break; }
    if (!LIMITS.types.includes(f.type)) { toast(`«${f.name}» ليست صورة PNG أو JPEG أو WEBP.`, "error"); continue; }
    if (f.size > LIMITS.fileBytes) { toast(`«${f.name}» أكبر من 10 ميغابايت.`, "error"); continue; }
    if (total + f.size > LIMITS.totalBytes) { toast("مجموع الصور يتجاوز 40 ميغابايت.", "error"); break; }
    total += f.size;
    const item = { id: newKey("f"), name: f.name, size: f.size, dataUrl: null };
    state.files.push(item);
    const r = new FileReader();
    r.onload = () => { item.dataUrl = r.result; renderPreviews(); };
    r.onerror = () => { toast(`تعذّرت قراءة «${f.name}».`, "error"); state.files = state.files.filter((x) => x !== item); renderPreviews(); };
    r.readAsDataURL(f);           // data: URL (allowed by the page's CSP); also what is uploaded
  }
  renderPreviews();
}

function renderPreviews() {
  const box = $("previews");
  box.replaceChildren(...state.files.map((f, i) => {
    const img = state.images.find((x) => x.fileId === f.id);
    return el("div", { class: `thumb${img && !img.ok ? " error" : ""}` },
      el("span", { class: "badge", text: String(i + 1) }),
      f.dataUrl ? el("img", { src: f.dataUrl, alt: `لقطة ${i + 1}` }) : el("div", { class: "empty", text: "جارٍ التحميل…", style: "height:150px" }),
      el("div", { class: "meta" }, el("div", { class: "name", text: f.name, title: f.name }),
        el("div", { text: `${(f.size / 1024).toFixed(0)} KB${img && img.ok ? ` · ${img.items} جولة مكتشفة` : ""}` })),
      img && !img.ok ? el("div", { class: "err", text: img.error }) : null,
      el("div", { class: "tools" },
        el("button", { type: "button", text: "▲ أقدم", title: "انقل إلى الأقدم", disabled: i === 0 || state.images.length ? true : null, onclick: () => moveFile(i, -1) }),
        el("button", { type: "button", text: "▼ أحدث", title: "انقل إلى الأحدث", disabled: i === state.files.length - 1 || state.images.length ? true : null, onclick: () => moveFile(i, 1) }),
        el("button", { type: "button", class: "danger", text: "✕", title: "إزالة", "aria-label": `إزالة ${f.name}`, disabled: state.images.length ? true : null, onclick: () => removeFile(i) })));
  }));
  const ready = state.files.length && state.files.every((f) => f.dataUrl);
  $("btn-analyze").disabled = !ready || !!state.images.length || !(state.engine && state.engine.available);
  $("btn-clear").disabled = !state.files.length && !state.rows.length;
}
function moveFile(i, d) { const j = i + d; [state.files[i], state.files[j]] = [state.files[j], state.files[i]]; renderPreviews(); }
function removeFile(i) { state.files.splice(i, 1); renderPreviews(); }

async function analyze() {
  const btn = $("btn-analyze");
  await busy(btn, async () => {
    $("analyze-progress").textContent = `جارٍ تحليل ${state.files.length} صورة… قد يستغرق ذلك بضع ثوانٍ لكل صورة.`;
    const res = await api("POST", "/api/images/analyze", { images: state.files.map((f) => ({ name: f.name, data: f.dataUrl })) });
    state.images = res.images.map((im, i) => ({ ...im, fileId: state.files[i].id, dataUrl: state.files[i].dataUrl, items: (im.items || []).length }));
    state.rows = [];
    for (const im of res.images) {
      for (const it of im.items || []) {
        state.rows.push({ key: newKey("r"), image_index: im.index, origin: "ocr", multiplier: it.multiplier, round_id: it.round_id,
          date: it.date, time: it.time, include: it.include, reviewed: false, edited: false, flags: it.flags,
          suggestions: it.suggestions, date_options: it.date_options || [], raw_text: it.raw_text, confidence: it.confidence,
          box: it.box, ocr: { multiplier: it.multiplier, round_id: it.round_id, date: it.date, time: it.time } });
      }
    }
    state.order = null;
    document.querySelectorAll('input[name="order"]').forEach((r) => { r.checked = false; });
    $("images-ordered").checked = state.images.length <= 1;
    $("engine-name").textContent = `القراءة الآلية: ${res.engine} · لم يُحفظ شيء بعد`;
    const s = res.summary;
    $("analyze-progress").textContent = `اكتمل التحليل: ${s.rounds_detected} جولة مكتشفة في ${s.images - s.images_failed} صورة` +
      (s.images_failed ? ` (تعذّر تحليل ${s.images_failed})` : "") + ` · ${s.ok} واضحة، ${s.needs_review} تحتاج مراجعة، ${s.needs_value} غير مقروءة.`;
    if (res.images.some((im) => im.already_imported)) toast("بعض هذه اللقطات استُوردت من قبل؛ راجع التكرارات.", "error");
    renderPreviews();
    showReview();
  });
}

// ------------------------------------------------------------------ 2. review
function showReview() {
  $("review-card").classList.remove("hidden");
  state.previewIndex = state.images.findIndex((im) => im.ok);
  if (state.previewIndex < 0) state.previewIndex = 0;
  renderRows();
  renderPreview();
  scheduleCheck(0);
  $("review-card").scrollIntoView({ behavior: "smooth", block: "start" });
}

function setOrder(value) {
  if (state.order === value) return;
  const needsReverse = (state.order === null && value === "newest") || (state.order !== null && state.order !== value);
  if (needsReverse) {                       // reverse each screenshot's rows in place; manual rows stay put
    const out = []; let i = 0;
    while (i < state.rows.length) {
      const r = state.rows[i];
      if (r.image_index === null || r.image_index === undefined) { out.push(r); i++; continue; }
      let j = i; while (j < state.rows.length && state.rows[j].image_index === r.image_index) j++;
      out.push(...state.rows.slice(i, j).reverse()); i = j;
    }
    state.rows = out;
  }
  state.order = value;
  $("order-field").classList.remove("missing");
  renderRows(); scheduleCheck(0);
}

function rowStatus(r) {
  if (!r.include) return "excluded";
  const rep = state.report && !state.dirty ? state.report.byKey[r.key] : null;
  if (r.multiplier === null || r.multiplier === undefined) return "needs_value";
  if (rep) return rep.status === "error" ? "error" : "ready";
  if (r.flags.some((f) => BLOCKING.has(f)) && !r.edited) return "needs_value";
  if (r.flags.length && !r.edited && !r.reviewed) return "needs_review";
  return "pending";
}
const STATUS_AR = { excluded: ["مستبعد", "tag-muted"], needs_value: ["يحتاج قيمة", "tag-bad"], needs_review: ["يحتاج مراجعة", "tag-warn"],
  error: ["يحتاج تصحيح", "tag-bad"], ready: ["جاهز للحفظ", "tag-good"], pending: ["قيد التحقق…", "tag-muted"] };

function notesFor(r) {
  const li = [];
  const rep = state.report && !state.dirty ? state.report.byKey[r.key] : null;
  if (r.flags.length && !(r.edited || r.reviewed)) for (const f of r.flags) li.push(["review", FLAG_AR[f] || f]);
  else if (r.flags.length) li.push(["info", r.edited ? "صُحّحت يدوياً." : "تم التحقق يدوياً."]);
  if (rep) for (const i of rep.issues) if (i.code !== "needs_review") li.push([i.severity, ISSUE_AR[i.code] || i.message]);
  if (r.origin === "manual") li.push(["info", "أُضيفت يدوياً."]);
  return li;
}

function parseMult(s) {
  const t = String(s).trim().replace(/[xX×хХ]/g, "").replace(",", ".").replace(/[٠-٩]/g, (d) => "٠١٢٣٤٥٦٧٨٩".indexOf(d));
  if (!t) return null;
  if (!/^\d+(\.\d+)?$/.test(t)) return NaN;
  return Number(t);
}

function markEdited(r) {
  r.edited = r.origin === "manual" || r.multiplier !== r.ocr?.multiplier || (r.round_id || null) !== (r.ocr?.round_id || null)
    || (r.date || null) !== (r.ocr?.date || null) || (r.time || null) !== (r.ocr?.time || null);
}

function renderRows() {
  const tb = $("review-body");
  $("review-empty").classList.toggle("hidden", state.rows.length > 0);
  tb.replaceChildren(...state.rows.map((r, idx) => {
    const st = rowStatus(r);
    const multIn = el("input", { type: "text", inputmode: "decimal", class: `num w-mult${r.multiplier === null ? " missing" : r.flags.length && !r.edited && !r.reviewed ? " flagged" : ""}`,
      value: r.multiplier === null || r.multiplier === undefined ? "" : String(r.multiplier), "aria-label": `المضاعف للصف ${idx + 1}`, placeholder: "مثال 2.37" });
    multIn.addEventListener("change", () => {
      const v = parseMult(multIn.value);
      if (Number.isNaN(v)) { multIn.classList.add("missing"); toast("اكتب المضاعف كرقم، مثل 2.37", "error"); r.multiplier = null; }
      else r.multiplier = v;
      markEdited(r); changed();
    });
    const idIn = el("input", { type: "text", class: "num w-id", value: r.round_id || "", "aria-label": `رقم الجولة للصف ${idx + 1}`, placeholder: "غير ظاهر" });
    idIn.addEventListener("change", () => { r.round_id = idIn.value.trim() || null; markEdited(r); changed(); });
    const dIn = el("input", { type: "date", class: "num w-date", value: r.date || "", "aria-label": `التاريخ للصف ${idx + 1}` });
    dIn.addEventListener("change", () => { r.date = dIn.value || null; markEdited(r); changed(); });
    const tIn = el("input", { type: "time", step: "1", class: "num w-time", value: r.time || "", "aria-label": `الوقت للصف ${idx + 1}` });
    tIn.addEventListener("change", () => { r.time = tIn.value || null; markEdited(r); changed(); });
    const inc = el("input", { type: "checkbox", checked: r.include || null, "aria-label": `تضمين الصف ${idx + 1}` });
    inc.addEventListener("change", () => { r.include = inc.checked; changed(); });
    const rev = el("input", { type: "checkbox", checked: r.reviewed || null, "aria-label": `تم التحقق من الصف ${idx + 1}` });
    rev.addEventListener("change", () => { r.reviewed = rev.checked; changed(); });
    const sugg = [];
    for (const s of r.suggestions || []) sugg.push(el("button", { type: "button", text: fmtX(s), title: "استخدم هذه القيمة", onclick: () => { r.multiplier = s; markEdited(r); r.edited = true; changed(); } }));
    for (const d of r.date_options || []) sugg.push(el("button", { type: "button", text: d, title: "استخدم هذا التاريخ", onclick: () => { r.date = d; r.edited = true; changed(); } }));
    const [stText, stCls] = STATUS_AR[st];
    const tr = el("tr", { class: `st-${st}${r.include ? "" : " excluded"}${state.activeKey === r.key ? " active" : ""}`, "data-key": r.key },
      el("td", {}, el("div", { class: "num", text: String(idx + 1) }),
        r.image_index === null || r.image_index === undefined ? el("span", { class: "muted small", text: "يدوي" })
          : el("button", { type: "button", class: "pill shot", text: `لقطة ${r.image_index + 1}`, title: "أظهر موضعها في اللقطة", onclick: () => activate(r.key, true) })),
      el("td", {}, inc),
      el("td", {}, multIn, sugg.length ? el("div", { class: "sugg" }, ...sugg) : null),
      el("td", {}, idIn), el("td", {}, el("div", { class: "dt" }, dIn, tIn)),
      el("td", {}, r.raw_text ? el("div", {}, el("span", { class: "raw", text: r.raw_text }), el("div", { class: "hint", text: `ثقة ${Math.round(r.confidence * 100)}%` })) : el("span", { class: "muted small", text: "—" })),
      el("td", {}, el("span", { class: `status-tag ${stCls}`, text: stText }),
        el("ul", { class: "notes" }, ...notesFor(r).map(([sev, t]) => el("li", { class: sev, text: t })))),
      el("td", {}, rev),
      el("td", {}, el("div", { class: "row-actions" },
        el("button", { type: "button", text: "▲", title: "انقل للأقدم", "aria-label": "انقل للأقدم", disabled: idx === 0 || null, onclick: () => moveRow(idx, -1) }),
        el("button", { type: "button", text: "▼", title: "انقل للأحدث", "aria-label": "انقل للأحدث", disabled: idx === state.rows.length - 1 || null, onclick: () => moveRow(idx, 1) }),
        el("button", { type: "button", class: "danger", text: "حذف", onclick: () => { state.rows.splice(idx, 1); changed(); } }))));
    tr.addEventListener("click", (ev) => { if (!ev.target.closest("input,button")) activate(r.key, true); });
    return tr;
  }));
  renderSummary();
  renderBoxes();
}

function moveRow(i, d) { const j = i + d; [state.rows[i], state.rows[j]] = [state.rows[j], state.rows[i]]; changed(); }

function renderSummary() {
  const counts = { ready: 0, needs: 0, excluded: 0, pending: 0 };
  for (const r of state.rows) {
    const st = rowStatus(r);
    if (st === "ready") counts.ready++; else if (st === "excluded") counts.excluded++; else if (st === "pending") counts.pending++; else counts.needs++;
  }
  $("review-summary").replaceChildren(
    el("span", { class: "chip", text: `${state.rows.length} صف` }),
    el("span", { class: "chip good", text: `${counts.ready} جاهز` }),
    el("span", { class: `chip ${counts.needs ? "bad" : ""}`, text: `${counts.needs} يحتاج تصحيحاً أو مراجعة` }),
    el("span", { class: "chip", text: `${counts.excluded} مستبعد` }),
    state.report && !state.dirty ? el("span", { class: "chip", text: `${state.report.summary.with_round_id} برقم جولة · ${state.report.summary.with_timestamp} بطابع زمني` }) : null);
  const issues = state.report && !state.dirty ? state.report.batch_issues : [];
  $("batch-issues").replaceChildren(...issues.map((b) => el("li", { class: b.severity, text: ISSUE_AR[b.code] || b.message })));
  const n = state.rows.filter((r) => r.include).length;
  $("btn-confirm").textContent = `تأكيد وحفظ (${n})`;
  $("btn-confirm").disabled = !(state.report && !state.dirty && state.report.ok);
}

let checkTimer = null;
function changed() {
  state.dirty = true;
  renderRows();
  scheduleCheck();
}
function scheduleCheck(delay = 450) {
  clearTimeout(checkTimer);
  checkTimer = setTimeout(check, delay);
}
function orderConfirmed() {
  return state.order !== null && ($("images-ordered").checked || state.images.length <= 1);
}
function payload() {
  return {
    rows: state.rows.map((r) => ({ key: r.key, image_index: r.image_index ?? null, origin: r.origin, multiplier: r.multiplier ?? null,
      round_id: r.round_id || null, date: r.date || null, time: r.time ? (r.time.length === 5 ? r.time : r.time.slice(0, 8)) : null,
      include: r.include, reviewed: r.reviewed, edited: r.edited, flags: r.flags })),
    // with screenshots the user must state the order; manual-only rows are arranged directly in the table
    order_confirmed: state.images.length ? orderConfirmed() : true,
    utc_offset_minutes: Number($("tz").value),
    image_hashes: state.images.filter((im) => im.ok).map((im) => im.sha256),
  };
}
async function check() {
  if (!state.rows.length) { state.report = null; renderSummary(); return; }
  try {
    const rep = await api("POST", "/api/images/review", payload());
    rep.byKey = Object.fromEntries(rep.rows.map((r) => [r.key, r]));
    state.report = rep; state.dirty = false;
    $("order-field").classList.toggle("missing", rep.batch_issues.some((b) => b.code === "order_not_confirmed"));
    renderRows();
  } catch (e) { toast(e.message, "error"); }
}

async function confirmSave() {
  const n = state.rows.filter((r) => r.include).length;
  if (!confirm(`سيتم حفظ ${n} جولة كنتائج «غير موثّقة» (UNVERIFIED) مصدرها لقطات الشاشة. متابعة؟`)) return;
  await busy($("btn-confirm"), async () => {
    try {
      const res = await api("POST", "/api/images/confirm", payload());
      toast(`تم حفظ ${res.saved} جولة كنتائج غير موثّقة.${res.estimate_scored ? " وقُيِّم التقدير السابق مقابل هذه الجولة." : ""}`, "ok");
      resetAll();
      await refreshAll();
      document.querySelector("#rep-title").scrollIntoView({ behavior: "smooth" });
    } catch (e) {
      if (e.status === 422 && e.data && e.data.report) {
        const rep = e.data.report; rep.byKey = Object.fromEntries(rep.rows.map((r) => [r.key, r]));
        state.report = rep; state.dirty = false; renderRows();
        toast("لم يُحفظ شيء: صحّح الصفوف المعلَّمة أولاً.", "error");
      } else throw e;
    }
  });
}

function resetAll() {
  state.files = []; state.images = []; state.rows = []; state.order = null; state.report = null; state.dirty = true; state.activeKey = null;
  $("review-card").classList.add("hidden");
  $("analyze-progress").textContent = "";
  $("file-input").value = "";
  renderPreviews();
}

function addManualRow() {
  $("review-card").classList.remove("hidden");
  const r = { key: newKey("m"), image_index: null, origin: "manual", multiplier: null, round_id: null, date: null, time: null,
    include: true, reviewed: false, edited: true, flags: [], suggestions: [], date_options: [], raw_text: null, confidence: null, box: null, ocr: null };
  state.rows.push(r);
  changed();
  const inputs = document.querySelectorAll(`tr[data-key="${r.key}"] input.w-mult`);
  if (inputs[0]) inputs[0].focus();
}

function applyBatchDate() {
  const d = $("batch-date").value;
  if (!d) { toast("اختر التاريخ أولاً.", "error"); return; }
  let n = 0;
  for (const r of state.rows) if (r.time && !r.date) { r.date = d; markEdited(r); n++; }
  toast(n ? `أُضيف التاريخ إلى ${n} صف.` : "لا توجد صفوف فيها وقت دون تاريخ.", n ? "ok" : "info");
  changed();
}

// ------------------------------------------------------------------ preview with boxes
function renderPreview() {
  const stage = $("preview-stage");
  const okImgs = state.images.filter((im) => im.ok);
  if (!okImgs.length) { stage.replaceChildren(el("span", { class: "muted small", text: "لا توجد صورة." })); $("preview-title").textContent = "المعاينة"; return; }
  const im = state.images[state.previewIndex] && state.images[state.previewIndex].ok ? state.images[state.previewIndex] : okImgs[0];
  state.previewIndex = im.index;
  $("preview-title").textContent = `لقطة ${im.index + 1}`;
  const tabs = state.images.length > 1 ? el("div", { class: "preview-tabs" }, ...state.images.map((x) => el("button", { type: "button", text: `لقطة ${x.index + 1}`,
    "aria-pressed": x.index === im.index ? "true" : "false", disabled: !x.ok || null, onclick: () => { state.previewIndex = x.index; renderPreview(); } }))) : null;
  const wrap = el("div", { class: "wrap", id: "preview-wrap" }, el("img", { src: im.dataUrl, alt: `لقطة ${im.index + 1}` }));
  stage.replaceChildren(...[tabs, wrap].filter(Boolean));
  renderBoxes();
}
function renderBoxes() {
  const wrap = $("preview-wrap");
  if (!wrap) return;
  wrap.querySelectorAll(".box").forEach((b) => b.remove());
  for (const r of state.rows) {
    if (r.image_index !== state.previewIndex || !r.box) continue;
    const [x0, y0, x1, y1] = r.box;
    const b = el("div", { class: `box st-${rowStatus(r)}${r.include ? "" : " excluded"}${state.activeKey === r.key ? " active" : ""}`, title: r.raw_text || "",
      style: `left:${x0 * 100}%;top:${y0 * 100}%;width:${(x1 - x0) * 100}%;height:${(y1 - y0) * 100}%` });
    b.addEventListener("click", () => activate(r.key, false));
    wrap.append(b);
  }
}
function activate(key, fromRow) {
  state.activeKey = key;
  const r = state.rows.find((x) => x.key === key);
  if (r && r.image_index !== null && r.image_index !== undefined && r.image_index !== state.previewIndex) { state.previewIndex = r.image_index; renderPreview(); }
  document.querySelectorAll("#review-body tr").forEach((tr) => tr.classList.toggle("active", tr.dataset.key === key));
  renderBoxes();
  if (!fromRow) { const tr = document.querySelector(`#review-body tr[data-key="${key}"]`); if (tr) tr.scrollIntoView({ block: "center", behavior: "smooth" }); }
  else { const b = document.querySelector("#preview-wrap .box.active"); if (b) b.scrollIntoView({ block: "nearest", behavior: "smooth" }); }
}

// ------------------------------------------------------------------ charts
const C = { s1: "#338ced", s1a: "rgba(51,140,237,.28)", s2: "#e76624", grid: "#303030", axis: "#474747", text2: "#9c9c9c", muted: "#5a5a5a" };
Chart.defaults.color = C.text2;
Chart.defaults.font.family = '"Noto Sans Arabic", "Segoe UI", Tahoma, system-ui, sans-serif';
Chart.defaults.font.size = 12;
Chart.defaults.borderColor = C.grid;
Chart.defaults.animation = { duration: 250 };
const charts = {};
function chart(id, cfg) {
  if (charts[id]) charts[id].destroy();
  cfg.options = cfg.options || {};
  cfg.options.maintainAspectRatio = false;
  cfg.options.plugins = Object.assign({ tooltip: { rtl: true, textDirection: "rtl" } }, cfg.options.plugins || {});
  cfg.options.plugins.tooltip = Object.assign({ rtl: true, textDirection: "rtl" }, cfg.options.plugins.tooltip || {});
  charts[id] = new Chart($(id), cfg);
}
function table(head, rows) {
  return el("table", {}, el("thead", {}, el("tr", {}, ...head.map((h) => el("th", { scope: "col", text: h })))),
    el("tbody", {}, ...rows.map((r) => el("tr", {}, ...r.map((c) => el("td", {}, typeof c === "string" ? num(c) : c))))));
}
function kpis(container, list) {
  container.replaceChildren(...list.map(([label, value, sub]) => el("div", { class: "kpi" },
    el("div", { class: "label", text: label }), el("div", { class: "value num", text: value }), sub ? el("div", { class: "sub", text: sub }) : null)));
}
function kv(container, pairs) {
  container.replaceChildren(...pairs.map(([k, v]) => el("div", {}, el("span", { text: k }), typeof v === "string" ? num(v) : v)));
}

// ------------------------------------------------------------------ 3. report
async function loadReport() {
  const src = $("rep-source").value;
  const thr = Number($("rep-threshold").value) || 2;
  let a;
  try { a = await api("GET", `/api/analysis?threshold=${thr}&window=20${src ? `&source=${src}` : ""}`); }
  catch (e) {
    if (e.status === 404) { $("rep-empty").classList.remove("hidden"); $("rep-body").classList.add("hidden"); return; }
    toast(e.message, "error"); return;
  }
  $("rep-empty").classList.add("hidden"); $("rep-body").classList.remove("hidden");
  $("rep-synth").classList.toggle("hidden", !a.contains_synthetic);
  const s = a.summary;
  kpis($("rep-kpis"), [
    ["عدد الجولات", fmtN(s.count, 0), src ? `المصدر: ${SOURCE_AR[src]}` : "كل المصادر"],
    ["المتوسط", fmtX(s.mean), "يتأثر كثيراً بالمضاعفات الكبيرة النادرة"],
    ["الوسيط", fmtX(s.median), "نصف الجولات أقل منه"],
    ["الانحراف المعياري", fmtN(s.std_dev), "التشتت حول المتوسط"],
    ["التقلب (لوغاريتمي)", fmtN(s.log_volatility, 3), "الانحراف المعياري للوغاريتم المضاعف"],
    ["المتوسط الهندسي", fmtX(s.geometric_mean), `أدنى ${fmtX(s.min)} · أعلى ${fmtX(s.max)}`],
    ["المئين 10 / 90", `${fmtX(s.percentiles.p10)} / ${fmtX(s.percentiles.p90)}`, "80% من الجولات بينهما"],
  ]);
  chart("ch-hist", { type: "bar", data: { labels: a.histogram.map((h) => h.label), datasets: [{ label: "عدد الجولات", data: a.histogram.map((h) => h.count), backgroundColor: C.s1, borderRadius: 4, maxBarThickness: 46 }] },
    options: { plugins: { legend: { display: false }, tooltip: { callbacks: { label: (c) => `${c.raw} جولة (${fmtP(a.histogram[c.dataIndex].share)})` } } },
      scales: { x: { grid: { display: false }, title: { display: true, text: "فئة المضاعف" } }, y: { beginAtZero: true, title: { display: true, text: "عدد الجولات" } } } } });
  $("tbl-hist").replaceChildren(table(["الفئة", "العدد", "النسبة"], a.histogram.map((h) => [h.label, String(h.count), fmtP(h.share)])));

  const T = a.targets;
  chart("ch-targets", { type: "bar", data: { labels: T.map((t) => `≥ ${fmtX(t.target)}`), datasets: [
      { label: "النسبة التاريخية", data: T.map((t) => t.historical_hit_rate * 100), backgroundColor: C.s1, borderRadius: 4, maxBarThickness: 40, order: 1 },
      { label: "فاصل الثقة 95%", data: T.map((t) => [t.ci95_low * 100, t.ci95_high * 100]), backgroundColor: "rgba(239,239,239,.16)", borderColor: "rgba(239,239,239,.55)", borderWidth: 1, barPercentage: 0.25, grouped: false, order: 0 } ] },
    options: { plugins: { legend: { position: "bottom", rtl: true, labels: { boxWidth: 12 } }, tooltip: { callbacks: { label: (c) => {
        const t = T[c.dataIndex];
        return c.datasetIndex === 0 ? `${fmtP(t.historical_hit_rate)} (${t.hits} من ${t.rounds})` : `فاصل الثقة 95%: ${fmtP(t.ci95_low)} – ${fmtP(t.ci95_high)}`; } } } },
      scales: { x: { grid: { display: false } }, y: { min: 0, max: 100, ticks: { callback: (v) => `${v}%` }, title: { display: true, text: "نسبة الجولات" } } } } });
  $("tbl-targets").replaceChildren(table(["المضاعف", "الجولات التي بلغته", "النسبة", "فاصل الثقة 95%", "نسبة التعادل"],
    T.map((t) => [`≥ ${fmtX(t.target)}`, `${t.hits} / ${t.rounds}`, fmtP(t.historical_hit_rate), `${fmtP(t.ci95_low)} – ${fmtP(t.ci95_high)}`, fmtP(t.break_even_rate)])));

  const vals = a.rolling.values.slice(-120), idx = a.rolling.index.slice(-120);
  chart("ch-recent", { type: "bar", data: { labels: idx.map(String), datasets: [{ label: "المضاعف", data: vals,
      backgroundColor: vals.map((v) => (v >= thr ? C.s1 : C.muted)), borderRadius: 2, maxBarThickness: 14 }] },
    options: { plugins: { legend: { display: false }, tooltip: { callbacks: { title: (c) => `الجولة رقم ${c[0].label} (بالترتيب)`, label: (c) => fmtX(c.raw) } } },
      scales: { x: { grid: { display: false }, ticks: { maxTicksLimit: 12 }, title: { display: true, text: `ترتيب الجولة · الأزرق ≥ ${fmtX(thr)} والرمادي أقل` } },
        y: { type: "logarithmic", min: 1, title: { display: true, text: "المضاعف" }, ticks: { callback: (v) => ([1, 2, 5, 10, 20, 50, 100, 1000].includes(v) ? `${v}×` : "") } } } } });

  const st = a.streaks, w = st.winning_streaks, l = st.losing_streaks;
  kv($("rep-streaks"), [
    [`جولات ≥ ${fmtX(st.threshold)}`, `${st.rounds_at_or_above} (${fmtP(st.rounds_at_or_above / s.count)})`],
    [`جولات < ${fmtX(st.threshold)}`, `${st.rounds_below} (${fmtP(st.rounds_below / s.count)})`],
    ["أطول سلسلة فوق العتبة", `${w.longest}`], ["متوسط السلسلة فوق العتبة", fmtN(w.average)],
    ["أطول سلسلة تحت العتبة", `${l.longest}`], ["متوسط السلسلة تحت العتبة", fmtN(l.average)],
    ["السلسلة الحالية", `${st.current_streak.length} ${st.current_streak.above ? "فوق" : "تحت"} العتبة`],
  ]);
  const rt = st.runs_test;
  kv($("rep-dependence"), [
    ["اختبار التتابعات (p)", rt.applicable ? fmtN(rt.p_value, 3) : "غير قابل للتطبيق"],
    ["التتابعات الملاحظة / المتوقعة", rt.applicable ? `${rt.observed_runs} / ${fmtN(rt.expected_runs, 1)}` : "—"],
    ["الارتباط الذاتي (lag-1، لوغاريتمي)", a.lag1_autocorrelation_log === null ? "—" : fmtN(a.lag1_autocorrelation_log, 3)],
  ]);
  $("rep-dependence-text").textContent = !rt.applicable ? "البيانات قليلة جداً لاختبار الاستقلال."
    : rt.p_value >= 0.05 ? "لا دليل إحصائياً على أن السلاسل غير عشوائية: طول السلاسل متوافق مع جولات مستقلة، فالسلسلة الحالية لا تخبرنا شيئاً موثوقاً عن الجولة التالية."
    : "اختبار التتابعات أعطى p < 0.05. قد يكون ذلك صدفة (خاصة مع تعدد الاختبارات) أو بسبب ترتيب خاطئ للجولات؛ تحقّق على بيانات جديدة.";
  const ds = a.data_sources;
  $("rep-sources").textContent = "مصادر البيانات: " + Object.entries(ds).filter(([k, v]) => k !== "total" && v).map(([k, v]) => `${SOURCE_AR[k] || k} ${v}`).join(" · ")
    + ". الجولات من الصور والإدخال اليدوي وCSV غير موثّقة.";
}

// ------------------------------------------------------------------ 4. estimate
async function loadEstimate() {
  let e;
  try { e = await api("GET", "/api/estimate/current"); } catch (err) { toast(err.message, "error"); return; }
  if (!e.available) {
    $("est-body").classList.add("hidden"); $("est-empty").classList.remove("hidden");
    $("est-empty").textContent = `يحتاج التقدير إلى ${e.rounds_needed} جولة على الأقل؛ المتوفر حالياً ${e.rounds_available}. أكّد مزيداً من الجولات من لقطات الشاشة أو أدخلها يدوياً.`;
    return;
  }
  $("est-body").classList.remove("hidden"); $("est-empty").classList.add("hidden");
  const iv = e.intervals;
  kpis($("est-kpis"), [
    ["الوسيط المقدّر", fmtX(e.median), "احتمال 50% أن تكون النتيجة أقل منه"],
    ["نطاق 50%", `${fmtX(iv["50"][0])} – ${fmtX(iv["50"][1])}`, "نصف الجولات المماثلة تقع فيه"],
    ["نطاق 80%", `${fmtX(iv["80"][0])} – ${fmtX(iv["80"][1])}`, ""],
    ["نطاق 90%", `${fmtX(iv["90"][0])} – ${fmtX(iv["90"][1])}`, "نطاق واسع جداً: الجولة التالية غير مؤكدة"],
    ["احتمال ≥ 2.00×", fmtP(e.p_at_least["2"]), "تقدير، وليس وعداً"],
  ]);
  const P = Object.entries(e.p_at_least).map(([k, v]) => [Number(k), v]).sort((a, b) => a[0] - b[0]);
  chart("ch-est", { type: "bar", data: { labels: P.map(([k]) => `≥ ${fmtX(k)}`), datasets: [{ label: "الاحتمال المقدّر", data: P.map(([, v]) => v * 100), backgroundColor: C.s1, borderRadius: 4, maxBarThickness: 40 }] },
    options: { plugins: { legend: { display: false }, tooltip: { callbacks: { label: (c) => fmtP(c.raw / 100) } } },
      scales: { x: { grid: { display: false } }, y: { min: 0, max: 100, ticks: { callback: (v) => `${v}%` }, title: { display: true, text: "الاحتمال المقدّر" } } } } });
  $("tbl-est").replaceChildren(table(["المضاعف", "الاحتمال المقدّر"], P.map(([k, v]) => [`≥ ${fmtX(k)}`, fmtP(v)])));
  const unver = await api("GET", "/api/health").then((h) => h.rounds).catch(() => null);
  kv($("est-meta"), [
    ["النموذج المستخدم", el("span", { text: MODEL_AR[e.primary_model] || e.primary_model })],
    ["عدد الجولات في التاريخ", fmtN(e.n_history, 0)],
    ["معايرة النطاقات", e.calibrated ? `معايَرة على ${e.calibration_rounds} جولة خارج العيّنة` : "غير معايَرة بعد (بيانات قليلة)"],
    ["جولات من الصور (غير موثّقة)", unver ? `${unver.image || 0} من ${unver.total}` : "—"],
    ["بيانات اصطناعية مضمّنة", e.includes_synthetic ? `${e.includes_synthetic} جولة` : "لا"],
  ]);
  $("est-verdict").textContent = "…";
  try {
    const bt = await api("GET", "/api/estimate/backtest");
    $("est-verdict").textContent = (VERDICT_AR[bt.verdict.status] || bt.verdict.text) +
      ` (قُيِّم ${bt.n_evaluated} تقديراً خارج العيّنة دون استخدام بيانات مستقبلية.)`;
  } catch { $("est-verdict").textContent = "تعذّر حساب الاختبار الرجعي الآن."; }
}

// ------------------------------------------------------------------ 5. history
async function loadHistory(reset = true) {
  if (reset) state.hist = { offset: 0, rows: [] };
  const src = $("hist-source").value;
  try {
    const r = await api("GET", `/api/rounds?limit=50&offset=${state.hist.offset}${src ? `&source=${src}` : ""}`);
    state.hist.rows.push(...r.rounds); state.hist.offset += r.rounds.length;
    $("btn-more").disabled = r.rounds.length < 50;
    if (!state.hist.rows.length) { $("hist-table").replaceChildren(el("span", { class: "muted small", text: "لا توجد جولات." })); return; }
    $("hist-table").replaceChildren(table(["#", "المضاعف", "رقم الجولة", "وقت الجولة (UTC)", "المصدر", "التوثيق", "أُضيفت في"],
      state.hist.rows.map((x) => [String(x.id), fmtX(x.multiplier), x.round_id || "—", x.played_at ? x.played_at.replace("T", " ").replace("+00:00", "") : "—",
        el("span", { class: "src-badge", text: SOURCE_AR[x.source] || x.source }),
        x.verified ? el("span", { class: "verified", text: "✓ موثّقة بتوقيع" }) : el("span", { class: "unverified", text: "غير موثّقة" }),
        x.created_at ? x.created_at.replace("T", " ").replace("+00:00", "") : "—"])));
  } catch (e) { toast(e.message, "error"); }
}

async function loadPills() {
  try { const h = await api("GET", "/api/health"); $("pill-rounds").textContent = h.rounds.total; $("pill-image-rounds").textContent = h.rounds.image || 0; } catch { /* shown elsewhere */ }
}
async function refreshAll() { await Promise.all([loadPills(), loadReport(), loadEstimate(), loadHistory(true)]); }

// ------------------------------------------------------------------ init
function initTz() {
  const sel = $("tz");
  const local = -new Date().getTimezoneOffset();
  for (let m = -12 * 60; m <= 14 * 60; m += 30) {
    const sign = m < 0 ? "-" : "+", a = Math.abs(m);
    const label = `UTC${sign}${String(Math.floor(a / 60)).padStart(2, "0")}:${String(a % 60).padStart(2, "0")}${m === local ? " (توقيت جهازك)" : ""}`;
    sel.append(el("option", { value: String(m), text: label, selected: m === local || null }));
  }
  if (![...sel.options].some((o) => Number(o.value) === local)) sel.append(el("option", { value: String(local), text: `UTC (${local} دقيقة) — توقيت جهازك`, selected: true }));
}

function init() {
  initTz();
  const input = $("file-input"), dz = $("dropzone");
  input.addEventListener("change", () => { if (state.images.length) { toast("امسح التحليل الحالي قبل إضافة صور جديدة.", "error"); return; } addFiles(input.files); input.value = ""; });
  ["dragenter", "dragover"].forEach((t) => dz.addEventListener(t, (e) => { e.preventDefault(); dz.classList.add("drag"); }));
  ["dragleave", "drop"].forEach((t) => dz.addEventListener(t, (e) => { e.preventDefault(); dz.classList.remove("drag"); }));
  dz.addEventListener("drop", (e) => { if (state.images.length) { toast("امسح التحليل الحالي قبل إضافة صور جديدة.", "error"); return; } addFiles(e.dataTransfer.files); });
  $("btn-analyze").addEventListener("click", analyze);
  $("btn-clear").addEventListener("click", () => { if (state.rows.length && !confirm("مسح الصور والصفوف غير المحفوظة؟")) return; resetAll(); });
  $("btn-manual").addEventListener("click", addManualRow);
  $("btn-add-row").addEventListener("click", addManualRow);
  $("btn-check").addEventListener("click", () => busy($("btn-check"), check));
  $("btn-confirm").addEventListener("click", confirmSave);
  $("btn-apply-date").addEventListener("click", applyBatchDate);
  document.querySelectorAll('input[name="order"]').forEach((r) => r.addEventListener("change", () => setOrder(r.value)));
  $("images-ordered").addEventListener("change", () => { state.dirty = true; scheduleCheck(0); });
  $("tz").addEventListener("change", () => { state.dirty = true; scheduleCheck(0); });
  $("rep-source").addEventListener("change", loadReport);
  $("rep-threshold").addEventListener("change", loadReport);
  $("hist-source").addEventListener("change", () => loadHistory(true));
  $("btn-more").addEventListener("click", () => loadHistory(false));
  loadOcrStatus().then(renderPreviews);
  refreshAll();
}
init();
