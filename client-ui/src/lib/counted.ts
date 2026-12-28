/** A number with its noun, as "1 step" or "3 steps". */
export const counted = (count: number, noun: string) => `${count} ${noun}${count === 1 ? "" : "s"}`;
