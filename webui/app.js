/* 小红书发布台 · 前端逻辑（无框架，原生 fetch） */

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
}[c]));

let state = null;
let currentId = null;
let currentPreview = null;
let pollTimer = null;
let logSeen = 0;
let formFilled = false;
let galleryImages = [];

const STATUS_LABEL = {
  draft: "草稿", ready: "待发布", published: "已发布", failed: "失败",
};

/* ---------------- 基础设施 ---------------- */
async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  let data = {};
  try { data = await res.json(); } catch (e) { /* 空响应 */ }
  if (!res.ok) throw new Error(data.detail || `请求失败 HTTP ${res.status}`);
  return data;
}

function toast(message, isError = true) {
  showResult(message, isError);
}

function showResult(html, isError = false) {
  const box = $("result");
  box.className = "result" + (isError ? " err" : "");
  box.innerHTML = html;
}

function appendLog(line) {
  const box = $("log-body");
  box.textContent += (box.textContent ? "\n" : "") + line;
  box.scrollTop = box.scrollHeight;
}

function setLogDot(kind) {
  $("log-dot").className = "dot" + (kind ? " " + kind : "");
}

/* ---------------- 状态加载 ---------------- */
async function loadState(selectId) {
  try {
    state = await api("/api/state");
  } catch (err) {
    setLogDot("fail");
    $("log-title").textContent = "读取状态失败：" + err.message;
    return;
  }

  $("ver").textContent = "v" + state.version;

  const key = state.key || {};
  $("badge-key").textContent = key.ok ? `密钥 ${key.masked}` : "密钥未配置";
  $("badge-key").className = "badge " + (key.ok ? "ok" : "bad");

  const login = state.login || {};
  $("badge-login").textContent = login.ok ? "已登录" : "未登录";
  $("badge-login").title = login.detail || "";
  $("badge-login").className = "badge " + (login.ok ? "ok" : "bad");

  if (!formFilled) {
    $("style").value = state.config.style || "";
    $("audience").value = state.config.audience || "";
    formFilled = true;
  }

  const counts = state.counts || {};
  const parts = Object.keys(counts).map((k) => `${STATUS_LABEL[k] || k} ${counts[k]}`);
  $("count-summary").textContent = parts.length ? parts.join(" · ") : "还没有笔记";

  renderNotes(selectId);
}

function renderNotes(selectId) {
  const list = $("note-list");
  list.innerHTML = "";
  const notes = state.notes || [];
  if (!notes.length) {
    list.innerHTML = '<div class="note-item"><span class="st"></span>' +
      '<div class="nm"><b>还没有笔记</b><small>在左边填主题，生成第一篇</small></div></div>';
    return;
  }
  for (const note of notes) {
    const item = document.createElement("div");
    item.className = "note-item" + (note.id === selectId ? " active" : "");
    item.innerHTML =
      `<span class="st ${note.status}"></span>
       <div class="nm"><b>${esc(note.title)}</b>
         <small>#${note.id} · ${STATUS_LABEL[note.status] || note.status} · ${note.image_count} 图 · ${note.created_at}</small>
       </div>`;
    item.onclick = () => selectNote(note.id);
    list.appendChild(item);
  }

  const target = selectId ?? (notes[0] && notes[0].id);
  if (target && target !== currentId) selectNote(target);
}

/* ---------------- 预览 ---------------- */
async function selectNote(id) {
  try {
    const data = await api(`/api/notes/${id}`);
    currentId = id;
    currentPreview = data.preview;
  } catch (err) {
    toast("加载笔记失败：" + err.message);
    return;
  }

  document.querySelectorAll(".note-item").forEach((el) => el.classList.remove("active"));
  renderCard(currentPreview);
  fillEditor(currentPreview);
  updateChecks(currentPreview);
  resetConfirm();
}

function renderCard(p) {
  const images = p.images || [];
  galleryImages = images;

  $("pv-cover").innerHTML = images.length
    ? `<img src="${images[0].url}" alt="封面"><span class="cover-index">1 / ${images.length}</span>`
    : '<div class="empty">还没有配图</div>';
  $("pv-cover").onclick = images.length ? () => openLightbox(0) : null;

  $("pv-thumbs").innerHTML = images
    .map((img, i) => `<img src="${img.url}" data-idx="${i}" title="第 ${i + 1} 张 · ${esc(img.name)}" alt="">`)
    .join("");
  $("pv-thumbs").querySelectorAll("img").forEach((el) => {
    el.onclick = () => openLightbox(Number(el.dataset.idx));
  });

  $("gallery").innerHTML = images
    .map((img, i) => `<figure data-idx="${i}" title="点击查看大图">
        <img src="${img.url}" alt="">
        <figcaption>${i + 1} · ${img.size_kb}KB</figcaption>
      </figure>`)
    .join("");
  $("gallery").querySelectorAll("figure").forEach((el) => {
    el.onclick = () => openLightbox(Number(el.dataset.idx));
  });

  $("pv-title").textContent = p.title || "（无标题）";
  $("pv-body").textContent = p.content || "（无正文）";
  $("pv-topics").innerHTML = (p.topics || [])
    .map((topic) => `<span>#${esc(topic)}</span>`).join("");

  const lines = [];
  if (p.status) lines.push("状态：" + (STATUS_LABEL[p.status] || p.status));
  if (p.content_clipped) lines.push("⚠️ 正文超过 1000 字，发布时会按句子边界裁剪");
  if (p.fail_reason) lines.push("上次失败：" + p.fail_reason);
  if (p.note_url) lines.push("已发布：" + p.note_url);
  $("pv-meta").textContent = lines.join("\n");

  document.querySelectorAll(".note-item").forEach((el) => el.classList.toggle(
    "active", el.querySelector("small") && el.querySelector("small").textContent.startsWith(`#${p.id} `)));
}

