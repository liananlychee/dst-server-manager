import test from "node:test";
import assert from "node:assert/strict";
import { appearanceSettings, appearanceTokens, DEFAULT_ACCENT, normalizeAccent } from "../../src/renderer/lib/appearance.js";
import { THEMES, normalizeThemeStyle } from "../../src/renderer/lib/themes.js";

const rgb = value => value.startsWith("#") ? value.slice(1).match(/../g).map(part => parseInt(part, 16)) : value.match(/\d+/g).map(Number);
const luminance = color => rgb(color).map(channel => {
  const value = channel / 255;
  return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
}).reduce((sum, value, i) => sum + value * [0.2126, 0.7152, 0.0722][i], 0);
const contrast = (a, b) => (Math.max(luminance(a), luminance(b)) + .05) / (Math.min(luminance(a), luminance(b)) + .05);

test("主题色只接受完整 HEX，异常输入回退默认颜色", () => {
  for (const value of [null, "#fff", "red", "url(test)", "#aabbcc;display:none"]) assert.equal(normalizeAccent(value), DEFAULT_ACCENT);
  assert.equal(normalizeAccent("#AB12CD"), "#ab12cd");
});

test("极端自选颜色在明暗模式仍可读，彩色程度限制在有效范围", () => {
  for (const theme of ["light", "dark"]) {
    for (const accent of ["#000000", "#ffffff", "#8b8df5", "#ff0000", "#00ff00", "#0000ff", "#ffff00", "#777777"]) {
      const tokens = appearanceTokens({ theme, accent });
      assert.ok(contrast(tokens["--accent-ink"], theme === "light" ? "#f6f6f8" : "#323236") >= 4.5, `${theme} ${accent} label`);
      assert.ok(contrast(tokens["--accent"], tokens["--on-accent"]) >= 4.5, `${theme} ${accent} button`);
      assert.ok(contrast(tokens["--accent-hover"], tokens["--on-accent"]) >= 4.5, `${theme} ${accent} hover`);
    }
  }
  assert.equal(appearanceTokens({ colorIntensity: -10 })["--color-wash"], "0%");
  assert.equal(appearanceTokens({ colorIntensity: 200 })["--color-wash"], "17%");
});

test("旧外观配置沿用经典主题，未知主题安全回退，风格与明暗独立", () => {
  assert.deepEqual(appearanceSettings({ theme: "light", accent: "#55BBA5", colorIntensity: 23 }), {
    theme: "light", themeStyle: "macos", accent: "#55bba5", colorIntensity: 23,
  });
  for (const value of [null, "missing", "url(test)", "windows-xp;display:none"]) assert.equal(normalizeThemeStyle(value), "macos");
  for (const style of THEMES) {
    for (const mode of ["light", "dark"]) {
      const settings = appearanceSettings({ themeStyle: style.id, theme: mode, accent: "#2763b8", colorIntensity: 0 });
      assert.equal(settings.themeStyle, style.id);
      assert.equal(settings.theme, mode);
      assert.equal(settings.accent, "#2763b8");
      assert.equal(settings.colorIntensity, 0);
    }
  }
});

test("各主题明暗表面的强调色有足够对比度，玻璃颜色强度可调", () => {
  const backgrounds = {
    macos: ["#f6f6f8", "#323236"], "liquid-glass": ["#d2e1f0", "#42536c"],
    macintosh: ["#dedede", "#383838"], "windows-xp": ["#dedcca", "#354c63"],
    terminal: ["#dce6d5", "#253b2d"],
  };
  for (const style of THEMES) {
    for (const [i, theme] of ["light", "dark"].entries()) {
      for (const accent of ["#000000", "#ffffff", "#ff0000", "#00ff00", "#0000ff", style.accent]) {
        const tokens = appearanceTokens({ themeStyle: style.id, theme, accent });
        assert.ok(contrast(tokens["--accent-ink"], backgrounds[style.id][i]) >= 4.5, `${style.id} ${theme} ${accent}`);
        assert.ok(contrast(tokens["--accent"], tokens["--on-accent"]) >= 4.5);
      }
    }
  }
  assert.match(appearanceTokens({ colorIntensity: 0 })["--glass-halo"], /, 0\)$/);
  assert.notEqual(appearanceTokens({ colorIntensity: 100 })["--glass-halo"], appearanceTokens({ colorIntensity: 0 })["--glass-halo"]);
});
