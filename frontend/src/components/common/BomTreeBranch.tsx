import { Link } from "react-router-dom";

import {
  formatCurrency,
  formatItemType,
  formatNumber,
} from "@/components/common/StockStatusBadge";
import { Badge } from "@/components/ui/badge";
import type { BomTreeNode } from "@/types/api";

export function BomTreeBranch({
  node,
  symbol,
  depth = 0,
}: {
  node: BomTreeNode;
  symbol: string;
  depth?: number;
}) {
  return (
    <div className={depth > 0 ? "ml-5 border-l pl-3 pt-1.5" : "pt-1"}>
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <Link
          to={`/inventory/${node.item_id}`}
          className="font-mono text-xs font-semibold text-primary hover:underline"
        >
          {node.sku}
        </Link>
        <span>{node.name}</span>
        <Badge variant="outline">{formatItemType(node.item_type)}</Badge>
        {depth > 0 && (
          <Badge variant="secondary" className="font-mono">
            {formatNumber(node.quantity_per_parent)} / parent (total:{" "}
            {formatNumber(node.cumulative_quantity)} {node.unit_of_measure})
          </Badge>
        )}
        {Number(node.line_cost) > 0 && (
          <Badge variant="outline" className="font-mono text-xs">
            {depth === 0
              ? `Est. BOM Cost: ${formatCurrency(node.line_cost, symbol)}`
              : formatCurrency(node.line_cost, symbol)}
          </Badge>
        )}
        {node.is_informational && (
          <Badge variant="warning">Informational (Factory Internal)</Badge>
        )}
      </div>
      {node.children.map((child) => (
        <BomTreeBranch
          key={`${node.item_id}-${child.item_id}`}
          node={child}
          symbol={symbol}
          depth={depth + 1}
        />
      ))}
    </div>
  );
}
