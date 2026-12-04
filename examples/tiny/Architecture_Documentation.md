# Architecture Documentation: Tiny Inventory Tracker

## Overview
Tiny Inventory Tracker is a minimal single-service web application for managing warehouse stock items.
FR-1: Create, list, and adjust inventory item quantities via HTTP JSON endpoints and a simple HTML page.
ASR-1: Persist inventory items and stock movements durably in a local SQLite database across restarts.

## Components
* InventoryService: validates item SKU/quantity updates and handles HTTP requests.
* CatalogStore: owns SQLite persistence for items and stock adjustments.

### Technology options
* Python 3.11 + stdlib `http.server` / Flask + SQLite
* Node.js + Express + SQLite

### Recommended default stack
* Python 3.11 + stdlib `sqlite3` (or Flask) for minimal local footprint and deterministic testing.

## Traceability
| Requirement ID | Short Text | Diagram(s) | Component(s) | Artifact filename(s) | Rationale |
| --- | --- | --- | --- | --- | --- |
| FR-1 | Manage inventory items | InventoryUseCase | InventoryService | app.py | Provides CRUD and stock adjustments |
| ASR-1 | Durable storage | InventorySequence | CatalogStore | sql/schema.sql | Persists stock state across restarts |

## Data Model
```sql
CREATE TABLE items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  sku TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  quantity INTEGER NOT NULL CHECK (quantity >= 0)
);
```
