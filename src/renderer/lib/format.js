export function humanSize(bytes) {
  const value = Number(bytes) || 0;
  if (value <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let index = 0;
  let size = value;
  while (size >= 1024 && index < units.length - 1) {
    size /= 1024;
    index += 1;
  }
  return `${size.toFixed(index === 0 ? 0 : 1)} ${units[index]}`;
}

export function humanDuration(seconds) {
  const value = Math.max(0, Math.floor(Number(seconds) || 0));
  const days = Math.floor(value / 86400);
  const hours = Math.floor((value % 86400) / 3600);
  const minutes = Math.floor((value % 3600) / 60);
  const secs = value % 60;
  if (days) return `${days}天 ${hours}小时`;
  if (hours) return `${hours}小时 ${minutes}分`;
  if (minutes) return `${minutes}分 ${secs}秒`;
  return `${secs}秒`;
}

export function dateTime(value) {
  if (!value) return "-";
  const date = new Date(Number(value) * (Number(value) < 1e12 ? 1000 : 1));
  if (Number.isNaN(date.getTime())) return "-";
  const pad = (n) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

export function relativeTime(value) {
  if (!value) return "从未";
  const target = Number(value) * (Number(value) < 1e12 ? 1000 : 1);
  const diff = Math.floor((Date.now() - target) / 1000);
  if (diff < 60) return "刚刚";
  if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
  if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`;
  if (diff < 86400 * 30) return `${Math.floor(diff / 86400)} 天前`;
  return dateTime(value);
}

export const GAME_MODES = {
  survival: "生存",
  endless: "无尽",
  wilderness: "荒野",
  quagmire: "暴食",
  lavaarena: "熔炉",
};

export const INTENTIONS = {
  cooperative: "合作",
  social: "社交",
  competitive: "竞争",
  madness: "疯狂",
};

// 与当前游戏包官方简体中文的 STRINGS.CHARACTER_NAMES 一致；模组角色保留自身 ID。
const CHARACTER_NAMES = {
  walter: "沃尔特", wanda: "旺达", warly: "沃利", wathgrithr: "薇格弗德", waxwell: "麦斯威尔",
  webber: "韦伯", wendy: "温蒂", wes: "韦斯", wickerbottom: "薇克巴顿女士", willow: "薇洛",
  wilson: "威尔逊.P.希格斯伯里", winona: "薇诺娜", wolfgang: "沃尔夫冈", wonkey: "芜猴",
  woodie: "伍迪", wormwood: "沃姆伍德", wortox: "沃拓克斯", wurt: "沃特", wx78: "WX-78",
};
export const characterName = prefab => prefab ? (Object.hasOwn(CHARACTER_NAMES, prefab) ? CHARACTER_NAMES[prefab] : prefab) : "角色未选择";
