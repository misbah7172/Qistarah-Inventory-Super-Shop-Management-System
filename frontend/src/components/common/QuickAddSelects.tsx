import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Plus, X } from "lucide-react";
import { type ReactNode, useState } from "react";

import { CategoryOptions } from "@/components/common/CatalogueBits";
import { refreshEntityLists } from "@/components/common/QuickAddEntity";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { useAuth } from "@/features/auth/useAuth";
import { ApiError, apiRequest } from "@/lib/api";
import type {
  Brand,
  Category,
  Location,
  LocationType,
  Recipient,
  RecipientAddress,
  RecipientType,
  SystemSetting,
} from "@/types/api";

interface InlineAddSelectShellProps {
  id?: string;
  value: string;
  onValueChange: (val: string) => void;
  disabled?: boolean;
  canAdd: boolean;
  addLabel: string;
  showInline: boolean;
  onToggleInline: (open: boolean) => void;
  inlinePanel: ReactNode;
  children: ReactNode;
  className?: string;
}

function InlineAddSelectShell({
  id,
  value,
  onValueChange,
  disabled,
  canAdd,
  addLabel,
  showInline,
  onToggleInline,
  inlinePanel,
  children,
  className,
}: InlineAddSelectShellProps) {
  return (
    <div className="space-y-2">
      <div className="flex items-center gap-1.5">
        <Select
          id={id}
          className={className}
          value={value}
          disabled={disabled}
          onChange={(e) => {
            if (e.target.value === "__add_new__") {
              onToggleInline(true);
              return;
            }
            onValueChange(e.target.value);
          }}
        >
          {children}
          {canAdd && !disabled && <option value="__add_new__">{addLabel}</option>}
        </Select>
        {canAdd && !disabled && (
          <Button
            type="button"
            variant="outline"
            size="icon"
            className="h-9 w-9 shrink-0"
            onClick={() => onToggleInline(!showInline)}
            title={addLabel}
            aria-label={addLabel}
          >
            {showInline ? <X className="h-3.5 w-3.5" /> : <Plus className="h-3.5 w-3.5" />}
          </Button>
        )}
      </div>
      {showInline && canAdd && !disabled && (
        <div className="space-y-2 rounded-md border border-primary/30 bg-muted/40 p-2.5">
          {inlinePanel}
        </div>
      )}
    </div>
  );
}

export function CategorySelectField({
  id,
  value,
  onChange,
  categories,
  disabled,
}: {
  id?: string;
  value: string;
  onChange: (categoryId: string) => void;
  categories: Category[];
  disabled?: boolean;
}) {
  const { hasPermission } = useAuth();
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const canAdd = hasPermission("categories:write");

  const createMut = useMutation<Category, ApiError>({
    mutationFn: () =>
      apiRequest<Category>("/categories", {
        method: "POST",
        body: JSON.stringify({ name: name.trim() }),
      }),
    onSuccess: (created) => {
      queryClient.invalidateQueries({ queryKey: ["categories"] });
      onChange(created.id);
      setName("");
      setOpen(false);
    },
  });

  const handleSave = () => {
    if (!name.trim() || createMut.isPending) return;
    createMut.mutate();
  };

  return (
    <InlineAddSelectShell
      id={id}
      value={value}
      onValueChange={onChange}
      disabled={disabled}
      canAdd={canAdd}
      addLabel="+ Add new category..."
      showInline={open}
      onToggleInline={(next) => {
        setOpen(next);
        if (!next) createMut.reset();
      }}
      inlinePanel={
        <>
          <div className="text-xs font-medium text-muted-foreground">New Category</div>
          {createMut.isError && (
            <p className="text-xs text-destructive">{createMut.error.message}</p>
          )}
          <div className="flex gap-1.5">
            <Input
              className="h-8 bg-background text-xs"
              placeholder="Enter category name..."
              value={name}
              onChange={(e) => setName(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  e.stopPropagation();
                  handleSave();
                }
              }}
            />
            <Button
              type="button"
              size="sm"
              className="h-8 px-2.5 text-xs"
              disabled={!name.trim() || createMut.isPending}
              onClick={handleSave}
            >
              {createMut.isPending ? "Adding..." : "Add"}
            </Button>
          </div>
        </>
      }
    >
      <option value="">Uncategorized</option>
      <CategoryOptions categories={categories} />
    </InlineAddSelectShell>
  );
}

