const PYODIDE = "https://cdn.jsdelivr.net/pyodide/v0.29.5/full/";
const PDFJS = "https://cdn.jsdelivr.net/npm/pdfjs-dist@4.10.38/";
const $ = (id) => document.getElementById(id);

const TEXT = {
  en: {
    title: "Find the references that do not exist",
    lead: "Drop in your paper. Each entry in its reference list is looked up, and you see which ones do not exist, point to another paper, or were retracted.",
    pick: "Choose your Word file or PDF",
    formats: "or drop it here: .docx, .pdf, .md, .txt, .bib",
    pasteTitle: "Paste the reference list instead",
    pasteLabel: "Reference list, one entry per line",
    check: "Check",
    example: "Show me with an example",
    private: "Your file is read inside this page and never uploaded. Only the reference entries are sent, to doi.org, DataCite, Crossref and OpenAlex, to look them up.",
    copy: "Copy the result",
    copied: "Copied",
    retry: "Ask again",
    limits: "This compares title, authors and year. It does not judge whether a paper supports the sentence that cites it.",
    measured: "Tested on 104 references checked by hand: of the 33 with a problem it called 13 wrong and asked you to look at 17; of the 71 correct ones it asked you to look at 15 and called none wrong.",
    evidence: "The test set and the command-line verdicts",
    loading: "Loading the checker…",
    reading: "Reading the file…",
    working: (d, n) => `Checking ${n} references: ${d} done`,
    found: (n) => `${n} reference${n === 1 ? "" : "s"} checked`,
    counts: { bad: (n) => `${n} wrong`, absent: (n) => `${n} not found by title`, look: (n) => `${n} to look at yourself`, wait: (n) => `${n} not asked`, ok: (n) => `${n} fine` },
    none: "No references were found in this file. Paste the reference list into the box above.",
    broken: "This file could not be read. Save it again as .docx or PDF, or paste the reference list into the box above.",
    scan: "This PDF holds pictures of its pages, not text. Use the Word file, or paste the reference list into the box above.",
    offline: "The checker could not be loaded. Check the connection and reload the page.",
    group: {
      bad: ["Wrong", ""],
      absent: ["Not found by title", "Neither Crossref nor OpenAlex has this title. Invented references end up here, but so do many books, reports and Chinese journals. Search for each one before you hand the paper in."],
      look: ["Look at these yourself", ""],
      wait: ["Could not be asked", "The index did not answer, so nothing is known about these yet."],
      ok: ["Fine", ""],
    },
    placeholder: "The identifier is a placeholder, not a real one.",
    notRegistered: (id) => `${id} does not exist.`,
    other: (id) => `${id} is a different paper:`,
    authors: (names) => `The title exists, but ${names} did not write it. The record:`,
    retracted: "This paper was retracted, and the reference does not say so.",
    noMeta: (id) => `${id} exists, but its registry gives this page no title to compare. Open it and look.`,
    webpage: "This entry links a web page, which this page is not able to open. Open it and look.",
    renamed: "Same authors, but the title on record is another one. Preprints are often retitled when published:",
    partTitle: "Only part of the title agrees with the record:",
    someAuthors: (names) => `${names} is not among the authors on record:`,
    year: "The year differs from the record:",
    unsure: "A work with this title exists, but its authors could not be compared:",
    close: "The record found does not fully agree:",
    absent: "No record carries this title.",
    unreachable: "The index did not answer. Try again in a minute; OpenAlex also has a daily limit.",
    fine: (id) => `Matches ${id}`,
    scholar: "Search Google Scholar", open: "Open the link", record: "Open the record",
    etal: " et al.",
  },
  zh: {
    title: "找出假的參考文獻",
    lead: "把稿子放進來，每一條參考文獻都會拿去查，告訴你哪幾條不存在、連到別篇論文，或已經被撤稿。",
    pick: "選你的 Word 檔或 PDF",
    formats: "也可以直接拖進來：.docx、.pdf、.md、.txt、.bib",
    pasteTitle: "改用貼上的",
    pasteLabel: "參考文獻，一行一條",
    check: "開始查",
    example: "先看一個例子",
    private: "檔案只在這個網頁裡讀，不會上傳。送出去查的只有參考文獻那幾條，查的地方是 doi.org、DataCite、Crossref 和 OpenAlex。",
    copy: "複製結果",
    copied: "已複製",
    retry: "再查一次",
    limits: "比對的是標題、作者和年份，不判斷那篇論文是否支持你引用它的那句話。",
    measured: "拿 104 條人工核對過的文獻測過：33 條有問題的，13 條直接判錯，17 條請你自己看；71 條正確的，15 條請你自己看，沒有一條被判錯。",
    evidence: "測試資料與指令版逐條結果",
    loading: "正在載入檢查程式…",
    reading: "正在讀檔案…",
    working: (d, n) => `共 ${n} 條，查完 ${d} 條`,
    found: (n) => `查了 ${n} 條`,
    counts: { bad: (n) => `${n} 條有錯`, absent: (n) => `${n} 條查不到標題`, look: (n) => `${n} 條要自己看`, wait: (n) => `${n} 條還沒查到`, ok: (n) => `${n} 條沒問題` },
    none: "這個檔案裡找不到參考文獻。請把參考文獻貼到上面的框裡。",
    broken: "這個檔案讀不了。請另存成 .docx 或 PDF，或把參考文獻貼到上面的框裡。",
    scan: "這份 PDF 只有頁面的圖片，沒有文字。請改用 Word 檔，或把參考文獻貼到上面的框裡。",
    offline: "檢查程式載入失敗。請確認網路，再重新整理。",
    group: {
      bad: ["有錯", ""],
      absent: ["查不到這個標題", "Crossref 和 OpenAlex 都沒有這個標題。編出來的文獻會落在這裡，但很多書、報告和中文期刊也會。交出去之前，請一條一條搜尋。"],
      look: ["請自己看一下", ""],
      wait: ["還沒查到", "索引沒有回應，這幾條目前不知道對錯。"],
      ok: ["沒問題", ""],
    },
    placeholder: "編號是隨便填的，不是真的編號。",
    notRegistered: (id) => `${id} 不存在。`,
    other: (id) => `${id} 是另一篇論文：`,
    authors: (names) => `有這個標題，但作者不是 ${names}。登記的資料是：`,
    retracted: "這篇已經被撤稿，文獻裡沒有註明。",
    noMeta: (id) => `${id} 存在，但登記單位沒有給這個網頁可以比對的標題。請點開看。`,
    webpage: "這條附的是一般網頁，這裡打不開。請點開看。",
    renamed: "作者相同，但登記的標題不一樣。預印本正式刊出時常會改標題：",
    partTitle: "標題只有一部分和登記的資料相同：",
    someAuthors: (names) => `登記的作者裡沒有 ${names}：`,
    year: "年份和登記的不同：",
    unsure: "有這個標題，但作者沒辦法比對：",
    close: "找到的資料和這條不完全相同：",
    absent: "沒有查到這個標題。",
    unreachable: "索引沒有回應。等一分鐘再查；OpenAlex 每天也有次數上限。",
    fine: (id) => `和 ${id} 相符`,
    scholar: "用 Google 學術搜尋", open: "打開連結", record: "打開登記的資料",
    etal: " 等",
  },
};

