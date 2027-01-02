import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Trash2, X } from "lucide-react";
import { type FormEvent, type ReactNode, useEffect, useState } from "react";

import { Alert } from "@/components/ui/alert";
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
import { useSettled } from "@/features/pos/payments";
import { BelowMinimum } from "@/features/promotions/BelowMinimum";
import { KINDS, readRule, ruleDraft, type RuleDraft } from "@/features/promotions/offers";
import { connected } from "@/features/stock-counts/countApi";
import { apiRequest } from "@/lib/api";
import { useCurrency } from "@/lib/currency";
import { businessToday } from "@/lib/prices";
import type {
  Category,
  ItemWithStock,
  Named,
  Offer,
  OfferCheck,
  OfferRule,
  PaginatedResponse,
} from "@/types/api";

/** A new offer, or a change of one. Bills that used it stay as they are. */
export function OfferDialog({ offer, onClose }: { offer: Offer | null; onClose: () => void }) {
  const queryClient = useQueryClient();
  const { branches, canViewAllBranches } = useAuth();
  const [name, setName] = useState(offer?.name ?? "");
  const [nameBn, setNameBn] = useState(offer?.name_bn ?? "");
  const [draft, setDraft] = useState<RuleDraft>(() => ruleDraft(offer?.rule));
  const [target, setTarget] = useState<Offer["applies_to"]>(offer?.applies_to ?? "products");
  const [items, setItems] = useState<Named[]>(offer?.items ?? []);
  const [categories, setCategories] = useState<string[]>(offer?.categories.map((c) => c.id) ?? []);
  const [everywhere, setEverywhere] = useState(offer ? offer.branches === null : canViewAllBranches);
  const [chosenBranches, setChosenBranches] = useState<string[]>(
    offer?.branches?.map((b) => b.id) ?? (branches.length === 1 ? [branches[0].id] : [])
  );
  const [from, setFrom] = useState(offer?.starts_on ?? businessToday());
  const [until, setUntil] = useState(offer?.ends_on ?? "");
  const [extra, setExtra] = useState(offer?.allow_extra_discount ?? false);
  const [groups, setGroups] = useState(offer?.for_price_groups ?? false);
  /** The goods and prices that were confirmed; a change asks again. */
  const [confirmedFor, setConfirmedFor] = useState("");

  const rule = readRule(draft);
  const problem =
    typeof rule === "string"
      ? rule
      : target === "all" && rule.kind === "fixed_price"
        ? "A special price is not possible for every product of the shop. Choose products or categories."
        : target === "products" && items.length === 0
          ? "Choose at least one product."
          : target === "categories" && categories.length === 0
            ? "Choose at least one category."
            : !everywhere && chosenBranches.length === 0
              ? "Choose at least one branch."
              : null;
  const goods = JSON.stringify({
    rule,
    applies_to: target,
    item_ids: target === "products" ? items.map((i) => i.id) : [],
    category_ids: target === "categories" ? categories : [],
    branch_ids: everywhere ? null : chosenBranches,
    for_price_groups: groups,
  });
  const settled = useSettled(goods, 400);
  const canCheck = problem === null && settled === goods;
  const checkQuery = useQuery({
    queryKey: ["promotions", "check", settled],
    queryFn: () =>
      connected(apiRequest<OfferCheck>("/promotions/check", { method: "POST", body: settled })),
    enabled: canCheck,
    retry: false,
    gcTime: 0,
  });
  const check = canCheck && !checkQuery.isFetching ? checkQuery.data : undefined;
  const confirmed = confirmedFor === goods;
  const datesOk = from !== "" && (until === "" || until >= from);

  const saveMut = useMutation<Offer, Error>({
    mutationFn: () =>
      connected(
        apiRequest<Offer>(offer ? `/promotions/${offer.id}` : "/promotions", {
          method: offer ? "PUT" : "POST",
          body: JSON.stringify({
            ...JSON.parse(goods),
            name: name.trim(),
            name_bn: nameBn.trim() || null,
            starts_on: from,
            ends_on: until || null,
            allow_extra_discount: extra,
            confirm_below_minimum: confirmed,
          }),
        })
      ),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["promotions"] });
      onClose();
    },
    // The prices can have changed since the check.
    onError: () => queryClient.invalidateQueries({ queryKey: ["promotions", "check"] }),
  });
  const ready =
    check !== undefined &&
    name.trim().length >= 2 &&
    datesOk &&
    (check.below_minimum_count === 0 || confirmed) &&
    !saveMut.isPending;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (ready) saveMut.mutate();
  };

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[92vh] max-w-2xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{offer ? "Change offer" : "New offer"}</DialogTitle>
          <DialogDescription>
            The counter gives it by itself. Of several offers for one product, the one that saves
            the customer the most counts.
          </DialogDescription>
        </DialogHeader>
        <form className="space-y-5" onSubmit={submit}>
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="space-y-1.5">
              <Label htmlFor="offer-name">Name on the receipt</Label>
              <Input
                id="offer-name"
                autoFocus
                maxLength={120}
                placeholder="Eid offer"
                value={name}
                onChange={(e) => setName(e.target.value)}
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="offer-name-bn">Name in Bangla (optional)</Label>
              <Input
                id="offer-name-bn"
                maxLength={120}
                value={nameBn}
                onChange={(e) => setNameBn(e.target.value)}
              />
            </div>
          </div>

          <RuleFields draft={draft} onChange={setDraft} />

          <fieldset className="space-y-2">
            <legend className="text-sm font-medium">For which products?</legend>
            <div className="flex flex-wrap gap-4 text-sm">
              {(
                [
                  ["products", "Chosen products"],
                  ["categories", "Categories"],
                  ["all", "Every product"],
                ] as const
              ).map(([value, label]) => (
                <label key={value} className="flex cursor-pointer items-center gap-2">
                  <input
                    type="radio"
                    name="offer-target"
                    checked={target === value}
                    onChange={() => setTarget(value)}
                  />
                  {label}
                </label>
              ))}
            </div>
            {target === "products" && <ProductChooser items={items} onChange={setItems} />}
            {target === "categories" && (
              <CategoryChooser chosen={categories} onChange={setCategories} />
            )}
          </fieldset>

          <div className="grid gap-3 sm:grid-cols-2">
            <div className="space-y-1.5">
              <Label htmlFor="offer-from">First day</Label>
              <Input
                id="offer-from"
                type="date"
                value={from}
                onChange={(e) => setFrom(e.target.value)}
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="offer-until">Last day (empty = until you stop it)</Label>
              <Input
                id="offer-until"
                type="date"
                min={from}
                value={until}
                onChange={(e) => setUntil(e.target.value)}
              />
            </div>
          </div>

          {(branches.length > 1 || !everywhere) && (
            <fieldset className="space-y-2">
              <legend className="text-sm font-medium">In which branches?</legend>
              <div className="flex flex-wrap gap-4 text-sm">
                {canViewAllBranches && (
                  <Tick checked={everywhere} onChange={setEverywhere}>
                    Every branch
                  </Tick>
                )}
                {!everywhere &&
                  branches.map((b) => (
                    <Tick
                      key={b.id}
                      checked={chosenBranches.includes(b.id)}
                      onChange={(on) =>
                        setChosenBranches((ids) =>
                          on ? [...ids, b.id] : ids.filter((id) => id !== b.id)
                        )
                      }
                    >
                      {b.name}
                    </Tick>
                  ))}
              </div>
            </fieldset>
          )}

          <div className="space-y-2 text-sm">
            <Tick checked={extra} onChange={setExtra}>
              The cashier may give another discount on top, within the usual limits
            </Tick>
            <Tick checked={groups} onChange={setGroups}>
              Also for customers with their own price group, such as wholesale
            </Tick>
          </div>

          {problem ? (
            <p className="text-sm text-muted-foreground">{problem}</p>
          ) : checkQuery.isError && canCheck ? (
            <Alert variant="destructive">{checkQuery.error.message}</Alert>
          ) : !check ? (
            <p className="text-sm text-muted-foreground">Checking the prices…</p>
          ) : (
            <>
              <p className="text-sm text-muted-foreground">
                {check.product_count === 1
                  ? "1 product gets this offer."
                  : `${check.product_count} products get this offer.`}
              </p>
              <BelowMinimum
                check={check}
                confirmed={confirmed}
                onConfirm={(on) => setConfirmedFor(on ? goods : "")}
              />
            </>
          )}
          {!datesOk && (
            <p className="text-sm text-destructive">The last day is before the first day.</p>
          )}
          {saveMut.isError && <Alert variant="destructive">{saveMut.error.message}</Alert>}
          <DialogFooter>
            <Button type="button" variant="outline" disabled={saveMut.isPending} onClick={onClose}>
              Cancel
            </Button>
            <Button type="submit" disabled={!ready}>
              {saveMut.isPending ? "Saving…" : "Save offer"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function Tick({
  checked,
  onChange,
  children,
}: {
  checked: boolean;
  onChange: (checked: boolean) => void;
  children: ReactNode;
}) {
  return (
    <label className="flex cursor-pointer items-center gap-2">
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} />
      {children}
    </label>
  );
}

