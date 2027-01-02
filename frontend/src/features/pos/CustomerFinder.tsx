import { useMutation, useQuery } from "@tanstack/react-query";
import { UserPlus, X } from "lucide-react";
import { type FormEvent, type Ref, useEffect, useState } from "react";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { errorText } from "@/features/pos/cashApi";
import { connected } from "@/features/stock-counts/countApi";
import { apiRequest } from "@/lib/api";
import type { CounterCustomer } from "@/types/api";

interface CustomerFinderProps {
  value: CounterCustomer | null;
  onChange: (customer: CounterCustomer | null) => void;
  inputRef?: Ref<HTMLInputElement>;
}

/** Nobody chosen means a walk-in customer. Finds by phone or name, and adds a new customer. */
export function CustomerFinder({ value, onChange, inputRef }: CustomerFinderProps) {
  const [typed, setTyped] = useState("");
  const [search, setSearch] = useState("");
  const [adding, setAdding] = useState(false);
  const term = typed.trim();
  useEffect(() => {
    const timer = setTimeout(() => setSearch(term), 200);
    return () => clearTimeout(timer);
  }, [term]);
  const query = useQuery({
    queryKey: ["pos", "customers", search],
    queryFn: () =>
      connected(
        apiRequest<CounterCustomer[]>(`/pos/customers?search=${encodeURIComponent(search)}`)
      ),
    enabled: search.length >= 2,
  });
  const found = term.length >= 2 && search === term ? query.data : undefined;
  const choose = (customer: CounterCustomer) => {
    onChange(customer);
    setTyped("");
    setAdding(false);
  };

  if (value) {
    return (
      <div className="flex items-center justify-between gap-2 rounded-md border bg-accent/40 px-3 py-2">
        <div className="min-w-0">
          <div className="truncate font-medium">{value.name}</div>
          {value.phone && <div className="text-xs text-muted-foreground">{value.phone}</div>}
        </div>
        <Button
          type="button"
          size="icon"
          variant="ghost"
          aria-label="Remove the customer"
          onClick={() => onChange(null)}
        >
          <X className="h-4 w-4" />
        </Button>
      </div>
    );
  }
  if (adding) {
    return (
      <NewCustomer
        typed={term}
        onAdded={choose}
        onCancel={() => setAdding(false)}
      />
    );
  }
  return (
    <div className="space-y-1">
      <div className="flex gap-2">
        <Input
          ref={inputRef}
          aria-label="Find a customer by phone or name"
          autoComplete="off"
          maxLength={160}
          placeholder="Walk-in. Phone or name to find"
          value={typed}
          onChange={(e) => setTyped(e.target.value)}
          onKeyDown={(e) => {
            if (e.key !== "Enter") return;
            e.preventDefault();
            if (found?.length === 1) choose(found[0]);
          }}
        />
        <Button
          type="button"
          size="icon"
          variant="outline"
          className="shrink-0"
          aria-label="New customer"
          title="New customer"
          onClick={() => setAdding(true)}
        >
          <UserPlus className="h-4 w-4" />
        </Button>
      </div>
      {query.isError && search === term && (
        <p className="text-sm text-destructive">{errorText(query.error)}</p>
      )}
      {found && (
        <div className="overflow-hidden rounded-md border">
          {found.map((c) => (
            <button
              key={c.id}
              type="button"
              className="flex w-full items-baseline justify-between gap-2 border-b px-3 py-2 text-left text-sm last:border-0 hover:bg-accent focus-visible:bg-accent focus-visible:outline-none"
              onClick={() => choose(c)}
            >
              <span className="truncate">{c.name}</span>
              <span className="shrink-0 text-xs text-muted-foreground">{c.phone}</span>
            </button>
          ))}
          {found.length === 0 && (
            <button
              type="button"
              className="w-full px-3 py-2 text-left text-sm hover:bg-accent focus-visible:bg-accent focus-visible:outline-none"
              onClick={() => setAdding(true)}
            >
              Nobody found. Add a new customer
            </button>
          )}
        </div>
      )}
    </div>
  );
}

function NewCustomer({
  typed,
  onAdded,
  onCancel,
}: {
  typed: string;
  onAdded: (customer: CounterCustomer) => void;
  onCancel: () => void;
}) {
  const isPhone = /^[\d০-৯+()\-. ]+$/.test(typed);
  const [name, setName] = useState(isPhone ? "" : typed);
  const [phone, setPhone] = useState(isPhone ? typed : "");
  const addMut = useMutation<CounterCustomer, Error>({
    mutationFn: () =>
      connected(
        apiRequest<CounterCustomer>("/pos/customers", {
          method: "POST",
          body: JSON.stringify({ name: name.trim(), phone: phone.trim() }),
        })
      ),
    onSuccess: onAdded,
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    addMut.mutate();
  };
  return (
    <form className="space-y-2 rounded-md border p-3" onSubmit={submit}>
      <div className="space-y-1">
        <Label htmlFor="new-customer-phone">Phone</Label>
        <Input
          id="new-customer-phone"
          autoFocus={!phone}
          inputMode="tel"
          autoComplete="off"
          maxLength={48}
          value={phone}
          onChange={(e) => setPhone(e.target.value)}
        />
      </div>
      <div className="space-y-1">
        <Label htmlFor="new-customer-name">Name</Label>
        <Input
          id="new-customer-name"
          autoFocus={!!phone}
          autoComplete="off"
          maxLength={160}
          value={name}
          onChange={(e) => setName(e.target.value)}
        />
      </div>
      {addMut.isError && <Alert variant="destructive">{addMut.error.message}</Alert>}
      <div className="flex gap-2">
        <Button type="submit" disabled={!name.trim() || !phone.trim() || addMut.isPending}>
          {addMut.isPending ? "Saving…" : "Save customer"}
        </Button>
        <Button type="button" variant="outline" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  );
}
