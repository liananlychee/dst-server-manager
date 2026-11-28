/** 极小的 DOM/渲染工具：模板字符串 + 事件委托，避免引入构建步骤。 */
import { icon } from "./icons.js";

export function esc(value) {
  if (value === null || value === undefined) return "";
  return String(value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function setHTML(node, html) {
  node.innerHTML = html;
  return node;
}

export function el(tag, className, html) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (html !== undefined) node.innerHTML = html;
  return node;
}

const delegatedListeners = new WeakMap();

/** 同一容器的相同委托在重绘后替换，避免一次操作触发多次请求。 */
export function delegate(root, eventName, selector, handler) {
  let listeners = delegatedListeners.get(root);
  if (!listeners) { listeners = new Map(); delegatedListeners.set(root, listeners); }
  const key = `${eventName} ${selector}`;
  const previous = listeners.get(key);
  if (previous) root.removeEventListener(eventName, previous);
  const listener = (event) => {
    const target = event.target.closest(selector);
    if (!target || !root.contains(target)) return;
    handler(event, target);
  };
  root.addEventListener(eventName, listener);
  listeners.set(key, listener);
  return () => {
    root.removeEventListener(eventName, listener);
    if (listeners.get(key) === listener) listeners.delete(key);
  };
}

export function spinner(label = "加载中...") {
  return `<div class="loading"><span class="spinner"></span><span>${esc(label)}</span></div>`;
}

export function emptyState(title, hint, iconName = "info") {
  return `<div class="empty"><div class="empty-icon">${icon(iconName)}</div><div class="empty-title">${esc(title)}</div>${hint ? `<div class="empty-hint">${esc(hint)}</div>` : ""}</div>`;
}

const modalStack = [];
const confirmationDialogs = new Map();

export function openModal({ title, body, footer, size = "md", onClose }) {
  const root = document.getElementById("modal-root");
  const previousFocus = document.activeElement;
  const backdrop = el("div", "modal-backdrop");
  backdrop.innerHTML = `
    <div class="modal modal-${size}" role="dialog" aria-modal="true">
      <div class="modal-head">
        <div class="modal-title">${esc(title)}</div>
        <button class="btn icon ghost" data-close aria-label="关闭">${icon("x")}</button>
      </div>
      <div class="modal-body"></div>
      ${footer ? '<div class="modal-foot"></div>' : ""}
    </div>`;
  const bodyNode = backdrop.querySelector(".modal-body");
  if (typeof body === "string") bodyNode.innerHTML = body;
  else bodyNode.appendChild(body);
  if (footer) {
    const footNode = backdrop.querySelector(".modal-foot");
    if (typeof footer === "string") footNode.innerHTML = footer;
    else footNode.appendChild(footer);
  }
  let closed = false;
  const close = (result) => {
    if (closed) return;
    closed = true;
    backdrop.remove();
    document.removeEventListener("keydown", onKey);
    const index = modalStack.indexOf(backdrop);
    if (index !== -1) modalStack.splice(index, 1);
    if (previousFocus?.isConnected) previousFocus.focus?.({ preventScroll: true });
    onClose?.(result);
  };
  const onKey = (event) => {
    if (modalStack[modalStack.length - 1] !== backdrop) return;
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopImmediatePropagation();
      close();
    } else if (event.key === "Tab") {
      const controls = [...backdrop.querySelectorAll('button:not(:disabled), input:not(:disabled):not([type="hidden"]), select:not(:disabled), textarea:not(:disabled), a[href], [tabindex="0"]')]
        .filter(node => node.getClientRects().length && getComputedStyle(node).visibility !== "hidden");
      const first = controls[0];
      const last = controls[controls.length - 1];
      if (first && (!backdrop.contains(document.activeElement) || (event.shiftKey ? document.activeElement === first : document.activeElement === last))) {
        event.preventDefault();
        (event.shiftKey ? last : first).focus();
      }
    }
  };
  backdrop.addEventListener("click", (event) => {
    if (event.target === backdrop || event.target.closest("[data-close]")) {
      event.preventDefault();
      event.stopPropagation();
      close();
    }
  });
  document.addEventListener("keydown", onKey);
  root.appendChild(backdrop);
  modalStack.push(backdrop);
  (backdrop.querySelector("[data-cancel]") || backdrop.querySelector("[data-close]"))?.focus({ preventScroll: true });
  return { node: backdrop, close, body: bodyNode };
}

export function toast(message, kind = "info", timeout = 3200) {
  const root = document.getElementById("toast-root");
  const node = el("div", `toast toast-${kind}`, `<span>${esc(message)}</span>`);
  root.appendChild(node);
  requestAnimationFrame(() => node.classList.add("show"));
  setTimeout(() => {
    node.classList.remove("show");
    setTimeout(() => node.remove(), 220);
  }, timeout);
}

export function confirmDialog({ title, message, confirmText = "确定", danger = false, requireText = null }) {
  const key = JSON.stringify([title, message, confirmText, danger, requireText]);
  // 重复调用按取消处理，避免多个等待者在一次确认后重复执行同一操作。
  if (confirmationDialogs.has(key)) return Promise.resolve(false);
  return new Promise((resolve) => {
    let typed = "";
    const body = el("div", "", `
      <div class="confirm-text">${esc(message)}</div>
      ${requireText ? `<div class="field"><label class="field-label">输入 <code>${esc(requireText)}</code> 以确认</label><input class="input" data-input value="" placeholder="${esc(requireText)}" /></div>` : ""}`);
    const footer = el("div", "");
    footer.innerHTML = `<button class="btn ghost" data-cancel>${esc("取消")}</button>
      <button class="btn ${danger ? "danger" : "primary"}" data-ok ${requireText ? "disabled" : ""}>${esc(confirmText)}</button>`;
    const modal = openModal({ title, body, footer, size: "sm", onClose: (result) => {
      confirmationDialogs.delete(key);
      resolve(result === true);
    } });
    confirmationDialogs.set(key, modal);
    const input = body.querySelector("[data-input]");
    const okButton = footer.querySelector("[data-ok]");
    if (input) {
      input.addEventListener("input", () => {
        typed = input.value.trim();
        okButton.disabled = typed !== requireText;
      });
      input.focus();
    }
    footer.querySelector("[data-cancel]").addEventListener("click", () => modal.close());
    okButton.addEventListener("click", () => {
      if (requireText && input.value.trim() !== requireText) return;
      okButton.disabled = true;
      modal.close(true);
    });
  });
}
