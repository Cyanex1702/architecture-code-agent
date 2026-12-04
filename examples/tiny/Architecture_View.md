## ScenarioView
1. UseCase — Scenario View: Use Case Diagram
```plantuml
@startuml InventoryUseCase
actor Clerk
rectangle InventorySystem {
  usecase "List Items" as (ListItems)
  usecase "Adjust Stock" as (AdjustStock)
}
Clerk -- (ListItems)
Clerk -- (AdjustStock)
@enduml
```

## ProcessView
2. Sequence — Process View: Sequence Diagram
```plantuml
@startuml InventorySequence
participant Clerk
participant InventoryService
participant CatalogStore
Clerk->>InventoryService: adjustStock(sku, delta)
InventoryService->>CatalogStore: updateQuantity(sku, delta)
CatalogStore-->>InventoryService: updatedItem
InventoryService-->>Clerk: 200 OK
@enduml
```
