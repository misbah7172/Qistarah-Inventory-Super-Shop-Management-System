import { useQuery } from "@tanstack/react-query";

import { SerialsTableCard } from "@/components/common/SerialsTableCard";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ItemsCataloguePage } from "@/features/items/ItemsCataloguePage";
import { apiRequest } from "@/lib/api";
import type { SerialUnit } from "@/types/api";

export function ModulesPage() {
  const serialsQuery = useQuery({
    queryKey: ["serials", "custom-modules"],
    queryFn: () => apiRequest<SerialUnit[]>("/serials"),
  });

  const moduleSerials = (serialsQuery.data ?? []).filter(
    (s) => s.item_type === "custom_module" || s.item_type === "factory_module"
  );

  return (
    <div className="space-y-4">
      <Tabs defaultValue="custom">
        <TabsList>
          <TabsTrigger value="custom">Custom-Made Modules</TabsTrigger>
          <TabsTrigger value="factory">Factory-Made Modules</TabsTrigger>
          <TabsTrigger value="serials">
            Module Serial Numbers ({moduleSerials.length})
          </TabsTrigger>
        </TabsList>

        <TabsContent value="custom">
          <ItemsCataloguePage
            title="Custom-Made Modules"
            fixedItemType="custom_module"
          />
        </TabsContent>

        <TabsContent value="factory">
          <ItemsCataloguePage
            title="Factory-Made Modules"
            fixedItemType="factory_module"
          />
        </TabsContent>

        <TabsContent value="serials">
          <SerialsTableCard
            title="Serialized Module Units"
            description="Track all Factory-Made and Custom-Made Module serials, attached components inside, and parent machine assignment."
            itemLabel="Module"
            exportFilename="module_serials.csv"
            serials={moduleSerials}
            isLoading={serialsQuery.isLoading}
            emptyMessage="No serialized module units found."
          />
        </TabsContent>
      </Tabs>
    </div>
  );
}