/* ---------------- 全屏查看配图 ---------------- */
let lbIndex = 0;

function openLightbox(index) {
  if (!galleryImages.length) return;
  lbIndex = Math.max(0, Math.min(galleryImages.length - 1, index));
  $("lightbox").hidden = false;
  $("lb-stage").classList.remove("zoomed");
  updateLightbox();
  document.body.style.overflow = "hidden";
}

function updateLightbox() {
  const image = galleryImages[lbIndex];
  $("lb-img").src = image.url;
  $("lb-caption").textContent = `${lbIndex + 1} / ${galleryImages.length}`;
  const single = galleryImages.length <= 1;
  $("lb-prev").hidden = single;
  $("lb-next").hidden = single;
}

function closeLightbox() {
  $("lightbox").hidden = true;
  $("lb-stage").classList.remove("zoomed");
  document.body.style.overflow = "";
}

function stepLightbox(delta) {
  if (!galleryImages.length) return;
  lbIndex = (lbIndex + delta + galleryImages.length) % galleryImages.length;
  $("lb-stage").classList.remove("zoomed");
  updateLightbox();
}

function fillEditor(p) {
  $("ed-title").value = p.title || "";
  $("ed-body").value = p.content || "";
  $("ed-tags").value = (p.topics || []).join(", ");
}

function updateChecks(p) {
  const mark = (id, ok, text, warn = false) => {
    const el = $(id);
    el.className = "check" + (ok ? " ok" : warn ? " warn" : "");
    el.querySelector("b").textContent = text;
  };

  const titleLen = p.title_length || 0;
  mark("chk-title", titleLen > 0 && titleLen <= 20, `${titleLen}/20 字`);

  const bodyLen = p.content_length || 0;
  mark("chk-body", bodyLen > 0 && !p.content_clipped, `${bodyLen}/1000 字`,
    p.content_clipped);

  const images = p.images || [];
  const allExist = images.length > 0 && images.every((img) => img.exists);
  mark("chk-images", allExist, `${images.length} 张${allExist ? "" : "（有缺失）"}`);

  const topics = p.topics || [];
  mark("chk-topics", topics.length > 0, `${topics.length} 个`);
}

function checksPass() {
  if (!currentPreview) return false;
  const p = currentPreview;
  const images = p.images || [];
  return (
    p.title_length > 0 && p.title_length <= 20 &&
    p.content_length > 0 && !p.content_clipped &&
    images.length > 0 && images.every((img) => img.exists) &&
    (p.topics || []).length > 0
  );
}

function resetConfirm() {
  $("confirm").checked = false;
  $("btn-publish").disabled = true;
  showResult("");
}

/* ---------------- 动作 ---------------- */
async function generate() {
  const theme = $("theme").value.trim();
  if (!theme) { toast("请先填写主题"); $("theme").focus(); return; }

  $("btn-generate").disabled = true;
  $("btn-generate").textContent = "生成中…";
  try {
    const job = await api("/api/generate", {
      method: "POST",
      body: JSON.stringify({
        theme,
        style: $("style").value.trim(),
        audience: $("audience").value.trim(),
        count: Number($("count").value) || 1,
        extra: $("extra").value.trim(),
      }),
    });
    poll(job.job_id, async (snap) => {
      if (snap.status === "done") {
        const ids = (snap.result && snap.result.note_ids) || [];
        await loadState(ids[0]);
      } else {
        toast("生成失败：" + (snap.error || "未知原因"));
      }
    });
  } catch (err) {
    toast("生成请求失败：" + err.message);
  } finally {
    $("btn-generate").disabled = false;
    $("btn-generate").textContent = "生成文案 + 配图";
  }
}

