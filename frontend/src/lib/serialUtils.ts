export function serialDetailUrl(serialNumber: string): string {
  return `/serials/${encodeURIComponent(serialNumber)}`;
}

export function formatSerialStatus(status: string): string {
  switch (status) {
    case "in_stock":
      return "In Stock (Available)";
    case "consumed_in_assembly":
      return "Attached (In Assembly)";
    case "reserved":
      return "Reserved (Shipment)";
    case "shipped":
      return "Shipped";
    case "delivered":
      return "Delivered";
    case "returned_pending":
      return "Returned (Inspection)";
    case "damaged":
      return "Damaged";
    case "scrapped":
      return "Scrapped";
    case "disassembled":
      return "Disassembled";
    default:
      return status.replace(/_/g, " ");
  }
}

export function serialStatusVariant(
  status: string
): "default" | "secondary" | "success" | "warning" | "destructive" | "outline" {
  switch (status) {
    case "in_stock":
      return "success";
    case "consumed_in_assembly":
    case "reserved":
    case "shipped":
      return "default";
    case "delivered":
      return "secondary";
    case "returned_pending":
      return "warning";
    case "damaged":
    case "scrapped":
    case "disassembled":
      return "destructive";
    default:
      return "outline";
  }
}
