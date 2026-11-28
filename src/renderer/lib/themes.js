/** 主题风格与明暗模式分开保存；新增主题在这里登记，并提供按 data-ui-theme 限定的样式。 */
export const DEFAULT_THEME_STYLE = "macos";
export const THEMES = Object.freeze([
  { id: "macos", name: "macOS 经典", description: "中性材质 · 柔和圆角", accent: "#8b8df5" },
  { id: "liquid-glass", name: "Liquid Glass", description: "通透玻璃 · 流光折射", accent: "#65a9ed" },
  { id: "macintosh", name: "Macintosh 1984", description: "初代 Macintosh · 黑白像素", accent: "#454545" },
  { id: "windows-xp", name: "Windows XP", description: "Luna 蓝 · 立体经典", accent: "#2368d8" },
  { id: "terminal", name: "Linux 终端", description: "等宽字符 · 命令行面板", accent: "#79d990" },
].map(theme => Object.freeze(theme)));

export function normalizeThemeStyle(value) {
  return THEMES.some(theme => theme.id === value) ? value : DEFAULT_THEME_STYLE;
}

export function themeInfo(value) {
  return THEMES.find(theme => theme.id === normalizeThemeStyle(value));
}