function RuleFields({
  draft,
  onChange,
}: {
  draft: RuleDraft;
  onChange: (draft: RuleDraft) => void;
}) {
  const { symbol } = useCurrency();
  const set = (patch: Partial<RuleDraft>) => onChange({ ...draft, ...patch });
  const setStep = (index: number, patch: Partial<RuleDraft["steps"][number]>) =>
    set({ steps: draft.steps.map((s, i) => (i === index ? { ...s, ...patch } : s)) });
  return (
    <div className="space-y-3">
      <div className="space-y-1.5">
        <Label htmlFor="offer-kind">Kind of offer</Label>
        <Select
          id="offer-kind"
          value={draft.kind}
          onChange={(e) => set({ kind: e.target.value as OfferRule["kind"] })}
        >
          {KINDS.map((k) => (
            <option key={k.kind} value={k.kind}>
              {k.label}
            </option>
          ))}
        </Select>
        <p className="text-sm text-muted-foreground">
          {KINDS.find((k) => k.kind === draft.kind)?.help}
        </p>
      </div>
      {draft.kind === "percent" && (
        <NumberField label="Percentage off" value={draft.percent} suffix="%"
          onChange={(percent) => set({ percent })} />
      )}
      {draft.kind === "fixed_price" && (
        <NumberField label="Price of one piece" value={draft.price} suffix={symbol}
          onChange={(price) => set({ price })} />
      )}
      {draft.kind === "buy_get" && (
        <div className="flex flex-wrap gap-4">
          <NumberField label="Buy" value={draft.buy} suffix="pieces"
            onChange={(buy) => set({ buy })} />
          <NumberField label="Get free" value={draft.free} suffix="pieces"
            onChange={(free) => set({ free })} />
        </div>
      )}
      {draft.kind === "slab" && (
        <div className="space-y-2">
          {draft.steps.map((step, i) => (
            <div key={i} className="flex flex-wrap items-end gap-4">
              <NumberField label={`Step ${i + 1}: from`} value={step.from_quantity}
                suffix="pieces" onChange={(from_quantity) => setStep(i, { from_quantity })} />
              <NumberField label={`Step ${i + 1}: discount`} value={step.percent} suffix="%"
                onChange={(percent) => setStep(i, { percent })} />
              {draft.steps.length > 1 && (
                <Button
                  type="button"
                  size="icon"
                  variant="ghost"
                  aria-label={`Remove step ${i + 1}`}
                  onClick={() => set({ steps: draft.steps.filter((_, n) => n !== i) })}
                >
                  <Trash2 className="h-4 w-4" />
                </Button>
              )}
            </div>
          ))}
          {draft.steps.length < 10 && (
            <Button
              type="button"
              size="sm"
              variant="outline"
              onClick={() => set({ steps: [...draft.steps, { from_quantity: "", percent: "" }] })}
            >
              <Plus className="mr-1 h-4 w-4" /> Add a step
            </Button>
          )}
        </div>
      )}
    </div>
  );
}