export function BrandSelectField({
  id,
  value,
  onChange,
  brands,
  suggestedName = "",
}: {
  id?: string;
  value: string;
  onChange: (brandId: string) => void;
  brands: Brand[];
  /** Pre-filled name for a new brand, e.g. one read from a scanned QR code. */
  suggestedName?: string;
}) {
  const { hasPermission } = useAuth();
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const canAdd = hasPermission("categories:write");

  const createMut = useMutation<Brand, ApiError>({
    mutationFn: () =>
      apiRequest<Brand>("/brands", {
        method: "POST",
        body: JSON.stringify({ name: name.trim() }),
      }),
    onSuccess: async (created) => {
      await queryClient.invalidateQueries({ queryKey: ["brands"] });
      void queryClient.invalidateQueries({ queryKey: ["items", "suggestions"] });
      onChange(created.id);
      setName("");
      setOpen(false);
    },
  });

  const handleSave = () => {
    if (!name.trim() || createMut.isPending) return;
    createMut.mutate();
  };

  return (
    <InlineAddSelectShell
      id={id}
      value={value}
      onValueChange={onChange}
      canAdd={canAdd}
      addLabel="+ Add new brand..."
      showInline={open}
      onToggleInline={(next) => {
        setOpen(next);
        setName(next ? suggestedName : "");
        if (!next) createMut.reset();
      }}
      inlinePanel={
        <>
          <div className="text-xs font-medium text-muted-foreground">New Brand</div>
          {createMut.isError && (
            <p className="text-xs text-destructive">{createMut.error.message}</p>
          )}
          <div className="flex gap-1.5">
            <Input
              className="h-8 bg-background text-xs"
              placeholder="Enter brand name..."
              maxLength={128}
              value={name}
              onChange={(e) => setName(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  e.stopPropagation();
                  handleSave();
                }
              }}
            />
            <Button
              type="button"
              size="sm"
              className="h-8 px-2.5 text-xs"
              disabled={!name.trim() || createMut.isPending}
              onClick={handleSave}
            >
              {createMut.isPending ? "Adding..." : "Add"}
            </Button>
          </div>
        </>
      }
    >
      <option value="">No brand</option>
      {brands.map((b) => (
        <option key={b.id} value={b.id}>
          {b.name}
          {b.is_active ? "" : " (inactive)"}
        </option>
      ))}
    </InlineAddSelectShell>
  );
}

export function UnitSelectField({
  id,
  value,
  onChange,
  units,
  disabled,
}: {
  id?: string;
  value: string;
  onChange: (unit: string) => void;
  units: string[];
  disabled?: boolean;
}) {
  const { hasPermission } = useAuth();
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [newUnit, setNewUnit] = useState("");
  const canAdd = hasPermission("items:write");

  const addUnitMut = useMutation<SystemSetting, ApiError>({
    mutationFn: () =>
      apiRequest<SystemSetting>("/settings/units", {
        method: "POST",
        body: JSON.stringify({ unit: newUnit.trim() }),
      }),
    onSuccess: (updated) => {
      queryClient.invalidateQueries({ queryKey: ["settings"] });
      const clean = newUnit.trim().toLowerCase();
      const matched = updated.allowed_units.find((u) => u.toLowerCase() === clean) ?? clean;
      onChange(matched);
      setNewUnit("");
      setOpen(false);
    },
  });

  const handleSave = () => {
    if (!newUnit.trim() || addUnitMut.isPending) return;
    addUnitMut.mutate();
  };

  return (
    <InlineAddSelectShell
      id={id}
      value={value}
      onValueChange={onChange}
      disabled={disabled}
      canAdd={canAdd}
      addLabel="+ Add new unit..."
      showInline={open}
      onToggleInline={(next) => {
        setOpen(next);
        if (!next) addUnitMut.reset();
      }}
      inlinePanel={
        <>
          <div className="text-xs font-medium text-muted-foreground">New Unit of Measure</div>
          {addUnitMut.isError && (
            <p className="text-xs text-destructive">{addUnitMut.error.message}</p>
          )}
          <div className="flex gap-1.5">
            <Input
              className="h-8 bg-background text-xs"
              placeholder="e.g. box, pack, pair, domain"
              value={newUnit}
              onChange={(e) => setNewUnit(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  e.stopPropagation();
                  handleSave();
                }
              }}
            />
            <Button
              type="button"
              size="sm"
              className="h-8 px-2.5 text-xs"
              disabled={!newUnit.trim() || addUnitMut.isPending}
              onClick={handleSave}
            >
              {addUnitMut.isPending ? "Adding..." : "Add"}
            </Button>
          </div>
        </>
      }
    >
      {units.map((u) => (
        <option key={u} value={u}>
          {u}
        </option>
      ))}
    </InlineAddSelectShell>
  );
}

