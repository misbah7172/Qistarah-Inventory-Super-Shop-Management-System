import { useQuery } from "@tanstack/react-query";

import { SerialsTableCard } from "@/components/common/SerialsTableCard";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ItemsCataloguePage } from "@/features/items/ItemsCataloguePage";
import { apiRequest } from "@/lib/api";
import type { SerialUnit } from "@/types/api";

export function ComponentsPage() {
  const serialsQuery = useQuery({
    queryKey: ["serials", "components"],
    queryFn: () => apiRequest<SerialUnit[]>("/serials?item_type=component"),
  });

  const componentSerials = serialsQuery.data ?? [];

  return (
    <div className="space-y-4">
      <Tabs defaultValue="catalogue">
        <TabsList>
          <TabsTrigger value="catalogue">Component Catalogue</TabsTrigger>
          <TabsTrigger value="serials">
            Component Serial Numbers ({componentSerials.length})
          </TabsTrigger>
        </TabsList>

        <TabsContent value="catalogue">
          <ItemsCataloguePage
            title="Components"
            fixedItemType="component"
          />
        </TabsContent>

        <TabsContent value="serials">
          <SerialsTableCard
            title="Serialized Component Units"
            description="Every individually tracked part S/N, showing available in-stock units and which module or machine each unit is installed inside."
            itemLabel="Component"
            exportFilename="component_serials.csv"
            serials={componentSerials}
            isLoading={serialsQuery.isLoading}
            emptyMessage="No serialized component units recorded yet. Enable 'Individually Serialized' on a component item and scan serials when receiving stock."
          />
        </TabsContent>
      </Tabs>
    </div>
  );
}
