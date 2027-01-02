import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { GitBranch, Plus, Trash2 } from "lucide-react";
import { useState } from "react";

import { BomTreeBranch } from "@/components/common/BomTreeBranch";
import { ConfirmDeleteDialog } from "@/components/common/ConfirmDeleteDialog";
import { formatCurrency, formatItemType, formatNumber } from "@/components/common/StockStatusBadge";
import { bomChildTypes, ItemQuickAddSelect } from "@/components/common/QuickAddEntity";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useAuth } from "@/features/auth/useAuth";
import { ApiError, apiRequest } from "@/lib/api";
import { useCurrency } from "@/lib/currency";
import type {
  BomHeader,
  BomTreeNode,
  ComponentAccounting,
  FactoryCompositionLine,
  ItemWithStock,
  PaginatedResponse,
} from "@/types/api";

export function BomsPage() {
  const { hasPermission } = useAuth();
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();
  const canWrite = hasPermission("boms:write");

  const [selectedBomId, setSelectedBomId] = useState<string | null>(null);
  const [deleteBomTarget, setDeleteBomTarget] = useState<BomHeader | null>(null);
  const [deleteBomError, setDeleteBomError] = useState<string | null>(null);
  const [outputItemId, setOutputItemId] = useState("");
  const [bomNotes, setBomNotes] = useState("");
  const [bomInStockOnly, setBomInStockOnly] = useState(false);
  const [lines, setLines] = useState<Array<{ child_item_id: string; quantity_per_unit: string }>>([
    { child_item_id: "", quantity_per_unit: "1" },
  ]);

  const [factoryModId, setFactoryModId] = useState("");
  const [factoryLines, setFactoryLines] = useState<
    Array<{ component_item_id: string; quantity_per_module: string }>
  >([]);

  const itemsQuery = useQuery({
    queryKey: ["items", "all-for-bom"],
    queryFn: () => apiRequest<PaginatedResponse<ItemWithStock>>("/items?page=1&page_size=200"),
  });

  const bomsQuery = useQuery({
    queryKey: ["boms"],
    queryFn: () => apiRequest<BomHeader[]>("/boms"),
  });

  const treeQuery = useQuery({
    queryKey: ["bom-tree", selectedBomId],
    queryFn: () => apiRequest<BomTreeNode>(`/boms/${selectedBomId}/tree`),
    enabled: Boolean(selectedBomId),
  });

  const accountingQuery = useQuery({
    queryKey: ["bom-accounting"],
    queryFn: () => apiRequest<ComponentAccounting[]>("/boms/accounting/components"),
  });

  const allItems = itemsQuery.data?.items ?? [];
  const producibleItems = allItems.filter(
    (i) => i.item_type === "custom_module" || i.item_type === "finished_device"
  );
  const selectedOutputItem = producibleItems.find((i) => i.id === outputItemId);
  const allowedChildItems = allItems.filter(
    (i) =>
      i.id !== outputItemId &&
      i.item_type !== "service" &&
      (!bomInStockOnly || Number(i.total_available) > 0) &&
      (selectedOutputItem?.item_type !== "custom_module" || i.item_type !== "finished_device")
  );
  const factoryModules = allItems.filter((i) => i.item_type === "factory_module");
  const componentItems = allItems.filter((i) => i.item_type === "component");

  const createBomMut = useMutation<BomHeader, ApiError>({
    mutationFn: () =>
      apiRequest<BomHeader>("/boms", {
        method: "POST",
        body: JSON.stringify({
          output_item_id: outputItemId,
          notes: bomNotes.trim() || null,
          activate: true,
          lines: lines.filter((l) => l.child_item_id),
        }),
      }),
    onSuccess: () => {
      setOutputItemId("");
      setBomNotes("");
      setLines([{ child_item_id: "", quantity_per_unit: "1" }]);
      queryClient.invalidateQueries({ queryKey: ["boms"] });
      queryClient.invalidateQueries({ queryKey: ["bom-accounting"] });
    },
  });

  const toggleActiveMut = useMutation<BomHeader, ApiError, { id: string; activate: boolean }>({
    mutationFn: ({ id, activate }) =>
      apiRequest<BomHeader>(`/boms/${id}/${activate ? "activate" : "deactivate"}`, {
        method: "POST",
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["boms"] });
      queryClient.invalidateQueries({ queryKey: ["bom-accounting"] });
    },
  });

  const deleteBomMut = useMutation<void, ApiError, string>({
    mutationFn: (id) =>
      apiRequest(`/boms/${id}`, {
        method: "DELETE",
      }),
    onSuccess: () => {
      setDeleteBomTarget(null);
      setDeleteBomError(null);
      queryClient.invalidateQueries({ queryKey: ["boms"] });
      queryClient.invalidateQueries({ queryKey: ["bom-accounting"] });
    },
    onError: (err) => {
      setDeleteBomError(err.message);
    },
  });

  const loadFactoryComp = async (modId: string) => {
    setFactoryModId(modId);
    if (!modId) {
      setFactoryLines([]);
      return;
    }
    const existing = await apiRequest<FactoryCompositionLine[]>(
      `/boms/factory-composition/${modId}`
    );
    setFactoryLines(
      existing.map((e) => ({
        component_item_id: e.component_item_id,
        quantity_per_module: formatNumber(e.quantity_per_module),
      }))
    );
  };

  const saveFactoryCompMut = useMutation<FactoryCompositionLine[], ApiError>({
    mutationFn: () =>
      apiRequest<FactoryCompositionLine[]>(`/boms/factory-composition/${factoryModId}`, {
        method: "PUT",
        body: JSON.stringify({
          lines: factoryLines.filter((l) => l.component_item_id),
        }),
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["bom-accounting"] });
    },
  });

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">BOM &amp; Composition</h1>
      </div>

      <Tabs defaultValue="recipes">
        <TabsList>
          <TabsTrigger value="recipes">Assembly BOMs</TabsTrigger>
          <TabsTrigger value="factory">Factory Module Composition</TabsTrigger>
          <TabsTrigger value="accounting">Loose vs. Embedded Stock</TabsTrigger>
        </TabsList>

        <TabsContent value="recipes" className="space-y-4">
          {canWrite && (
            <Card>
              <CardHeader>
                <CardTitle>Create / Revise BOM</CardTitle>
              </CardHeader>
              <CardContent className="space-y-4">
                {createBomMut.isError && (
                  <Alert variant="destructive">{createBomMut.error.message}</Alert>
                )}
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <div className="space-y-1.5">
                    <Label>Output Module / Finished Machine</Label>
                    <ItemQuickAddSelect
                      allowedTypes={["finished_device", "custom_module"]}
                      value={outputItemId}
                      onChange={(v) => setOutputItemId(v)}
                    >
                      <option value="">Select output item...</option>
                      {producibleItems.map((i) => (
                        <option key={i.id} value={i.id}>
                          [{formatItemType(i.item_type)}] {i.sku} — {i.name}
                        </option>
                      ))}
                    </ItemQuickAddSelect>
                  </div>
                  <div className="space-y-1.5">
                    <Label>Revision Notes</Label>
                    <Input
                      placeholder="Optional revision notes"
                      value={bomNotes}
                      onChange={(e) => setBomNotes(e.target.value)}
                    />
                  </div>
                </div>

                <div className="space-y-2">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <Label>
                      {selectedOutputItem?.item_type === "finished_device"
                        ? "Required Modules & Components per 1 Finished Machine"
                        : selectedOutputItem?.item_type === "custom_module"
                          ? "Required Components / Sub-Modules per 1 Custom Module"
                          : "Required Components / Modules per 1 Output Unit"}
                    </Label>
                    <label className="flex cursor-pointer items-center gap-1.5 text-xs text-muted-foreground">
                      <input
                        type="checkbox"
                        className="h-3.5 w-3.5 rounded border-input"
                        checked={bomInStockOnly}
                        onChange={(e) => setBomInStockOnly(e.target.checked)}
                      />
                      In-stock only
                    </label>
                  </div>
                  {lines.map((line, idx) => {
                    const selectedElsewhere = new Set(
                      lines
                        .filter((l, i) => i !== idx && Boolean(l.child_item_id))
                        .map((l) => l.child_item_id)
                    );
                    const rowCandidates = allowedChildItems.filter(
                      (i) => i.id === line.child_item_id || !selectedElsewhere.has(i.id)
                    );
                    return (
                    <div key={idx} className="flex flex-wrap items-center gap-2">
                      <ItemQuickAddSelect
                        allowedTypes={bomChildTypes(selectedOutputItem?.item_type)} allowAdd={!bomInStockOnly}
                        className="flex-1"
                        value={line.child_item_id}
                        onChange={(v) =>
                          setLines((prev) =>
                            prev.map((l, i) =>
                              i === idx ? { ...l, child_item_id: v } : l
                            )
                          )
                        }
                      >
                        <option value="">
                          {rowCandidates.length === 0
                            ? "All eligible items already added"
                            : "Select component or module..."}
                        </option>
                        {rowCandidates.map((i) => (
                            <option key={i.id} value={i.id}>
                              [{formatItemType(i.item_type)}] {i.sku} — {i.name} (Avail:{" "}
                              {formatNumber(i.total_available)} {i.unit_of_measure})
                            </option>
                          ))}
                      </ItemQuickAddSelect>
                      <Input
                        type="number"
                        step="any"
                        min="0"
                        className="w-28"
                        value={line.quantity_per_unit}
                        onChange={(e) =>
                          setLines((prev) =>
                            prev.map((l, i) =>
                              i === idx ? { ...l, quantity_per_unit: e.target.value } : l
                            )
                          )
                        }
                      />
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon"
                        disabled={lines.length === 1}
                        onClick={() =>
                          setLines((prev) => prev.filter((_, i) => i !== idx))
                        }
                      >
                        <Trash2 className="h-4 w-4" />
                      </Button>
                    </div>
                    );
                  })}
                  <div className="flex gap-2">
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      disabled={
                        allowedChildItems.length > 0 &&
                        lines.filter((l) => Boolean(l.child_item_id)).length >=
                          allowedChildItems.length
                      }
                      onClick={() =>
                        setLines((prev) => [
                          ...prev,
                          { child_item_id: "", quantity_per_unit: "1" },
                        ])
                      }
                    >
                      <Plus className="h-3.5 w-3.5" />
                      Add Line
                    </Button>
                    <Button
                      type="button"
                      disabled={
                        !outputItemId ||
                        lines.every((l) => !l.child_item_id) ||
                        createBomMut.isPending
                      }
                      onClick={() => createBomMut.mutate()}
                    >
                      {createBomMut.isPending ? "Saving..." : "Save BOM Version"}
                    </Button>
                  </div>
                </div>
              </CardContent>
            </Card>
          )}

          <Card>
            <CardContent className="p-0">
              <Table sortable>
                <TableHeader>
                  <TableRow>
                    <TableHead>Output Item</TableHead>
                    <TableHead>Type</TableHead>
                    <TableHead>Version</TableHead>
                    <TableHead>Components</TableHead>
                    <TableHead className="text-right">Est. Unit Cost</TableHead>
                    <TableHead>Status</TableHead>
                    <TableHead className="text-right">Actions</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {(bomsQuery.data ?? []).length === 0 ? (
                    <TableRow>
                      <TableCell colSpan={7} className="py-8 text-center text-muted-foreground">
                        No BOM definitions created yet.
                      </TableCell>
                    </TableRow>
                  ) : (
                    bomsQuery.data?.map((bom) => (
                      <TableRow key={bom.id}>
                        <TableCell>
                          <div className="font-medium">{bom.output_name}</div>
                          <div className="font-mono text-xs text-muted-foreground">
                            {bom.output_sku}
                          </div>
                        </TableCell>
                        <TableCell>
                          <Badge variant="outline">{formatItemType(bom.output_item_type)}</Badge>
                        </TableCell>
                        <TableCell className="font-mono">v{bom.version}</TableCell>
                        <TableCell className="text-xs text-muted-foreground">
                          {bom.lines
                            .map((l) => `${formatNumber(l.quantity_per_unit)}× ${l.child_sku}`)
                            .join(", ")}
                        </TableCell>
                        <TableCell className="text-right font-mono text-xs font-medium">
                          {formatCurrency(bom.estimated_unit_cost, symbol)}
                        </TableCell>
                        <TableCell>
                          <Badge variant={bom.is_active ? "success" : "secondary"}>
                            {bom.is_active ? "Active" : "Inactive"}
                          </Badge>
                        </TableCell>
                        <TableCell className="text-right">
                          <div className="inline-flex gap-1">
                            <Button
                              variant="outline"
                              size="sm"
                              onClick={() => setSelectedBomId(bom.id)}
                            >
                              <GitBranch className="h-3.5 w-3.5" />
                              Tree
                            </Button>
                            {canWrite && (
                              <>
                                <Button
                                  variant="ghost"
                                  size="sm"
                                  onClick={() =>
                                    toggleActiveMut.mutate({
                                      id: bom.id,
                                      activate: !bom.is_active,
                                    })
                                  }
                                >
                                  {bom.is_active ? "Deactivate" : "Activate"}
                                </Button>
                                <Button
                                  variant="ghost"
                                  size="sm"
                                  className="text-destructive hover:text-destructive"
                                  onClick={() => {
                                    setDeleteBomError(null);
                                    setDeleteBomTarget(bom);
                                  }}
                                  title="Delete unused BOM"
                                >
                                  <Trash2 className="h-3.5 w-3.5" />
                                </Button>
                              </>
                            )}
                          </div>
                        </TableCell>
                      </TableRow>
                    ))
                  )}
                </TableBody>
              </Table>
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="factory" className="space-y-4">
          <Card>
            <CardHeader>
              <CardTitle>Factory-Made Module Informational Composition</CardTitle>
            </CardHeader>
            <CardContent className="space-y-4">
              {saveFactoryCompMut.isError && (
                <Alert variant="destructive">{saveFactoryCompMut.error.message}</Alert>
              )}
              {saveFactoryCompMut.isSuccess && (
                <Alert variant="success">Factory module composition saved.</Alert>
              )}

              <div className="max-w-md space-y-1.5">
                <Label>Factory-Made Module</Label>
                <ItemQuickAddSelect
                  allowedTypes={["factory_module"]}
                  value={factoryModId}
                  onChange={(v) => void loadFactoryComp(v)}
                >
                  <option value="">Select factory module...</option>
                  {factoryModules.map((fm) => (
                    <option key={fm.id} value={fm.id}>
                      {fm.sku} — {fm.name}
                    </option>
                  ))}
                </ItemQuickAddSelect>
              </div>

              {factoryModId && (
                <div className="space-y-2">
                  {factoryLines.map((line, idx) => {
                    const selectedElsewhere = new Set(
                      factoryLines
                        .filter((l, i) => i !== idx && Boolean(l.component_item_id))
                        .map((l) => l.component_item_id)
                    );
                    const rowComponents = componentItems.filter(
                      (c) => c.id === line.component_item_id || !selectedElsewhere.has(c.id)
                    );
                    return (
                    <div key={idx} className="flex items-center gap-2">
                      <ItemQuickAddSelect
                        allowedTypes={["component"]}
                        className="flex-1"
                        disabled={!canWrite}
                        value={line.component_item_id}
                        onChange={(v) =>
                          setFactoryLines((prev) =>
                            prev.map((l, i) =>
                              i === idx ? { ...l, component_item_id: v } : l
                            )
                          )
                        }
                      >
                        <option value="">
                          {rowComponents.length === 0
                            ? "All components already added"
                            : "Select component..."}
                        </option>
                        {rowComponents.map((c) => (
                          <option key={c.id} value={c.id}>
                            {c.sku} — {c.name}
                          </option>
                        ))}
                      </ItemQuickAddSelect>
                      <Input
                        type="number"
                        step="any"
                        min="0"
                        disabled={!canWrite}
                        className="w-28"
                        value={line.quantity_per_module}
                        onChange={(e) =>
                          setFactoryLines((prev) =>
                            prev.map((l, i) =>
                              i === idx ? { ...l, quantity_per_module: e.target.value } : l
                            )
                          )
                        }
                      />
                      {canWrite && (
                        <Button
                          variant="ghost"
                          size="icon"
                          onClick={() =>
                            setFactoryLines((prev) => prev.filter((_, i) => i !== idx))
                          }
                        >
                          <Trash2 className="h-4 w-4" />
                        </Button>
                      )}
                    </div>
                    );
                  })}
                  {canWrite && (
                    <div className="flex gap-2">
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={
                          componentItems.length > 0 &&
                          factoryLines.filter((l) => Boolean(l.component_item_id)).length >=
                            componentItems.length
                        }
                        onClick={() =>
                          setFactoryLines((prev) => [
                            ...prev,
                            { component_item_id: "", quantity_per_module: "1" },
                          ])
                        }
                      >
                        <Plus className="h-3.5 w-3.5" />
                        Add Internal Component
                      </Button>
                      <Button
                        disabled={saveFactoryCompMut.isPending}
                        onClick={() => saveFactoryCompMut.mutate()}
                      >
                        Save Composition
                      </Button>
                    </div>
                  )}
                </div>
              )}
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="accounting">
          <Card>
            <CardHeader>
              <CardTitle>Loose vs. Embedded Component Accounting</CardTitle>
            </CardHeader>
            <CardContent className="p-0">
              <Table sortable>
                <TableHeader>
                  <TableRow>
                    <TableHead>Component</TableHead>
                    <TableHead className="text-right">Available Loose</TableHead>
                    <TableHead className="text-right">In Custom Modules</TableHead>
                    <TableHead className="text-right">In Finished Machines</TableHead>
                    <TableHead className="text-right">In Factory Modules (Info)</TableHead>
                    <TableHead className="text-right">Total Accounted</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {(accountingQuery.data ?? []).map((row) => (
                    <TableRow key={row.item_id}>
                      <TableCell>
                        <div className="font-medium">{row.name}</div>
                        <div className="font-mono text-xs text-muted-foreground">{row.sku}</div>
                      </TableCell>
                      <TableCell className="text-right font-mono font-semibold">
                        {formatNumber(row.loose_available)} {row.unit_of_measure}
                      </TableCell>
                      <TableCell className="text-right font-mono">
                        {formatNumber(row.embedded_in_custom_modules)}
                      </TableCell>
                      <TableCell className="text-right font-mono">
                        {formatNumber(row.embedded_in_finished_devices)}
                      </TableCell>
                      <TableCell className="text-right font-mono text-muted-foreground">
                        {formatNumber(row.informational_in_factory_modules)}
                      </TableCell>
                      <TableCell className="text-right font-mono font-semibold">
                        {formatNumber(row.total_accounted)}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </CardContent>
          </Card>
        </TabsContent>
      </Tabs>

      <Dialog open={Boolean(selectedBomId)} onOpenChange={(o) => !o && setSelectedBomId(null)}>
        <DialogContent className="max-w-2xl">
          <DialogHeader>
            <DialogTitle>Nested BOM Composition Tree</DialogTitle>
            <DialogDescription>
              Cumulative required quantities per 1 output unit.
            </DialogDescription>
          </DialogHeader>
          {treeQuery.isLoading && <div className="text-sm text-muted-foreground">Loading tree...</div>}
          {treeQuery.data && <BomTreeBranch node={treeQuery.data} symbol={symbol} />}
        </DialogContent>
      </Dialog>

      <ConfirmDeleteDialog
        open={Boolean(deleteBomTarget)}
        onOpenChange={(o) => {
          if (!o) {
            setDeleteBomTarget(null);
            setDeleteBomError(null);
          }
        }}
        title={`Delete BOM v${deleteBomTarget?.version ?? ""} — ${deleteBomTarget?.output_sku ?? ""}`}
        description="Delete this BOM permanently? BOMs already used by manufacturing or assembly batches cannot be deleted, only deactivated."
        error={deleteBomError}
        isDeleting={deleteBomMut.isPending}
        onConfirm={() => deleteBomTarget && deleteBomMut.mutate(deleteBomTarget.id)}
      />
    </div>
  );
}
