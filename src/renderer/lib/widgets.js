import { esc } from "./dom.js";
import { icon } from "./icons.js";

export function pageHead({ title, desc, actions = "" }) {
  return `<div class="page-head">
    <div>
      <h1 class="page-title">${esc(title)}</h1>
      ${desc ? `<p class="page-desc">${esc(desc)}</p>` : ""}
    </div>
    <div class="page-actions">${actions}</div>
  </div>`;
}

export function panel({ title, sub, actions = "", body, foot = "", tight = false }) {
  return `<section class="panel">
    ${title ? `<div class="panel-head">
      <div>
        <div class="panel-title">${esc(title)}</div>
        ${sub ? `<div class="panel-sub">${esc(sub)}</div>` : ""}
      </div>
      <div class="spacer"></div>
      <div class="row">${actions}</div>
    </div>` : ""}
    <div class="panel-body ${tight ? "tight" : ""}">${body}</div>
    ${foot ? `<div class="panel-foot">${foot}</div>` : ""}
  </section>`;
}

export function options(list) {
  return (Array.isArray(list) ? list : Object.entries(list)).map(([value, label]) => [value, label]);
}

export function selectHtml(name, choices, value, { disabled = false, className = "" } = {}) {
  const items = options(choices);
  if (value !== undefined && value !== null && value !== "" && !items.some(([key]) => String(key) === String(value))) {
    items.push([value, `当前值 ${value}`]);
  }
  return `<select class="select ${className}" data-field="${esc(name)}" ${disabled ? "disabled" : ""}>
    ${items.map(([itemValue, label]) => `<option value="${esc(itemValue)}" ${String(itemValue) === String(value ?? "") ? "selected" : ""}>${esc(label)}</option>`).join("")}
  </select>`;
}

export function inputHtml(name, value, { type = "text", placeholder = "", disabled = false, className = "", mono = false } = {}) {
  return `<input class="input ${className}" ${mono ? 'style="font-family:var(--mono);font-size:12px"' : ""} type="${type}" data-field="${esc(name)}" value="${esc(value ?? "")}" placeholder="${esc(placeholder)}" ${disabled ? "disabled" : ""} />`;
}

export function textareaHtml(name, value, { rows = 6, placeholder = "", disabled = false } = {}) {
  return `<textarea class="textarea" data-field="${esc(name)}" rows="${rows}" placeholder="${esc(placeholder)}" ${disabled ? "disabled" : ""}>${esc(value ?? "")}</textarea>`;
}

export function switchHtml(name, checked, label = "") {
  return `<label class="switch">
    <input type="checkbox" data-field="${esc(name)}" ${checked ? "checked" : ""} />
    <span class="track"></span>
    ${label ? `<span class="label">${esc(label)}</span>` : ""}
  </label>`;
}

export function fieldHtml(label, control, hint = "") {
  return `<div class="field">
    <span class="field-label">${esc(label)}</span>
    ${control}
    ${hint ? `<span class="field-hint">${esc(hint)}</span>` : ""}
  </div>`;
}

export function statHtml({ label, value, note = "", iconName = "info", meter = null, meterKind = "", id = "" }) {
  return `<div class="panel stat-card" ${id ? `data-stat="${esc(id)}"` : ""}><div class="panel-body">
    <div class="stat">
      <div class="stat-label">${icon(iconName, "sm")}${esc(label)}</div>
      <div class="stat-value">${esc(value)}</div>
      ${meter !== null ? `<div class="meter ${meterKind}"><span style="width:${Math.max(0, Math.min(100, meter))}%"></span></div>` : ""}
      ${note ? `<div class="stat-note">${esc(note)}</div>` : ""}
    </div>
  </div></div>`;
}

export function noteHtml(text, kind = "", iconName = "info") {
  return `<div class="section-note ${kind}">${icon(iconName)}<div>${text}</div></div>`;
}

export function buttonHtml({ label, iconName, kind = "", action, size = "", disabled = false, title = "" }) {
  return `<button class="btn ${kind} ${size}" ${action ? `data-action="${esc(action)}"` : ""} ${disabled ? "disabled" : ""} ${title ? `title="${esc(title)}"` : ""}>${iconName ? icon(iconName) : ""}${esc(label)}</button>`;
}

/** 读取表单里所有 data-field 控件的值。 */
export function readForm(scope) {
  const values = {};
  scope.querySelectorAll("[data-field]").forEach((node) => {
    const key = node.dataset.field;
    if (node.type === "checkbox") values[key] = node.checked;
    else if (node.type === "number") values[key] = node.value === "" ? null : Number(node.value);
    else values[key] = node.value;
  });
  return values;
}

export function setBusy(button, busy, label) {
  if (!button) return;
  button.classList.toggle("busy", Boolean(busy));
  button.disabled = Boolean(busy);
  if (label !== undefined) button.dataset.label = button.textContent;
}

export function tableHtml(columns, rows, { empty = "暂无数据" } = {}) {
  if (!rows.length) return `<div class="panel-body">${esc(empty)}</div>`;
  return `<div class="table-wrap"><table class="table">
    <thead><tr>${columns.map((col) => `<th class="${col.align === "right" ? "num" : ""}">${esc(col.label)}</th>`).join("")}</tr></thead>
    <tbody>${rows.map((row) => `<tr>${columns.map((col) => `<td class="${col.align === "right" ? "num" : ""}">${col.render ? col.render(row) : esc(row[col.key])}</td>`).join("")}</tr>`).join("")}</tbody>
  </table></div>`;
}
