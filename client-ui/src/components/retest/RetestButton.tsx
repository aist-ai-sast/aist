import { useIsPlatformAdmin } from "../../lib/permissions";
import { canRetest } from "../../lib/findingStatus";
import type { Finding } from "../../types";
import { RetestIcon } from "../findingIcons";

/** Offers a re-test of one finding to a platform administrator; nothing when there is none to offer. */
export default function RetestButton({ finding, onRetest }: { finding: Finding; onRetest: () => void }) {
  const isPlatformAdmin = useIsPlatformAdmin();
  if (!isPlatformAdmin || !canRetest(finding)) return null;
  return (
    <button type="button" className="aist-icon-button h-10" title="Re-test finding" onClick={onRetest}>
      <RetestIcon />
      Re-test
    </button>
  );
}