function NumberField({
  label,
  value,
  suffix,
  onChange,
}: {
  label: string;
  value: string;
  suffix: string;
  onChange: (value: string) => void;
}) {
  return (
    <label className="space-y-1.5 text-sm font-medium">
      {label}
      <span className="flex items-center gap-2 font-normal">
        <Input
          className="w-28"
          inputMode="decimal"
          value={value}
          onChange={(e) => onChange(e.target.value)}
        />
        {suffix}
      </span>
    </label>
  );
}

function ProductChooser({
  items,
  onChange,
}: {
  items: Named[];
  onChange: (items: Named[]) => void;
}) {
  const [typed, setTyped] = useState("");
  const [search, setSearch] = useState("");
  const term = typed.trim();
  useEffect(() => {
    const timer = setTimeout(() => setSearch(term), 250);
    return () => clearTimeout(timer);
  }, [term]);
  const query = useQuery({
    queryKey: ["items", "offer", search],
    queryFn: () =>
      connected(
        apiRequest<PaginatedResponse<ItemWithStock>>(
          `/items?page=1&page_size=20&search=${encodeURIComponent(search)}`
        )
      ),
    enabled: search.length >= 2,
  });
  const found =
    term.length >= 2 && search === term
      ? query.data?.items.filter((i) => !i.is_archived && !items.some((x) => x.id === i.id))
      : undefined;
  return (
    <div className="space-y-2">
      {items.length > 0 && (
        <ul className="flex max-h-40 flex-wrap gap-2 overflow-y-auto">
          {items.map((i) => (
            <li
              key={i.id}
              className="flex items-center gap-1 rounded-md border bg-accent/40 py-0.5 pl-2 text-sm"
            >
              {i.name}
              <Button
                type="button"
                size="icon"
                variant="ghost"
                className="h-6 w-6"
                aria-label={`Remove ${i.name}`}
                onClick={() => onChange(items.filter((x) => x.id !== i.id))}
              >
                <X className="h-3 w-3" />
              </Button>
            </li>
          ))}
        </ul>
      )}
      <Input
        aria-label="Find a product to add"
        autoComplete="off"
        placeholder="SKU or name of a product to add"
        value={typed}
        onChange={(e) => setTyped(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter") e.preventDefault();
        }}
      />
      {query.isError && <p className="text-sm text-destructive">{query.error.message}</p>}
      {found && (
        <div className="max-h-48 overflow-y-auto rounded-md border">
          {found.map((i) => (
            <button
              key={i.id}
              type="button"
              className="flex w-full items-baseline justify-between gap-2 border-b px-3 py-2 text-left text-sm last:border-0 hover:bg-accent focus-visible:bg-accent focus-visible:outline-none"
              onClick={() => {
                onChange([...items, { id: i.id, name: i.name }]);
                // More matches: keep the list open to add them too.
                if (found.length === 1) setTyped("");
              }}
            >
              <span className="truncate">{i.name}</span>
              <span className="shrink-0 font-mono text-xs text-muted-foreground">{i.sku}</span>
            </button>
          ))}
          {found.length === 0 && (
            <p className="px-3 py-2 text-sm text-muted-foreground">No other product found.</p>
          )}
        </div>
      )}
    </div>
  );
}