const EXAMPLE = `Dettmers, T., Pagnoni, A., Holtzman, A., & Zettlemoyer, L. (2023). QLoRA: Efficient finetuning of quantized LLMs. arXiv:2305.14314.
Chen, L., & Park, S. (2021). Fairness audits of language models in hiring. FAccT '21. https://doi.org/10.1145/3442188.3445922
Hargrove, M., & Lindqvist, P. (2022). Measuring citation drift in undergraduate essays written with chat assistants. Journal of Academic Writing Studies, 14(2), 88-104.
Wakefield, A. J., Murch, S. H., Anthony, A., et al. (1998). Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and pervasive developmental disorder in children. The Lancet, 351(9103), 637-641. https://doi.org/10.1016/S0140-6736(97)11096-0`;

let lang = localStorageGet("lang") || (/^zh/i.test(navigator.language) ? "zh" : "en");
let references = [];
let results = [];
let run = 0;
let message = "";

function localStorageGet(key) { try { return localStorage.getItem(key); } catch { return null; } }
const t = () => TEXT[lang];

// ---- the checker: the package's own modules under Pyodide -----------------

let checker;
function loadChecker() {
  checker ??= (async () => {
    const { loadPyodide } = await import(`${PYODIDE}pyodide.mjs`);
    const [py, ...sources] = await Promise.all([
      loadPyodide({ indexURL: PYODIDE }),
      ...["reference_list.py", "reference_match.py", "pdf_list.py", "web_check.py"].map(async (name) => {
        const reply = await fetch(name);
        if (!reply.ok) throw new Error(`${name}: ${reply.status}`);
        return [name, await reply.text()];
      }),
    ]);
    for (const [name, source] of sources) py.FS.writeFile(`/home/pyodide/${name}`, source);
    const web = py.pyimport("web_check");
    return {
      load: (name, bytes) => {
        const data = py.toPy(bytes);
        const raw = data.tobytes();
        try { return JSON.parse(web.load(name, raw)); } finally { raw.destroy?.(); data.destroy(); }
      },
      loadPdf: (pages) => JSON.parse(web.load_pdf(JSON.stringify(pages))),
      step: (i) => JSON.parse(web.step(i)),
      answer: (url, status, body) => web.answer(url, status, body),
      forget: () => web.forget(),
    };
  })();
  checker.catch(() => { checker = undefined; });
  return checker;
}

