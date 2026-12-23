import { Badge } from "@/components/ui/badge";
import { ALL_BRANCHES, getActiveBranch } from "@/lib/branch";

/** Branch code of a document, shown only while "All branches" is selected (a single-branch
 *  view lists that branch's documents only, so the code would be noise). */
export function BranchBadge({ code }: { code?: string | null }) {
  if (!code || getActiveBranch() !== ALL_BRANCHES) return null;
  return (
    <Badge variant="outline" className="ml-1 font-mono text-[10px]" title="Branch">
      {code}
    </Badge>
  );
}
