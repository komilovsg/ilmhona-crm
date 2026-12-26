/** New Year decorations are shown from 15 December to 14 January inclusive, by the viewer's local date. */
export function isNewYearSeason(date: Date = new Date()): boolean {
  const month = date.getMonth();
  const day = date.getDate();

  return (month === 11 && day >= 15) || (month === 0 && day <= 14);
}

export function newYearGreeting(date: Date = new Date()): string {
  const year = date.getFullYear();

  return date.getMonth() === 11 ? `С Наступающим ${year + 1}!` : `С Новым ${year} годом!`;
}
