import type { Finding } from "../../types";
import { RetestIcon } from "../findingIcons";

const STAGE = { queued: "Re-test queued", running: "Re-testing now" };

/** Says that a finding is already being re-tested. */
export default function RetestBadge({ stage }: { stage: NonNullable<Finding["retest"]> }) {
  return (
    <span className="inline-flex items-center gap-1.5 rounded-full border border-sky-400/50 bg-sky-400/10 px-3 py-1 text-xs text-sky-300">
      <RetestIcon />
      {STAGE[stage]}
    </span>
  );
}