export function LocationSelectField({
  id,
  value,
  onChange,
  locations,
  emptyLabel,
  disabled,
}: {
  id?: string;
  value: string;
  onChange: (locationId: string) => void;
  locations: Location[];
  emptyLabel?: string;
  disabled?: boolean;
}) {
  const { hasPermission } = useAuth();
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [code, setCode] = useState("");
  const [name, setName] = useState("");
  const [locType, setLocType] = useState<LocationType>("rack");
  const canAdd = hasPermission("locations:write");

  const createMut = useMutation<Location, ApiError>({
    mutationFn: () =>
      apiRequest<Location>("/locations", {
        method: "POST",
        body: JSON.stringify({
          code: code.trim(),
          name: name.trim(),
          location_type: locType,
        }),
      }),
    onSuccess: (created) => {
      void refreshEntityLists(queryClient, "location");
      onChange(created.id);
      setCode("");
      setName("");
      setOpen(false);
    },
  });

  const handleSave = () => {
    if (!code.trim() || !name.trim() || createMut.isPending) return;
    createMut.mutate();
  };

  return (
    <InlineAddSelectShell
      id={id}
      value={value}
      onValueChange={onChange}
      disabled={disabled}
      canAdd={canAdd}
      addLabel="+ Add new location..."
      showInline={open}
      onToggleInline={(next) => {
        setOpen(next);
        if (!next) createMut.reset();
      }}
      inlinePanel={
        <>
          <div className="text-xs font-medium text-muted-foreground">New Storage Location</div>
          {createMut.isError && (
            <p className="text-xs text-destructive">{createMut.error.message}</p>
          )}
          <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-3">
            <Input
              className="h-8 bg-background font-mono text-xs"
              placeholder="Code (e.g. RACK-B1)"
              value={code}
              onChange={(e) => setCode(e.target.value)}
            />
            <Input
              className="h-8 bg-background text-xs"
              placeholder="Location Name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  e.stopPropagation();
                  handleSave();
                }
              }}
            />
            <div className="flex gap-1.5">
              <Select
                className="h-8 bg-background text-xs"
                value={locType}
                onChange={(e) => setLocType(e.target.value as LocationType)}
              >
                <option value="warehouse">Warehouse</option>
                <option value="rack">Rack</option>
                <option value="shelf">Shelf</option>
                <option value="box">Box</option>
              </Select>
              <Button
                type="button"
                size="sm"
                className="h-8 px-2.5 text-xs"
                disabled={!code.trim() || !name.trim() || createMut.isPending}
                onClick={handleSave}
              >
                {createMut.isPending ? "..." : "Add"}
              </Button>
            </div>
          </div>
        </>
      }
    >
      {emptyLabel !== undefined && <option value="">{emptyLabel}</option>}
      {locations.map((loc) => (
        <option key={loc.id} value={loc.id}>
          {loc.code} — {loc.name}
        </option>
      ))}
    </InlineAddSelectShell>
  );
}

