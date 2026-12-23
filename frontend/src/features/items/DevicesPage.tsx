import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Trash2 } from "lucide-react";
import { useState } from "react";

import { SerialsTableCard } from "@/components/common/SerialsTableCard";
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
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { useAuth } from "@/features/auth/useAuth";
import { ItemsCataloguePage } from "@/features/items/ItemsCataloguePage";
import { ApiError, apiRequest } from "@/lib/api";
import type { ItemWithStock, PaginatedResponse, SerialUnit } from "@/types/api";

export function DevicesPage() {
  const { hasPermission } = useAuth();
  const queryClient = useQueryClient();
  const canDisassemble = hasPermission("disassembly:execute");

  const [disTarget, setDisTarget] = useState<SerialUnit | null>(null);
  const [disReason, setDisReason] = useState("");
  const [recoveries, setRecoveries] = useState<
    Array<{
      recovered_item_id: string;
      quantity: string;
      condition: "usable" | "damaged" | "scrap" | "unknown";
    }>
  >([]);

  const [defectTarget, setDefectTarget] = useState<SerialUnit | null>(null);
  const [defectStatus, setDefectStatus] = useState<"damaged" | "scrapped">("damaged");
  const [defectReason, setDefectReason] = useState("");

  const serialsQuery = useQuery({
    queryKey: ["serials", "devices"],
    queryFn: () => apiRequest<SerialUnit[]>("/serials"),
  });

  const allItemsQuery = useQuery({
    queryKey: ["items", "all-recovery"],
    queryFn: () => apiRequest<PaginatedResponse<ItemWithStock>>("/items?page=1&page_size=200"),
    enabled: Boolean(disTarget),
  });

  const disMut = useMutation<unknown, ApiError>({
    mutationFn: () =>
      apiRequest("/disassembly", {
        method: "POST",
        body: JSON.stringify({
          source_item_id: disTarget?.item_id,
          source_serial_number: disTarget?.serial_number,
          quantity: "1",
          reason: disReason.trim(),
          recoveries: recoveries.filter((r) => r.recovered_item_id),
        }),
      }),
    onSuccess: () => {
      setDisTarget(null);
      setDisReason("");
      setRecoveries([]);
      queryClient.invalidateQueries({ queryKey: ["serials"] });
      queryClient.invalidateQueries({ queryKey: ["items"] });
      queryClient.invalidateQueries({ queryKey: ["movements"] });
      queryClient.invalidateQueries({ queryKey: ["bom-accounting"] });
    },
  });

  const defectMut = useMutation<unknown, ApiError>({
    mutationFn: () =>
      apiRequest("/serials/defect", {
        method: "POST",
        body: JSON.stringify({
          serial_number: defectTarget?.serial_number,
          status: defectStatus,
          reason: defectReason.trim(),
        }),
      }),
    onSuccess: () => {
      setDefectTarget(null);
      setDefectReason("");
      queryClient.invalidateQueries({ queryKey: ["serials"] });
      queryClient.invalidateQueries({ queryKey: ["items"] });
      queryClient.invalidateQueries({ queryKey: ["movements"] });
    },
  });

  const deviceSerials = (serialsQuery.data ?? []).filter(
    (s) => s.item_type === "finished_device"
  );

  return (
    <div className="space-y-4">
      <Tabs defaultValue="catalogue">
        <TabsList>
          <TabsTrigger value="catalogue">Finished Machines</TabsTrigger>
          <TabsTrigger value="serials">Machine Serials &amp; Disassembly</TabsTrigger>
        </TabsList>

        <TabsContent value="catalogue">
          <ItemsCataloguePage
            title="Finished Machines"
            fixedItemType="finished_device"
          />
        </TabsContent>

        <TabsContent value="serials">
          <SerialsTableCard
            title="Serialized Finished Machines"
            description="Every serialized machine unit with component & sub-module breakdown links, disassembly, and CSV export."
            itemLabel="Machine"
            exportFilename="machine_serials.csv"
            serials={deviceSerials}
            isLoading={serialsQuery.isLoading}
            emptyMessage="No serialized finished machines recorded yet."
            showParentColumns={false}
            canDisassemble={canDisassemble}
            onDisassemble={(su) => {
              setDisTarget(su);
              setDisReason("");
              setRecoveries([]);
            }}
            onMarkDefect={(su) => {
              setDefectTarget(su);
              setDefectReason("");
            }}
          />
        </TabsContent>
      </Tabs>

      <Dialog open={Boolean(disTarget)} onOpenChange={(o) => !o && setDisTarget(null)}>
        <DialogContent className="max-w-xl">
          <DialogHeader>
            <DialogTitle>Disassemble {disTarget?.serial_number}</DialogTitle>
            <DialogDescription>
              Only items explicitly marked Usable will return to available loose stock.
            </DialogDescription>
          </DialogHeader>
          {disMut.isError && <Alert variant="destructive">{disMut.error.message}</Alert>}
          <div className="space-y-3">
            <div className="space-y-1.5">
              <Label>Reason *</Label>
              <Textarea
                value={disReason}
                onChange={(e) => setDisReason(e.target.value)}
                placeholder="Explain why unit is being disassembled..."
              />
            </div>

            <div className="space-y-2">
              <Label>Recovered Components / Modules</Label>
              {recoveries.map((rec, idx) => (
                <div key={idx} className="flex flex-wrap items-center gap-2">
                  <Select
                    className="flex-1"
                    value={rec.recovered_item_id}
                    onChange={(e) =>
                      setRecoveries((prev) =>
                        prev.map((r, i) =>
                          i === idx ? { ...r, recovered_item_id: e.target.value } : r
                        )
                      )
                    }
                  >
                    <option value="">Select item...</option>
                    {(allItemsQuery.data?.items ?? []).map((it) => (
                      <option key={it.id} value={it.id}>
                        {it.sku} — {it.name}
                      </option>
                    ))}
                  </Select>
                  <Input
                    type="number"
                    min="1"
                    step="any"
                    className="w-20"
                    value={rec.quantity}
                    onChange={(e) =>
                      setRecoveries((prev) =>
                        prev.map((r, i) =>
                          i === idx ? { ...r, quantity: e.target.value } : r
                        )
                      )
                    }
                  />
                  <Select
                    className="w-32"
                    value={rec.condition}
                    onChange={(e) =>
                      setRecoveries((prev) =>
                        prev.map((r, i) =>
                          i === idx
                            ? {
                                ...r,
                                condition: e.target.value as
                                  | "usable"
                                  | "damaged"
                                  | "scrap"
                                  | "unknown",
                              }
                            : r
                        )
                      )
                    }
                  >
                    <option value="usable">Usable</option>
                    <option value="damaged">Damaged</option>
                    <option value="scrap">Scrap</option>
                    <option value="unknown">Unknown</option>
                  </Select>
                  <Button
                    variant="ghost"
                    size="icon"
                    onClick={() => setRecoveries((prev) => prev.filter((_, i) => i !== idx))}
                  >
                    <Trash2 className="h-4 w-4" />
                  </Button>
                </div>
              ))}
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() =>
                  setRecoveries((prev) => [
                    ...prev,
                    { recovered_item_id: "", quantity: "1", condition: "usable" },
                  ])
                }
              >
                <Plus className="h-3.5 w-3.5" />
                Add Recovered Part
              </Button>
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setDisTarget(null)}>
              Cancel
            </Button>
            <Button
              disabled={disReason.trim().length < 3 || disMut.isPending}
              onClick={() => disMut.mutate()}
            >
              Confirm Disassembly
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={Boolean(defectTarget)} onOpenChange={(o) => !o && setDefectTarget(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Mark {defectTarget?.serial_number} Defective / Scrapped</DialogTitle>
            <DialogDescription>
              This unit will be removed from available stock and moved to quarantine.
            </DialogDescription>
          </DialogHeader>
          {defectMut.isError && <Alert variant="destructive">{defectMut.error.message}</Alert>}
          <div className="space-y-3">
            <div className="space-y-1.5">
              <Label>Status</Label>
              <Select
                value={defectStatus}
                onChange={(e) => setDefectStatus(e.target.value as "damaged" | "scrapped")}
              >
                <option value="damaged">Damaged</option>
                <option value="scrapped">Scrapped</option>
              </Select>
            </div>
            <div className="space-y-1.5">
              <Label>Reason *</Label>
              <Textarea
                value={defectReason}
                onChange={(e) => setDefectReason(e.target.value)}
                placeholder="Describe defect or test failure..."
              />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setDefectTarget(null)}>
              Cancel
            </Button>
            <Button
              variant="destructive"
              disabled={defectReason.trim().length < 3 || defectMut.isPending}
              onClick={() => defectMut.mutate()}
            >
              Confirm Defect / Scrap
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
