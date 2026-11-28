/** 查询失败显示未知，停服显示零；旧 agent 沿用数组计数。 */
export function onlineCount(room) {
  if (room.running === false) return 0;
  if (room.playersAvailable === false) return null;
  if (Object.hasOwn(room, "playerCount")) return Number.isInteger(room.playerCount) && room.playerCount >= 0 ? room.playerCount : null;
  return room.players?.length || 0;
}

export const onlineText = room => onlineCount(room) ?? "—";
export function onlineTotal(rooms) {
  const counts = rooms.map(onlineCount);
  return counts.includes(null) ? null : counts.reduce((sum, count) => sum + count, 0);
}