export function RecipientSelectField({
  id,
  value,
  onChange,
  recipients,
  defaultType = "customer",
  emptyLabel = "Select recipient...",
  addLabel = "+ Add new contact...",
  allowTypeSelection = false,
  withAddressOption = false,
  onCreated,
  disabled,
}: {
  id?: string;
  value: string;
  onChange: (recipientId: string) => void;
  recipients: Recipient[];
  defaultType?: RecipientType;
  emptyLabel?: string;
  addLabel?: string;
  allowTypeSelection?: boolean;
  withAddressOption?: boolean;
  onCreated?: (created: Recipient) => void;
  disabled?: boolean;
}) {
  const { hasPermission } = useAuth();
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [recType, setRecType] = useState<RecipientType>(defaultType);
  const [name, setName] = useState("");
  const [companyName, setCompanyName] = useState("");
  const [addressLine, setAddressLine] = useState("");
  const [city, setCity] = useState("");
  const [country, setCountry] = useState("");
  // Same permission as POST /recipients.
  const canAdd = hasPermission("shipments:prepare");

  const createMut = useMutation<Recipient, ApiError>({
    mutationFn: () => {
      const hasAddress = addressLine.trim().length >= 3 && city.trim() && country.trim();
      return apiRequest<Recipient>("/recipients", {
        method: "POST",
        body: JSON.stringify({
          recipient_type: recType,
          name: name.trim(),
          company_name: companyName.trim() || null,
          initial_address: hasAddress
            ? {
                label: "Primary",
                address_line: addressLine.trim(),
                city: city.trim(),
                country: country.trim(),
                is_default: true,
              }
            : null,
        }),
      });
    },
    onSuccess: (created) => {
      void refreshEntityLists(queryClient, "recipient");
      onChange(created.id);
      onCreated?.(created);
      setName("");
      setCompanyName("");
      setAddressLine("");
      setCity("");
      setCountry("");
      setOpen(false);
    },
  });

  const handleSave = () => {
    if (!name.trim() || createMut.isPending) return;
    createMut.mutate();
  };

  return (
    <InlineAddSelectShell
      id={id}
      value={value}
      onValueChange={onChange}
      disabled={disabled}
      canAdd={canAdd}
      addLabel={addLabel}
      showInline={open}
      onToggleInline={(next) => {
        setOpen(next);
        if (!next) createMut.reset();
      }}
      inlinePanel={
        <>
          <div className="text-xs font-medium text-muted-foreground">
            New {recType === "vendor" ? "Vendor / Supplier" : "Recipient / Client"}
          </div>
          {createMut.isError && (
            <p className="text-xs text-destructive">{createMut.error.message}</p>
          )}
          <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-2">
            {allowTypeSelection && (
              <Select
                className="h-8 bg-background text-xs"
                value={recType}
                onChange={(e) => setRecType(e.target.value as RecipientType)}
              >
                <option value="customer">Customer</option>
                <option value="vendor">Vendor</option>
                <option value="partner">Partner</option>
              </Select>
            )}
            <Input
              className="h-8 bg-background text-xs"
              placeholder="Contact / Display Name *"
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
            <Input
              className="h-8 bg-background text-xs"
              placeholder="Company Name (optional)"
              value={companyName}
              onChange={(e) => setCompanyName(e.target.value)}
            />
          </div>
          {withAddressOption && (
            <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-3">
              <Input
                className="h-8 bg-background text-xs sm:col-span-3"
                placeholder="Primary Address Line (optional)"
                value={addressLine}
                onChange={(e) => setAddressLine(e.target.value)}
              />
              <Input
                className="h-8 bg-background text-xs"
                placeholder="City"
                value={city}
                onChange={(e) => setCity(e.target.value)}
              />
              <Input
                className="h-8 bg-background text-xs sm:col-span-2"
                placeholder="Country"
                value={country}
                onChange={(e) => setCountry(e.target.value)}
              />
            </div>
          )}
          <div className="flex justify-end">
            <Button
              type="button"
              size="sm"
              className="h-8 px-3 text-xs"
              disabled={!name.trim() || createMut.isPending}
              onClick={handleSave}
            >
              {createMut.isPending ? "Adding..." : "Save & Select"}
            </Button>
          </div>
        </>
      }
    >
      <option value="">{emptyLabel}</option>
      {recipients.map((r) => (
        <option key={r.id} value={r.id}>
          [{r.recipient_type}] {r.company_name ? `${r.company_name} — ${r.name}` : r.name}
        </option>
      ))}
    </InlineAddSelectShell>
  );
}