let pdfReader;
function loadPdfReader() {
  pdfReader ??= (async () => {
    // The worker is loaded as a plain module: a page may not start a worker from another site.
    const [pdfjs, worker] = await Promise.all([
      import(`${PDFJS}legacy/build/pdf.min.mjs`), import(`${PDFJS}legacy/build/pdf.worker.min.mjs`),
    ]);
    globalThis.pdfjsWorker = worker;
    return pdfjs;
  })();
  pdfReader.catch(() => { pdfReader = undefined; });
  return pdfReader;
}

/** Each page as [width, [[text, x, y, width, height], ...]], upright text only. */
async function pdfPages(pdfjs, bytes) {
  const task = pdfjs.getDocument({ data: bytes, cMapUrl: `${PDFJS}cmaps/`, cMapPacked: true, isEvalSupported: false, disableFontFace: true });
  try {
    const pdf = await task.promise, pages = [];
    for (let n = 1; n <= pdf.numPages; n++) {
      const page = await pdf.getPage(n);
      const [left, , right] = page.view;
      const { items } = await page.getTextContent();
      pages.push([right - left, items.filter((i) => i.str && Math.abs(i.transform[1]) < 0.01 && i.transform[0] > 0)
        .map((i) => [i.str, i.transform[4] - left, i.transform[5], i.width, i.height || i.transform[3]])]);
      page.cleanup();
    }
    return pages;
  } finally {
    task.destroy();
  }
}

// ---- asking the registries, within the rate each one allows ---------------

const LIMITS = { "api.crossref.org": [1, 1050], "doi.org": [2, 260], "api.openalex.org": [2, 150], "api.datacite.org": [3, 100] };
const lanes = {};
const pending = new Map();
const pause = (ms) => new Promise((done) => setTimeout(done, ms));

async function inLane(host, task) {
  const [width, gap] = LIMITS[host];
  const lane = (lanes[host] ??= { running: 0, next: 0, queue: [] });
  if (lane.running >= width) await new Promise((go) => lane.queue.push(go));
  else lane.running++;
  try {
    const wait = lane.next - Date.now();
    lane.next = Math.max(Date.now(), lane.next) + gap;
    if (wait > 0) await pause(wait);
    return await task();
  } finally {
    const following = lane.queue.shift();
    if (following) following(); else lane.running--;
  }
}

async function askOnce(url, accept) {
  const stop = new AbortController();
  const timer = setTimeout(() => stop.abort(), 25000);
  try {
    const reply = await fetch(url, {
      headers: accept ? { Accept: accept } : {}, credentials: "omit", referrerPolicy: "no-referrer", signal: stop.signal,
    });
    return [reply.status, await reply.text()];
  } catch {
    return [0, ""];
  } finally {
    clearTimeout(timer);
  }
}

function ask(url, accept) {
  if (!pending.has(url)) {
    const host = new URL(url).hostname;
    pending.set(url, (async () => {
      let answer;
      for (const wait of [0, 1500, 4000]) {
        if (wait) await pause(wait);
        answer = await inLane(host, () => askOnce(url, accept));
        if (answer[0] && answer[0] !== 429 && answer[0] < 500) break;
      }
      return answer;
    })().finally(() => pending.delete(url)));
  }
  return pending.get(url);
}

async function checkOne(tool, index) {
  for (;;) {
    const now = tool.step(index);
    if (now.done) return now.done;
    const [status, body] = await ask(now.need, now.accept);
    tool.answer(now.need, status, body);
  }
}

async function checkAll(tool, indexes, mine) {
  const queue = [...indexes];
  await Promise.all(Array.from({ length: 5 }, async () => {
    while (queue.length && mine === run) {
      const index = queue.shift();
      const result = await checkOne(tool, index);
      if (mine !== run) return;
      results[index] = result;
      draw();
    }
  }));
}

