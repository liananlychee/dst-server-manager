import { esc, openModal } from "./dom.js";
import { icon } from "./icons.js";
import { THEMES, normalizeThemeStyle, themeInfo } from "./themes.js";

export const DEFAULT_ACCENT = "#8b8df5";
export const COLOR_PRESETS = [
  ["#8b8df5", "鸢尾紫"], ["#65a9ed", "天空蓝"], ["#55bba5", "薄荷绿"],
  ["#e88db0", "樱花粉"], ["#e8a16b", "暖杏橙"], ["#b2bc63", "青柠绿"],
];

export function normalizeAccent(value) {
  return /^#[0-9a-f]{6}$/i.test(value || "") ? value.toLowerCase() : DEFAULT_ACCENT;
}

export function appearanceSettings(ui = {}) {
  return {
    theme: ui.theme === "light" ? "light" : "dark",
    themeStyle: normalizeThemeStyle(ui.themeStyle),
    accent: normalizeAccent(ui.accent),
    colorIntensity: Number.isFinite(Number(ui.colorIntensity)) ? Math.max(0, Math.min(100, Number(ui.colorIntensity))) : 65,
  };
}

const rgb = hex => hex.slice(1).match(/../g).map(part => parseInt(part, 16));
const mix = (a, b, ratio) => a.map((value, index) => Math.round(value + (b[index] - value) * ratio));
const cssRgb = color => `rgb(${color.join(", ")})`;
const luminance = color => color.map(value => {
  const channel = value / 255;
  return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
}).reduce((sum, value, index) => sum + value * [0.2126, 0.7152, 0.0722][index], 0);
const contrast = (a, b) => (Math.max(luminance(a), luminance(b)) + 0.05) / (Math.min(luminance(a), luminance(b)) + 0.05);

export function appearanceTokens(ui = {}) {
  ui = appearanceSettings(ui);
  const light = ui.theme === "light";
  const base = rgb(normalizeAccent(ui.accent));
  const intensity = Number.isFinite(Number(ui.colorIntensity)) ? Math.max(0, Math.min(100, Number(ui.colorIntensity))) : 65;
  // 用各主题中较深的浅色表面 / 较亮的深色表面计算强调色文字，兼顾玻璃叠色。
  const surfaces = {
    macos: [[246, 246, 248], [50, 50, 54]],
    "liquid-glass": [[210, 225, 240], [66, 83, 108]],
    macintosh: [[222, 222, 222], [56, 56, 56]],
    "windows-xp": [[222, 220, 202], [53, 76, 99]],
    terminal: [[220, 230, 213], [37, 59, 45]],
  };
  const background = surfaces[ui.themeStyle][light ? 0 : 1];
  const target = light ? [0, 0, 0] : [255, 255, 255];
  let ink = base;
  for (let step = 0; contrast(ink, background) < 4.6 && step < 100; step++) ink = mix(base, target, (step + 1) / 100);
  const darkInk = contrast(base, [20, 22, 33]) >= 4.6 ? [20, 22, 33] : [0, 0, 0];
  const onAccent = contrast(base, [255, 255, 255]) >= contrast(base, darkInk) ? "#ffffff" : cssRgb(darkInk);
  return {
    "--accent": cssRgb(base), "--accent-ink": cssRgb(ink), "--on-accent": onAccent,
    "--accent-hover": cssRgb(mix(base, onAccent === "#ffffff" ? [0, 0, 0] : [255, 255, 255], 0.08)),
    "--accent-soft": `rgba(${base.join(", ")}, ${light ? 0.11 : 0.16})`,
    "--accent-line": `rgba(${base.join(", ")}, 0.34)`,
    "--accent-glow": `rgba(${base.join(", ")}, ${intensity / 100 * 0.12})`,
    "--color-wash": `${intensity / 100 * (light ? 13 : 17)}%`,
    "--glass-tint": `rgba(${base.join(", ")}, ${intensity / 100 * (light ? 0.2 : 0.28)})`,
    "--glass-halo": `rgba(${base.join(", ")}, ${intensity / 100 * (light ? 0.42 : 0.38)})`,
    "--glass-halo-secondary": `rgba(${mix(base, [210, 150, 230], 0.6).join(", ")}, ${intensity / 100 * 0.4})`,
  };
}