export function AddressSelectField({
  id,
  recipientId,
  value,
  onChange,
  addresses,
  disabled,
}: {
  id?: string;
  recipientId: string;
  value: string;
  onChange: (addressId: string) => void;
  addresses: RecipientAddress[];
  disabled?: boolean;
}) {
  const { hasPermission } = useAuth();
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [label, setLabel] = useState("Office");
  const [addressLine, setAddressLine] = useState("");
  const [city, setCity] = useState("");
  const [country, setCountry] = useState("");
  const canAdd = Boolean(recipientId) && hasPermission("shipments:prepare");

  const createMut = useMutation<RecipientAddress, ApiError>({
    mutationFn: () =>
      apiRequest<RecipientAddress>(`/recipients/${recipientId}/addresses`, {
        method: "POST",
        body: JSON.stringify({
          label: label.trim() || "Office",
          address_line: addressLine.trim(),
          city: city.trim(),
          country: country.trim(),
        }),
      }),
    onSuccess: (created) => {
      void refreshEntityLists(queryClient, "recipient");
      onChange(created.id);
      setAddressLine("");
      setCity("");
      setCountry("");
      setOpen(false);
    },
  });

  const handleSave = () => {
    if (
      !recipientId ||
      addressLine.trim().length < 3 ||
      !city.trim() ||
      !country.trim() ||
      createMut.isPending
    ) {
      return;
    }
    createMut.mutate();
  };

  return (
    <InlineAddSelectShell
      id={id}
      value={value}
      onValueChange={onChange}
      disabled={disabled}
      canAdd={canAdd}
      addLabel="+ Add new delivery address..."
      showInline={open}
      onToggleInline={(next) => {
        setOpen(next);
        if (!next) createMut.reset();
      }}
      inlinePanel={
        <>
          <div className="text-xs font-medium text-muted-foreground">New Delivery Address</div>
          {createMut.isError && (
            <p className="text-xs text-destructive">{createMut.error.message}</p>
          )}
          <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-2">
            <Input
              className="h-8 bg-background text-xs"
              placeholder="Label (e.g. Office, Warehouse)"
              value={label}
              onChange={(e) => setLabel(e.target.value)}
            />
            <Input
              className="h-8 bg-background text-xs"
              placeholder="Address Line *"
              value={addressLine}
              onChange={(e) => setAddressLine(e.target.value)}
            />
            <Input
              className="h-8 bg-background text-xs"
              placeholder="City *"
              value={city}
              onChange={(e) => setCity(e.target.value)}
            />
            <Input
              className="h-8 bg-background text-xs"
              placeholder="Country *"
              value={country}
              onChange={(e) => setCountry(e.target.value)}
            />
          </div>
          <div className="flex justify-end">
            <Button
              type="button"
              size="sm"
              className="h-8 px-3 text-xs"
              disabled={
                addressLine.trim().length < 3 ||
                !city.trim() ||
                !country.trim() ||
                createMut.isPending
              }
              onClick={handleSave}
            >
              {createMut.isPending ? "Saving..." : "Save Address"}
            </Button>
          </div>
        </>
      }
    >
      {addresses.length === 0 && <option value="">No saved address yet</option>}
      {addresses.map((a) => (
        <option key={a.id} value={a.id}>
          [{a.label}] {a.address_line}, {a.city}, {a.country}
        </option>
      ))}
    </InlineAddSelectShell>
  );
}
