import { AlertTriangle, Archive, CheckCircle2, XCircle } from "lucide-react";

import { Badge } from "@/components/ui/badge";

interface StockStatusBadgeProps {
  status: string;
}

export function StockStatusBadge({ status }: StockStatusBadgeProps) {
  if (status === "archived") {
    return (
      <Badge variant="secondary">
        <Archive className="h-3 w-3" />
        Archived
      </Badge>
    );
  }
  if (status === "out_of_stock") {
    return (
      <Badge variant="destructive">
        <XCircle className="h-3 w-3" />
        Out of Stock
      </Badge>
    );
  }
  if (status === "below_zero") {
    return (
      <Badge variant="destructive">
        <XCircle className="h-3 w-3" />
        Below Zero
      </Badge>
    );
  }
  if (status === "service") {
    return <Badge variant="outline">Service</Badge>;
  }
  if (status === "low_stock") {
    return (
      <Badge variant="warning">
        <AlertTriangle className="h-3 w-3" />
        Low Stock
      </Badge>
    );
  }
  return (
    <Badge variant="success">
      <CheckCircle2 className="h-3 w-3" />
      In Stock
    </Badge>
  );
}

export function formatItemType(itemType: string): string {
  switch (itemType) {
    case "goods":
      return "Goods";
    case "component":
      return "Component";
    case "factory_module":
      return "Factory Module";
    case "custom_module":
      return "Custom Module";
    case "finished_device":
      return "Finished Machine";
    case "service":
      return "Service";
    default:
      return itemType;
  }
}

export function formatNumber(value: string | number): string {
  const num = typeof value === "number" ? value : Number(value);
  if (Number.isNaN(num)) return String(value);
  return Number.isInteger(num) ? String(num) : num.toFixed(4).replace(/\.?0+$/, "");
}

export function formatCurrency(
  value: string | number | null | undefined,
  symbol = "৳"
): string {
  if (value === null || value === undefined || value === "") return "—";
  const num = typeof value === "number" ? value : Number(value);
  if (Number.isNaN(num)) return "—";
  const absFormatted = Math.abs(num).toLocaleString(undefined, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  return num < 0 ? `-${symbol}${absFormatted}` : `${symbol}${absFormatted}`;
}