function CategoryChooser({
  chosen,
  onChange,
}: {
  chosen: string[];
  onChange: (ids: string[]) => void;
}) {
  const query = useQuery({
    queryKey: ["categories"],
    queryFn: () => apiRequest<Category[]>("/categories"),
  });
  const all = query.data ?? [];
  const usable = all.filter((c) => c.is_active || chosen.includes(c.id));
  const tops = usable.filter((c) => !c.parent_id || !usable.some((p) => p.id === c.parent_id));
  const box = (c: Category, covered: boolean) => (
    <Tick
      key={c.id}
      checked={covered || chosen.includes(c.id)}
      onChange={(on) => onChange(on ? [...chosen, c.id] : chosen.filter((id) => id !== c.id))}
    >
      {c.name}
    </Tick>
  );
  if (query.isError) return <p className="text-sm text-destructive">{query.error.message}</p>;
  return (
    <div className="max-h-56 space-y-2 overflow-y-auto rounded-md border p-3 text-sm">
      {tops.map((top) => (
        <div key={top.id} className="space-y-1">
          {box(top, false)}
          <div className="ml-6 flex flex-wrap gap-x-4 gap-y-1">
            {usable
              .filter((c) => c.parent_id === top.id)
              .map((c) =>
                chosen.includes(top.id) ? (
                  <span key={c.id} className="text-muted-foreground">
                    {c.name} (included)
                  </span>
                ) : (
                  box(c, false)
                )
              )}
          </div>
        </div>
      ))}
      {query.data && usable.length === 0 && (
        <p className="text-muted-foreground">There are no categories yet.</p>
      )}
    </div>
  );
}