async function saveEdit() {
  if (!currentId) return;
  const tags = $("ed-tags").value.split(/[,，\s]+/).map((s) => s.replace(/^#/, "").trim()).filter(Boolean);
  try {
    const data = await api(`/api/notes/${currentId}/edit`, {
      method: "POST",
      body: JSON.stringify({
        title: $("ed-title").value,
        body: $("ed-body").value,
        tags,
      }),
    });
    currentPreview = data.preview;
    renderCard(currentPreview);
    fillEditor(currentPreview);
    updateChecks(currentPreview);
    resetConfirm();
    toast("已保存修改", false);
    await loadState(currentId);
  } catch (err) {
    toast("保存失败：" + err.message);
  }
}

async function publish() {
  if (!currentId || !$("confirm").checked) return;
  $("btn-publish").disabled = true;
  $("btn-publish").textContent = "发布中…";
  try {
    const job = await api(`/api/notes/${currentId}/publish`, {
      method: "POST",
      body: JSON.stringify({ confirm: true }),
    });
    poll(job.job_id, async (snap) => {
      const result = snap.result || {};
      if (snap.status === "done" && result.success) {
        const url = result.url
          ? `<a href="${esc(result.url)}" target="_blank" rel="noreferrer">${esc(result.url)}</a>`
          : "（平台未返回链接）";
        showResult("✅ 发布成功<br>" + url, false);
      } else {
        showResult("✗ 发布失败：" + esc(snap.error || result.message || "未知原因"), true);
      }
      await loadState(currentId);
    });
  } catch (err) {
    toast("发布请求失败：" + err.message);
  } finally {
    $("btn-publish").textContent = "一键发布";
    $("btn-publish").disabled = !$("confirm").checked || !checksPass();
  }
}

async function login() {
  $("btn-login").disabled = true;
  $("btn-login").textContent = "等待扫码…";
  try {
    const job = await api("/api/login", { method: "POST" });
    poll(job.job_id, async (snap) => {
      if (snap.status === "done" && snap.result && snap.result.success) {
        toast("登录成功，cookies 已保存", false);
      } else {
        toast("登录未完成" + (snap.error ? "：" + snap.error : ""));
      }
      await loadState(currentId);
    });
  } catch (err) {
    toast("登录请求失败：" + err.message);
  } finally {
    $("btn-login").disabled = false;
    $("btn-login").textContent = "扫码登录";
  }
}

/* ---------------- 轮询 ---------------- */
function poll(jobId, onFinish) {
  logSeen = 0;
  $("log-body").textContent = "";
  setLogDot("run");
  clearInterval(pollTimer);

  pollTimer = setInterval(async () => {
    let snap;
    try {
      snap = await api(`/api/jobs/${jobId}`);
    } catch (err) {
      clearInterval(pollTimer);
      setLogDot("fail");
      $("log-title").textContent = "任务查询失败：" + err.message;
      return;
    }

    for (let i = logSeen; i < snap.log.length; i += 1) appendLog(snap.log[i]);
    logSeen = snap.log.length;

    const kindLabel = { generate: "生成", publish: "发布", login: "登录" }[snap.kind] || snap.kind;
    $("log-title").textContent =
      `${kindLabel} · ${snap.status === "running" ? "进行中" : snap.status} · ${snap.elapsed}s`;

    if (snap.status !== "running") {
      clearInterval(pollTimer);
      setLogDot(snap.status === "done" ? "done" : "fail");
      await onFinish(snap);
    }
  }, 900);
}

/* ---------------- 绑定 ---------------- */
$("btn-generate").onclick = generate;
$("btn-save").onclick = saveEdit;
$("btn-publish").onclick = publish;
$("btn-login").onclick = login;

$("btn-toggle-edit").onclick = () => {
  const body = $("edit-body");
  body.hidden = !body.hidden;
  $("btn-toggle-edit").textContent = body.hidden ? "编辑内容 ▾" : "编辑内容 ▴";
};

$("confirm").onchange = () => {
  $("btn-publish").disabled = !($("confirm").checked && checksPass());
};

$("log-head").onclick = () => {
  const bar = $("logbar");
  bar.classList.toggle("collapsed");
  $("log-toggle").textContent = bar.classList.contains("collapsed") ? "展开" : "收起";
};

/* 全屏查看器 */
$("lb-close").onclick = closeLightbox;
$("lb-prev").onclick = (e) => { e.stopPropagation(); stepLightbox(-1); };
$("lb-next").onclick = (e) => { e.stopPropagation(); stepLightbox(1); };
$("lb-img").onclick = (e) => { e.stopPropagation(); $("lb-stage").classList.toggle("zoomed"); };
$("lightbox").onclick = (e) => {
  if (e.target.id === "lightbox" || e.target.id === "lb-stage") closeLightbox();
};
document.addEventListener("keydown", (e) => {
  if ($("lightbox").hidden) return;
  if (e.key === "Escape") closeLightbox();
  else if (e.key === "ArrowLeft") { e.preventDefault(); stepLightbox(-1); }
  else if (e.key === "ArrowRight") { e.preventDefault(); stepLightbox(1); }
});

loadState();