async function start(name, bytes) {
  const mine = ++run;
  references = []; results = []; message = "";
  $("out").hidden = false;
  say(t().loading);
  $("out").scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  const isPdf = /\.pdf$/i.test(name);
  if (name && !/\.(docx|pdf|md|txt|bib)$/i.test(name)) return fail("broken");
  let tool, pdfjs;
  try { [tool, pdfjs] = await Promise.all([loadChecker(), isPdf && loadPdfReader()]); } catch (error) { console.error(error); if (mine === run) fail("offline"); return; }
  if (mine !== run) return;
  say(t().reading);
  try {
    if (isPdf) {
      const pages = await pdfPages(pdfjs, bytes);
      if (mine !== run) return;
      if (!pages.some(([, pieces]) => pieces.length > 5)) return fail("scan");
      references = tool.loadPdf(pages);
    } else {
      references = tool.load(name, bytes);
    }
  } catch (error) { console.error(error); if (mine === run) fail("broken"); return; }
  if (!references.length) return fail("none");
  results = new Array(references.length).fill(null);
  draw();
  await checkAll(tool, references.keys(), mine);
}

function say(text) {
  $("summary").textContent = text;
  $("bar").hidden = false; $("bar").removeAttribute("value");
  $("note").hidden = true; $("actions").hidden = true; $("groups").replaceChildren();
}
function fail(key) {
  message = key;
  $("summary").textContent = t()[key];
  $("bar").hidden = true; $("actions").hidden = true; $("groups").replaceChildren();
  if (key !== "offline") $("paste").open = true;
}

// ---- showing the result ---------------------------------------------------

function groupOf(r) {
  if (["mismatch", "not_found", "retracted"].includes(r.status)) return "bad";
  if (r.status === "verified") return "ok";
  if (r.status === "unreachable" || r.incomplete) return "wait";
  if (!r.record && !r.identifier && !r.link) return "absent";
  return "look";
}

