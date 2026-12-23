import { ExternalLink } from "lucide-react";

import { extractSafeHref } from "@/lib/specUtils";
import { cn } from "@/lib/utils";

interface SpecValueProps {
  value: string;
  specKey?: string | null;
  className?: string;
  truncate?: boolean;
}

export function SpecValue({
  value,
  specKey,
  className,
  truncate = false,
}: SpecValueProps) {
  const href = extractSafeHref(value, specKey);
  if (!href) {
    return (
      <span className={cn(truncate ? "truncate" : "break-all", className)}>
        {value}
      </span>
    );
  }

  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      title={href}
      onClick={(e) => e.stopPropagation()}
      className={cn(
        "inline-flex items-center gap-1 font-medium text-primary underline-offset-2 hover:underline",
        className
      )}
    >
      <span className={truncate ? "truncate" : "break-all"}>{value}</span>
      <ExternalLink className="h-3 w-3 shrink-0" />
    </a>
  );
}
