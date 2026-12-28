import { counted } from "../../lib/counted";
import { KIND, term } from "./terms.jsx";

/**
 * Which items changed status or arrived between two snapshots of one queue, in words; failing those,
 * a new revision; "" when there is neither.
 */
export function whatMoved(before, after) {
  if (!before?.page || !after?.page) return "";
  const was = new Map(before.page.items.map((item) => [item.item_id, item.status]));
  const arrived = after.page.items.filter((item) => !was.has(item.item_id)).length;
  const moved = after.page.items.filter(
    (item) => was.has(item.item_id) && was.get(item.item_id) !== item.status,
  );
  const parts = [];
  if (moved.length === 1)
    parts.push(`${moved[0].item_id} is now ${term(after, KIND.status, moved[0].status).label}`);
  else if (moved.length) parts.push(`${moved.length} items changed status`);
  if (arrived) parts.push(counted(arrived, "new item"));
  if (!parts.length && before.page.revision !== after.page.revision)
    parts.push(`revision ${after.page.revision}`);
  return parts.join(", ");
}
