/**
 * Dropdowns with an inline "+ Add new ..." action for master data (vendors, customers,
 * items, GL accounts, warehouses).
 *
 * Every quick-add goes through the SAME create endpoint as the record's own page
 * (POST /recipients, /items, /accounting/accounts, /locations), so it gets the same
 * validation, numbering and audit trail, and it immediately appears wherever that record
 * is normally managed (all caches listing it are refreshed through `refreshEntityLists`).
 * The new record is then selected in the dropdown that created it.
 *
 * Each dropdown restricts what can be created to what that dropdown can actually show
 * (a vendor field creates vendors, a bank field creates Cash/Bank accounts, ...). Control
 * accounts are never quick-created.
 */
import { type QueryClient, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import {
  Children,
  Fragment,
  isValidElement,
  type ReactNode,
  useEffect,
  useState,
} from "react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { useAuth } from "@/features/auth/useAuth";
import { COSTS_PERMISSION } from "@/lib/costs";
import {
  QUICK_ADD_SUBTYPES,
  subtypeLabel,
  suggestAccountCode,
  typeOfSubtype,
} from "@/lib/accounts";
import { ApiError, apiRequest } from "@/lib/api";
import { cn } from "@/lib/utils";
import type {
  Account,
  AccountSubtype,
  InventoryItem,
  ItemType,
  Location,
  LocationType,
  Recipient,
  SystemSetting,
} from "@/types/api";

export type EntityKind = "recipient" | "item" | "account" | "location";

/** Every query-key prefix whose data lists records of this kind. */
const ENTITY_QUERY_PREFIXES: Record<EntityKind, string[][]> = {
  recipient: [["recipients"], ["payables", "vendors"], ["sales", "customers"], ["items", "suggestions"]],
  item: [
    ["items"],
    ["item"],
    ["balances"],
    ["variant-groups"],
    ["brands"],
  ],
  account: [["accounts"], ["accounting"], ["banking", "accounts"]],
  location: [["locations"], ["balances"]],
};

/** Refresh every list that shows this kind of record (waits for active refetches). */
export async function refreshEntityLists(qc: QueryClient, kind: EntityKind): Promise<void> {
  await Promise.all(
    ENTITY_QUERY_PREFIXES[kind].map((queryKey) => qc.invalidateQueries({ queryKey }))
  );
}

const ADD_VALUE = "__quick_add__";

interface CreatedOption {
  id: string;
  label: string;
}

/** True when `children` already render an <option> with this value (arrays/fragments included). */
function hasOption(children: ReactNode, value: string): boolean {
  let found = false;
  Children.forEach(children, (child) => {
    if (found || !isValidElement(child)) return;
    const props = child.props as { value?: unknown; children?: ReactNode };
    if (child.type === "option" && props.value === value) found = true;
    else if (child.type === Fragment) found = hasOption(props.children, value);
  });
  return found;
}

interface ShellProps {
  id?: string;
  value: string;
  onChange: (value: string) => void;
  disabled?: boolean;
  className?: string;
  canAdd: boolean;
  addLabel: string;
  onAdd: () => void;
  children: ReactNode;
  required?: boolean;
  /** Record just created here; shown even if the page's list does not include it (yet). */
  created: CreatedOption | null;
}

/** Classes that position the field in its parent grid/flex row (applied to the wrapper). */
const LAYOUT_CLASS = /^(col-span-|row-span-|flex-|grow|shrink|basis-|self-|order-|max-w-|min-w-|w-)/;

function splitLayoutClasses(className?: string): { outer: string; inner: string } {
  const tokens = (className ?? "").split(/\s+/).filter(Boolean);
  return {
    outer: tokens.filter((t) => LAYOUT_CLASS.test(t)).join(" "),
    inner: tokens.filter((t) => !LAYOUT_CLASS.test(t)).join(" "),
  };
}

/** Native select + "+ Add new" option and button. */
function QuickAddShell({
  id,
  value,
  onChange,
  disabled,
  className,
  canAdd,
  addLabel,
  onAdd,
  children,
  required,
  created,
}: ShellProps) {
  const show = canAdd && !disabled;
  const { outer, inner } = splitLayoutClasses(className);
  const needsFallback = created !== null && value === created.id && !hasOption(children, value);
  return (
    <div className={cn("flex min-w-0 items-center gap-1.5", outer)}>
      <Select
        id={id}
        className={cn("min-w-0 flex-1", inner)}
        value={value}
        disabled={disabled}
        required={required}
        onChange={(e) => {
          if (e.target.value === ADD_VALUE) {
            onAdd();
            return;
          }
          onChange(e.target.value);
        }}
      >
        {children}
        {needsFallback && <option value={created.id}>{created.label}</option>}
        {show && <option value={ADD_VALUE}>{addLabel}</option>}
      </Select>
      {show && (
        <Button
          type="button"
          variant="outline"
          size="icon"
          className="h-9 w-9 shrink-0"
          title={addLabel}
          aria-label={addLabel}
          onClick={onAdd}
        >
          <Plus className="h-3.5 w-3.5" />
        </Button>
      )}
    </div>
  );
}

/** Dialog body that does not leak clicks / Enter presses to the page or form behind it. */
function QuickAddDialog({
  open,
  onOpenChange,
  title,
  description,
  error,
  pending,
  canSave,
  onSave,
  children,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description: string;
  error: string | null;
  pending: boolean;
  canSave: boolean;
  onSave: () => void;
  children: ReactNode;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        className="max-w-lg"
        onClick={(e) => e.stopPropagation()}
        onKeyDown={(e) => {
          e.stopPropagation();
          if (e.key === "Enter" && (e.target as HTMLElement).tagName === "INPUT") {
            e.preventDefault();
            if (canSave && !pending) onSave();
          }
        }}
      >
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>{description}</DialogDescription>
        </DialogHeader>
        <div className="grid gap-3 sm:grid-cols-2">{children}</div>
        {error && <p className="text-sm text-destructive">{error}</p>}
        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button type="button" disabled={!canSave || pending} onClick={onSave}>
            {pending ? "Saving..." : "Save & select"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function Field({
  label,
  children,
  wide,
}: {
  label: string;
  children: ReactNode;
  wide?: boolean;
}) {
  return (
    <div className={`space-y-1 ${wide ? "sm:col-span-2" : ""}`}>
      <Label className="text-xs">{label}</Label>
      {children}
    </div>
  );
}

interface CommonSelectProps<T> {
  id?: string;
  value: string;
  /** `created` is passed only when the value comes from a quick-add (the list may still be refetching). */
  onChange: (value: string, created?: T) => void;
  disabled?: boolean;
  className?: string;
  required?: boolean;
  /** Set false where a newly created record could not appear in this list (e.g. "in stock only"). */
  allowAdd?: boolean;
  /** Existing <option> elements, exactly as the page rendered them before. */
  children: ReactNode;
}

// --------------------------------------------------------------------- contacts

export function PartyQuickAddSelect({
  partyType,
  allowAdd = true,
  ...props
}: CommonSelectProps<Recipient> & { partyType: "vendor" | "customer" }) {
  const { hasPermission } = useAuth();
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [created, setCreated] = useState<CreatedOption | null>(null);
  const [name, setName] = useState("");
  const [company, setCompany] = useState("");
  const [phone, setPhone] = useState("");
  const [email, setEmail] = useState("");
  const [terms, setTerms] = useState("30");
  const [creditLimit, setCreditLimit] = useState("");
  const noun = partyType === "vendor" ? "vendor" : "customer";

  const mut = useMutation<Recipient, ApiError>({
    mutationFn: () =>
      apiRequest<Recipient>("/recipients", {
        method: "POST",
        body: JSON.stringify({
          recipient_type: partyType,
          name: name.trim(),
          company_name: company.trim() || null,
          phone: phone.trim() || null,
          email: email.trim() || null,
          payment_terms_days: Number(terms) >= 0 && terms !== "" ? Number(terms) : 30,
          credit_limit: partyType === "customer" && creditLimit.trim() ? creditLimit.trim() : null,
        }),
      }),
    onSuccess: async (record) => {
      await refreshEntityLists(qc, "recipient");
      setCreated({ id: record.id, label: record.name });
      props.onChange(record.id, record);
      setOpen(false);
    },
  });

  const start = () => {
    setName("");
    setCompany("");
    setPhone("");
    setEmail("");
    setTerms("30");
    setCreditLimit("");
    mut.reset();
    setOpen(true);
  };

  return (
    <>
      <QuickAddShell
        {...props}
        canAdd={allowAdd && hasPermission("shipments:prepare")}
        addLabel={`+ Add new ${noun}...`}
        onAdd={start}
        created={created}
      />
      <QuickAddDialog
        open={open}
        onOpenChange={setOpen}
        title={`New ${noun}`}
        description={`Saved to ${partyType === "vendor" ? "Vendors" : "Customers"} like any other ${noun}; add addresses and details there later.`}
        error={mut.isError ? mut.error.message : null}
        pending={mut.isPending}
        canSave={name.trim().length > 0}
        onSave={() => mut.mutate()}
      >
        <Field label="Name *" wide>
          <Input autoFocus value={name} onChange={(e) => setName(e.target.value)} />
        </Field>
        <Field label="Company">
          <Input value={company} onChange={(e) => setCompany(e.target.value)} />
        </Field>
        <Field label="Phone">
          <Input value={phone} onChange={(e) => setPhone(e.target.value)} />
        </Field>
        <Field label="Email">
          <Input type="email" value={email} onChange={(e) => setEmail(e.target.value)} />
        </Field>
        <Field label="Payment terms (days)">
          <Input inputMode="numeric" value={terms} onChange={(e) => setTerms(e.target.value)} />
        </Field>
        {partyType === "customer" && (
          <Field label="Credit limit (optional)">
            <Input
              inputMode="decimal"
              value={creditLimit}
              onChange={(e) => setCreditLimit(e.target.value)}
            />
          </Field>
        )}
      </QuickAddDialog>
    </>
  );
}

// ------------------------------------------------------------------------ items

const ITEM_TYPE_LABEL: Record<ItemType, string> = {
  goods: "Goods",
  component: "Component / part",
  factory_module: "Factory module",
  custom_module: "Custom module",
  finished_device: "Finished product / machine",
  service: "Service",
};

/** Types a shop creates. The other types belong to the hidden assembly modules. */
export const ALL_ITEM_TYPES: ItemType[] = ["goods", "service"];

/** Stock-holding item types (everything except services). */
export const PHYSICAL_ITEM_TYPES: ItemType[] = ["goods"];

/** Item types a BOM line may use for the given output type (mirrors the BOM pickers' filters). */
export function bomChildTypes(outputType?: ItemType | ""): ItemType[] {
  if (outputType === "factory_module") return ["component"];
  if (outputType === "custom_module") return ["component", "factory_module", "custom_module"];
  return ["component", "custom_module", "factory_module", "finished_device", "goods"];
}

export function ItemQuickAddSelect({
  allowedTypes = ALL_ITEM_TYPES,
  allowAdd = true,
  ...props
}: CommonSelectProps<InventoryItem> & { allowedTypes?: ItemType[] }) {
  const { hasPermission } = useAuth();
  const canSeeCosts = hasPermission(COSTS_PERMISSION);
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [created, setCreated] = useState<CreatedOption | null>(null);
  const [sku, setSku] = useState("");
  const [name, setName] = useState("");
  const [itemType, setItemType] = useState<ItemType>(allowedTypes[0]);
  const [unit, setUnit] = useState("pcs");
  const [cost, setCost] = useState("");
  const [price, setPrice] = useState("");
  const [serialized, setSerialized] = useState(false);
  const [trackBatch, setTrackBatch] = useState(false);
  const [trackExpiry, setTrackExpiry] = useState(false);
  const canTrack = itemType === "goods" && !serialized;

  const settingsQuery = useQuery({
    queryKey: ["settings"],
    queryFn: () => apiRequest<SystemSetting>("/settings"),
    enabled: open,
  });
  const units = settingsQuery.data?.allowed_units ?? ["pcs"];

  const mut = useMutation<InventoryItem, ApiError>({
    mutationFn: () =>
      apiRequest<InventoryItem>("/items", {
        method: "POST",
        body: JSON.stringify({
          sku: sku.trim(),
          name: name.trim(),
          item_type: itemType,
          unit_of_measure: unit,
          ...(canSeeCosts ? { unit_cost: cost.trim() || "0" } : {}),
          selling_price: price.trim() || null,
          is_serialized: itemType === "service" ? false : serialized,
          track_batch: canTrack && trackBatch,
          track_expiry: canTrack && trackExpiry,
        }),
      }),
    onSuccess: async (record) => {
      await refreshEntityLists(qc, "item");
      setCreated({ id: record.id, label: `${record.sku} — ${record.name}` });
      props.onChange(record.id, record);
      setOpen(false);
    },
  });

  const start = () => {
    setSku("");
    setName("");
    setItemType(allowedTypes[0]);
    setUnit("pcs");
    setCost("");
    setPrice("");
    setSerialized(false);
    setTrackBatch(false);
    setTrackExpiry(false);
    mut.reset();
    setOpen(true);
  };

  return (
    <>
      <QuickAddShell
        {...props}
        canAdd={allowAdd && hasPermission("items:write")}
        addLabel="+ Add new item..."
        onAdd={start}
        created={created}
      />
      <QuickAddDialog
        open={open}
        onOpenChange={setOpen}
        title="New item"
        description="Created in the item catalogue (Inventory) exactly like + New Item; complete category, barcode and other details there later. It starts with zero stock."
        error={mut.isError ? mut.error.message : null}
        pending={mut.isPending}
        canSave={sku.trim().length > 0 && name.trim().length > 0}
        onSave={() => mut.mutate()}
      >
        <Field label="SKU *">
          <Input
            autoFocus
            className="font-mono"
            value={sku}
            onChange={(e) => setSku(e.target.value.toUpperCase())}
          />
        </Field>
        <Field label="Type">
          <Select value={itemType} onChange={(e) => setItemType(e.target.value as ItemType)}>
            {allowedTypes.map((t) => (
              <option key={t} value={t}>
                {ITEM_TYPE_LABEL[t]}
              </option>
            ))}
          </Select>
        </Field>
        <Field label="Name *" wide>
          <Input value={name} onChange={(e) => setName(e.target.value)} />
        </Field>
        <Field label="Unit">
          <Select value={unit} onChange={(e) => setUnit(e.target.value)}>
            {units.map((u) => (
              <option key={u} value={u}>
                {u}
              </option>
            ))}
          </Select>
        </Field>
        {canSeeCosts && (
          <Field label="Unit cost">
            <Input inputMode="decimal" value={cost} onChange={(e) => setCost(e.target.value)} />
          </Field>
        )}
        <Field label="Selling price">
          <Input inputMode="decimal" value={price} onChange={(e) => setPrice(e.target.value)} />
        </Field>
        {itemType !== "service" && (
          <label className="flex items-center gap-2 self-end pb-2 text-sm">
            <input
              type="checkbox"
              checked={serialized}
              onChange={(e) => setSerialized(e.target.checked)}
            />
            Track individual serial numbers
          </label>
        )}
        {canTrack && (
          <div className="flex flex-wrap gap-4 text-sm">
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={trackBatch}
                onChange={(e) => setTrackBatch(e.target.checked)}
              />
              Batch numbers
            </label>
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={trackExpiry}
                onChange={(e) => setTrackExpiry(e.target.checked)}
              />
              Expiry dates
            </label>
          </div>
        )}
      </QuickAddDialog>
    </>
  );
}

// --------------------------------------------------------------------- accounts

export function AccountQuickAddSelect({
  allowedSubtypes = QUICK_ADD_SUBTYPES.postable,
  allowAdd = true,
  ...props
}: CommonSelectProps<Account> & { allowedSubtypes?: AccountSubtype[] }) {
  const { hasPermission } = useAuth();
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [created, setCreated] = useState<CreatedOption | null>(null);
  const [subtype, setSubtype] = useState<AccountSubtype>(allowedSubtypes[0]);
  const [code, setCode] = useState("");
  const [name, setName] = useState("");

  const accountsQuery = useQuery({
    queryKey: ["accounting", "accounts"],
    queryFn: () => apiRequest<Account[]>("/accounting/accounts"),
    enabled: open,
  });
  const codes = (accountsQuery.data ?? []).map((a) => a.code);
  const accType = typeOfSubtype(subtype);

  // Suggest the next free code when the dialog opens or the account kind changes.
  useEffect(() => {
    if (open && accountsQuery.data) {
      setCode(suggestAccountCode(accType, accountsQuery.data.map((a) => a.code)));
    }
  }, [open, accType, accountsQuery.data]);

  const mut = useMutation<Account, ApiError>({
    mutationFn: () =>
      apiRequest<Account>("/accounting/accounts", {
        method: "POST",
        body: JSON.stringify({
          code: code.trim(),
          name: name.trim(),
          account_type: accType,
          account_subtype: subtype,
        }),
      }),
    onSuccess: async (record) => {
      await refreshEntityLists(qc, "account");
      setCreated({ id: record.id, label: `${record.code} — ${record.name}` });
      props.onChange(record.id, record);
      setOpen(false);
    },
  });

  const start = () => {
    setSubtype(allowedSubtypes[0]);
    setName("");
    setCode("");
    mut.reset();
    setOpen(true);
  };
  const duplicate = code.trim() !== "" && codes.includes(code.trim());
  const isBank = allowedSubtypes.length === 1 && allowedSubtypes[0] === "cash_bank";

  return (
    <>
      <QuickAddShell
        {...props}
        canAdd={allowAdd && hasPermission("accounting:write")}
        addLabel={isBank ? "+ Add new bank / cash account..." : "+ Add new account..."}
        onAdd={start}
        created={created}
      />
      <QuickAddDialog
        open={open}
        onOpenChange={setOpen}
        title={isBank ? "New bank / cash account" : "New GL account"}
        description="Added to the Chart of Accounts exactly like + New Account. Only account kinds this field accepts are offered; control accounts are created in Chart of Accounts."
        error={mut.isError ? mut.error.message : duplicate ? `Code ${code} already exists` : null}
        pending={mut.isPending}
        canSave={code.trim().length > 0 && name.trim().length > 0 && !duplicate}
        onSave={() => mut.mutate()}
      >
        {allowedSubtypes.length > 1 && (
          <Field label="Account kind" wide>
            <Select
              value={subtype}
              onChange={(e) => setSubtype(e.target.value as AccountSubtype)}
            >
              {allowedSubtypes.map((s) => (
                <option key={s} value={s}>
                  {typeOfSubtype(s).toUpperCase()} — {subtypeLabel(s)}
                </option>
              ))}
            </Select>
          </Field>
        )}
        <Field label="Code *">
          <Input
            className="font-mono"
            value={code}
            onChange={(e) => setCode(e.target.value.trim())}
          />
        </Field>
        <Field label="Name *">
          <Input autoFocus value={name} onChange={(e) => setName(e.target.value)} />
        </Field>
      </QuickAddDialog>
    </>
  );
}

// -------------------------------------------------------------------- locations

export function LocationQuickAddSelect({
  defaultType = "warehouse",
  allowAdd = true,
  ...props
}: CommonSelectProps<Location> & { defaultType?: LocationType }) {
  const { hasPermission } = useAuth();
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [created, setCreated] = useState<CreatedOption | null>(null);
  const [code, setCode] = useState("");
  const [name, setName] = useState("");
  const [locType, setLocType] = useState<LocationType>(defaultType);

  const mut = useMutation<Location, ApiError>({
    mutationFn: () =>
      apiRequest<Location>("/locations", {
        method: "POST",
        body: JSON.stringify({ code: code.trim(), name: name.trim(), location_type: locType }),
      }),
    onSuccess: async (record) => {
      await refreshEntityLists(qc, "location");
      setCreated({ id: record.id, label: `${record.code} — ${record.name}` });
      props.onChange(record.id, record);
      setOpen(false);
    },
  });

  const start = () => {
    setCode("");
    setName("");
    setLocType(defaultType);
    mut.reset();
    setOpen(true);
  };
  const codeOk = /^[A-Za-z0-9_-]+$/.test(code.trim());

  return (
    <>
      <QuickAddShell
        {...props}
        canAdd={allowAdd && hasPermission("locations:write")}
        addLabel="+ Add new warehouse / location..."
        onAdd={start}
        created={created}
      />
      <QuickAddDialog
        open={open}
        onOpenChange={setOpen}
        title="New warehouse / location"
        description="Added to Users & Settings → Locations exactly like a normal location."
        error={
          mut.isError
            ? mut.error.message
            : code.trim() && !codeOk
              ? "Code may only contain letters, digits, - and _"
              : null
        }
        pending={mut.isPending}
        canSave={codeOk && name.trim().length > 0}
        onSave={() => mut.mutate()}
      >
        <Field label="Code *">
          <Input
            autoFocus
            className="font-mono"
            value={code}
            onChange={(e) => setCode(e.target.value.toUpperCase())}
          />
        </Field>
        <Field label="Type">
          <Select value={locType} onChange={(e) => setLocType(e.target.value as LocationType)}>
            <option value="warehouse">Warehouse</option>
            <option value="box">Box</option>
          </Select>
        </Field>
        <Field label="Name *" wide>
          <Input value={name} onChange={(e) => setName(e.target.value)} />
        </Field>
      </QuickAddDialog>
    </>
  );
}