const shownId = (id) => id.replace(/^doi:/i, "DOI ").replace(/^https?:\/\/(dx\.)?doi\.org\//i, "DOI ");
function linkOf(id) {
  if (/^https?:\/\//i.test(id)) return id;
  if (/^doi:/i.test(id)) return `https://doi.org/${encodeURI(id.slice(4)).replace(/[?#]/g, encodeURIComponent)}`;
  if (/^arxiv:/i.test(id)) return `https://arxiv.org/abs/${encodeURI(id.slice(6))}`;
  return "";
}

/** [sentence, whether the record belongs under it] */
function explain(r) {
  const s = t(), id = shownId(r.identifier), names = r.unmatched_authors.join(lang === "zh" ? "、" : ", ");
  switch (r.status) {
    case "verified": return [s.fine(id), false];
    case "not_found": return [r.placeholder ? s.placeholder : s.notRegistered(id), false];
    case "retracted": return [s.retracted, true];
    case "mismatch": return r.title_score < 0.5 ? [s.other(id), true] : [s.authors(names), true];
    case "unreachable": return [s.unreachable, false];
  }
  if (r.incomplete) return [s.unreachable, false];
  if (!r.record) {
    if (/^(doi|arxiv):/i.test(r.identifier)) return [s.noMeta(id), false];
    return [r.link ? s.webpage : s.absent, false];
  }
  if (r.title_score < 0.5 && r.authors_match) return [s.renamed, true];
  if (r.title_score < 0.85) return [s.partTitle, true];
  if (r.unmatched_authors.length) return [s.someAuthors(names), true];
  if (r.year_matches === false) return [s.year, true];
  return [r.authors_match ? s.close : s.unsure, true];
}

function recordLine(record) {
  const by = record.authors.length > 3 ? record.authors.slice(0, 3).join(", ") + t().etal : record.authors.join(", ");
  return [record.title, by, record.years[0]].filter(Boolean).join(lang === "zh" ? "／" : " / ");
}

function linksOf(r, reference) {
  const out = [];
  const record = r.record && linkOf(r.record.identifier);
  if (record) out.push([t().record, record]);
  if (r.link && r.status !== "not_found" && (!record || r.status === "needs_review")) out.push([t().open, r.link]);
  else if (!record && r.status !== "not_found" && linkOf(r.identifier)) out.push([t().record, linkOf(r.identifier)]);
  if (r.status !== "verified" && r.status !== "retracted") {
    out.push([t().scholar, `https://scholar.google.com/scholar?q=${encodeURIComponent(r.title_guess || reference.slice(0, 200))}`]);
  }
  return out;
}

function node(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text !== undefined) el.textContent = text;
  return el;
}

function entry(index, r, tone) {
  const box = node("article", `ref ${tone}`);
  box.append(node("div", "no", String(index + 1)));
  const side = node("div");
  side.append(node("p", "cite", references[index]));
  const [sentence, withRecord] = explain(r);
  side.append(node("p", "say", sentence));
  if (withRecord && r.record) side.append(node("p", "rec", recordLine(r.record)));
  const links = node("p", "links");
  for (const [label, href] of linksOf(r, references[index])) {
    if (!/^https?:\/\//i.test(href)) continue;
    const a = node("a", "", label);
    a.href = href; a.target = "_blank"; a.rel = "noopener noreferrer";
    links.append(a);
  }
  if (links.childElementCount) side.append(links);
  box.append(side);
  return box;
}

const TONES = { bad: "bad", absent: "look", look: "look", wait: "look", ok: "ok" };

function grouped() {
  const groups = { bad: [], absent: [], look: [], wait: [], ok: [] };
  results.forEach((r, i) => { if (r) groups[groupOf(r)].push(i); });
  return groups;
}

function summaryLine(groups) {
  const parts = Object.keys(groups).filter((k) => groups[k].length).map((k) => t().counts[k](groups[k].length));
  return t().found(references.length) + (lang === "zh" ? "：" : ": ") + parts.join(lang === "zh" ? "，" : ", ");
}

function draw() {
  if (message) return fail(message);
  if (!references.length) return;
  const done = results.filter(Boolean).length, finished = done === references.length;
  const groups = grouped();
  $("summary").textContent = finished ? summaryLine(groups) : t().working(done, references.length);
  $("bar").hidden = finished; $("bar").max = references.length; $("bar").value = done;
  $("actions").hidden = !finished;
  $("retry").hidden = !groups.wait.length;
  const wasOpen = $("groups").querySelector("details")?.open;
  $("groups").replaceChildren(...Object.keys(groups).filter((k) => groups[k].length).map((key) => {
    const box = node("section", "group");
    const [heading, why] = t().group[key];
    const label = `${heading} (${groups[key].length})`;
    const items = groups[key].map((i) => entry(i, results[i], TONES[key]));
    if (key === "ok") {
      const fold = node("details");
      fold.open = Boolean(wasOpen);
      fold.append(node("summary", "", label), ...items);
      box.append(fold);
    } else {
      box.append(node("h3", "", label));
      if (why) box.append(node("p", "why", why));
      box.append(...items);
    }
    return box;
  }));
}

function asText() {
  const groups = grouped();
  const lines = [summaryLine(groups), ""];
  for (const key of Object.keys(groups)) {
    if (!groups[key].length) continue;
    lines.push(t().group[key][0]);
    for (const i of groups[key]) {
      const [sentence, withRecord] = explain(results[i]);
      lines.push(`[${i + 1}] ${references[i]}`, `    ${sentence}${withRecord && results[i].record ? ` ${recordLine(results[i].record)}` : ""}`);
    }
    lines.push("");
  }
  return lines.join("\n");
}

function speak() {
  document.documentElement.lang = lang === "zh" ? "zh-Hant" : "en";
  document.title = t().title;
  for (const el of document.querySelectorAll("[data-t]")) el.textContent = t()[el.dataset.t];
  $("text").setAttribute("aria-label", t().pasteLabel); $("text").placeholder = t().pasteLabel;
  $("lang").textContent = lang === "zh" ? "English" : "中文";
  $("lang").lang = lang === "zh" ? "en" : "zh-Hant";
  draw();
}

// ---- controls -------------------------------------------------------------

async function takeFile(file) {
  if (file) start(file.name, new Uint8Array(await file.arrayBuffer()));
}
const takeText = (text) => { if (text.trim()) start("", new TextEncoder().encode(text)); };

$("file").addEventListener("change", (event) => { takeFile(event.target.files[0]); event.target.value = ""; });
$("go").addEventListener("click", () => takeText($("text").value));
$("example").addEventListener("click", () => takeText(EXAMPLE));
$("lang").addEventListener("click", () => {
  lang = lang === "zh" ? "en" : "zh";
  try { localStorage.setItem("lang", lang); } catch { /* private window */ }
  speak();
});
$("copy").addEventListener("click", async () => {
  await navigator.clipboard.writeText(asText());
  $("copy").textContent = t().copied;
  setTimeout(() => { $("copy").textContent = t().copy; }, 2000);
});
$("retry").addEventListener("click", async () => {
  const tool = await loadChecker(), again = grouped().wait;
  tool.forget();
  for (const i of again) results[i] = null;
  draw();
  checkAll(tool, again, run);
});
for (const type of ["dragover", "dragleave", "drop"]) {
  document.addEventListener(type, (event) => {
    event.preventDefault();
    $("drop").classList.toggle("over", type === "dragover");
    if (type === "drop") takeFile(event.dataTransfer.files[0]);
  });
}

speak();
loadChecker().catch((error) => console.error(error));