export function applyAppearance(ui, root = document) {
  ui = appearanceSettings(ui);
  document.documentElement.dataset.theme = ui.theme === "light" ? "light" : "dark";
  document.documentElement.dataset.uiTheme = ui.themeStyle;
  for (const [key, value] of Object.entries(appearanceTokens(ui))) document.documentElement.style.setProperty(key, value);
  const light = ui.theme === "light";
  root.querySelectorAll("[data-theme-toggle]").forEach(button => {
    button.innerHTML = `${icon(light ? "moon" : "sun")}<span>${light ? "深色" : "浅色"}</span>`;
    button.setAttribute("aria-label", light ? "切换为深色模式" : "切换为浅色模式");
    button.title = light ? "切换为深色模式" : "切换为浅色模式";
  });
  root.querySelectorAll("[data-appearance]").forEach(button => {
    button.title = `主题与外观 · ${themeInfo(ui.themeStyle).name}`;
    button.setAttribute("aria-label", button.title);
  });
}

/** 预览即时应用，写入由应用的队列串行保存，拖动取色器时不反复写磁盘。 */
export function openAppearance({ getUi, update }) {
  if (document.querySelector("[data-appearance-editor]")) return;
  const modal = openModal({ title: "主题与外观", size: "md", body: `
    <div data-appearance-editor>
      <div class="appearance-section"><div class="appearance-label">主题风格<span>选择后即时预览，自动保存</span></div>
        <div class="theme-gallery" role="group" aria-label="主题风格">${THEMES.map(theme => `
          <button class="theme-option" data-theme-style="${theme.id}" aria-label="${esc(theme.name)}">
            <span class="theme-thumbnail thumb-${theme.id}" aria-hidden="true"><span class="thumb-window"><i class="thumb-bar"></i><span class="thumb-content"><i class="thumb-nav"></i><span><i></i><i></i><b></b></span></span></span></span>
            <span class="theme-option-info"><span><strong>${esc(theme.name)}</strong><small>${esc(theme.description)}</small></span><i class="theme-check">${icon("check", "sm")}</i></span>
          </button>`).join("")}</div>
        <p class="theme-caption hint" data-theme-caption></p>
      </div>
      <div class="appearance-section"><div class="appearance-label">显示模式<span>随时切换，自动记住</span></div>
        <div class="mode-options" role="group" aria-label="显示模式">
          <button class="mode-option" data-mode="light">${icon("sun")}浅色</button>
          <button class="mode-option" data-mode="dark">${icon("moon")}深色</button>
        </div>
      </div>
      <div class="appearance-section"><div class="appearance-label">强调色<button class="theme-colors" data-theme-colors>使用主题推荐配色</button></div>
        <div class="color-presets" role="group" aria-label="主题色预设">${COLOR_PRESETS.map(([color, name]) => `
          <button class="color-preset" data-accent="${color}" aria-label="${esc(name)}" style="--swatch:${color}"><i>${icon("check", "sm")}</i><span>${esc(name)}</span></button>`).join("")}</div>
        <div class="custom-color"><label class="color-picker" title="选择自定义主题色"><input type="color" data-color-picker aria-label="自定义主题色" /></label>
          <label class="grow"><span class="field-label">自定义颜色</span><input class="input" data-color-hex aria-label="主题色 HEX" maxlength="7" spellcheck="false" placeholder="#8b8df5" /></label>
          <span class="hint">支持任意 HEX 颜色</span></div>
        <div class="color-error" data-color-error role="status" hidden>请输入 6 位 HEX 颜色，例如 #8B8DF5</div>
      </div>
      <div class="appearance-section"><div class="appearance-label"><label for="color-intensity">彩色程度</label><output data-intensity-label></output></div>
        <input id="color-intensity" type="range" min="0" max="100" step="1" data-color-intensity aria-label="彩色程度" />
        <div class="range-labels"><span>素雅</span><span>明快</span></div>
      </div>
      <div class="appearance-bottom"><span class="hint">修改即时生效并自动保存</span><button class="btn sm ghost" data-appearance-reset>${icon("undo", "sm")}恢复默认配色</button></div>
    </div>`, footer: '<button class="btn primary" data-close>完成</button>' });
  const body = modal.body;
  function sync() {
    const ui = appearanceSettings(getUi());
    const accent = normalizeAccent(ui.accent);
    body.querySelectorAll("[data-theme-style]").forEach(node => node.setAttribute("aria-pressed", String(node.dataset.themeStyle === ui.themeStyle)));
    body.querySelector("[data-theme-caption]").textContent = ["macintosh", "windows-xp"].includes(ui.themeStyle)
      ? "复古主题保留经典窗框配色，强调色用于焦点、链接和部分选中状态。"
      : "主题风格、明暗模式和强调色可独立调整。";
    body.querySelectorAll("[data-mode]").forEach(node => node.setAttribute("aria-pressed", String(node.dataset.mode === ui.theme)));
    body.querySelectorAll("[data-accent]").forEach(node => node.setAttribute("aria-pressed", String(node.dataset.accent === accent)));
    body.querySelector("[data-color-picker]").value = accent;
    body.querySelector("[data-color-hex]").value = accent.toUpperCase();
    body.querySelector("[data-color-hex]").removeAttribute("aria-invalid");
    body.querySelector("[data-color-error]").hidden = true;
    body.querySelector("[data-color-intensity]").value = ui.colorIntensity ?? 65;
    body.querySelector("[data-color-intensity]").style.setProperty("--range-fill", `${ui.colorIntensity ?? 65}%`);
    body.querySelector("[data-intensity-label]").textContent = `${ui.colorIntensity ?? 65}%`;
  }
  body.addEventListener("click", event => {
    const button = event.target.closest("button");
    if (!button) return;
    if (button.dataset.themeStyle) update({ themeStyle: normalizeThemeStyle(button.dataset.themeStyle) });
    if (button.hasAttribute("data-theme-colors")) update({ accent: themeInfo(getUi().themeStyle).accent, colorIntensity: 65 });
    if (button.dataset.mode) update({ theme: button.dataset.mode });
    if (button.dataset.accent) update({ accent: button.dataset.accent });
    if (button.hasAttribute("data-appearance-reset")) update({ accent: DEFAULT_ACCENT, colorIntensity: 65 });
    sync();
  });
  body.addEventListener("input", event => {
    if (event.target.matches("[data-color-picker]")) {
      update({ accent: event.target.value }, false);
      body.querySelector("[data-color-hex]").value = event.target.value.toUpperCase();
      body.querySelectorAll("[data-accent]").forEach(node => node.setAttribute("aria-pressed", String(node.dataset.accent === event.target.value)));
    }
    if (event.target.matches("[data-color-intensity]")) {
      update({ colorIntensity: Number(event.target.value) }, false);
      event.target.style.setProperty("--range-fill", `${event.target.value}%`);
      body.querySelector("[data-intensity-label]").textContent = `${event.target.value}%`;
    }
  });
  body.addEventListener("change", event => {
    if (event.target.matches("[data-color-hex]")) {
      let color = event.target.value.trim();
      if (/^[0-9a-f]{6}$/i.test(color)) color = `#${color}`;
      if (/^#[0-9a-f]{6}$/i.test(color)) update({ accent: normalizeAccent(color) });
      else {
        event.target.setAttribute("aria-invalid", "true");
        body.querySelector("[data-color-error]").hidden = false;
      }
    }
    if (event.target.matches("[data-color-picker]")) update({ accent: event.target.value });
    if (event.target.matches("[data-color-intensity]")) update({ colorIntensity: Number(event.target.value) });
    if (!event.target.matches('[aria-invalid="true"]')) sync();
  });
  body.querySelector("[data-color-hex]").addEventListener("input", event => {
    event.target.removeAttribute("aria-invalid");
    body.querySelector("[data-color-error]").hidden = true;
  });
  sync();
}
