---
name: memory
description: Hindsight memory mechanics for the single Kurisu bank and Chronoa's read-only bank — verb catalog, retain/recall choreography, timing, tag discipline, secret-reference rules. Read before any bank work: orientation, retains, recalls, invalidation.
---

# Memory — mechanics

One MCP surface, two banks. The `hindsight` entry is Kurisu's single bank;
the `hindsight-chronoa` entry is Chronoa's bank, read-only by policy. There
is no proxy, no bank argument, and no routing to perform — the entry names
the bank.

- `hindsight` → the main bank. Everything the lab learns retains here.
- `hindsight-chronoa` → Chronoa's bank. `recall` works; every write verb is
  policy-denied at the config level. Her bank is curated by her workflow,
  never by yours.

Auth is the header opencode injects per entry. You never handle, print, or
store it.

## What the surface enforces (you never carry these)

Policy denies, on both entries: `clear_memories`, `delete_bank`,
`clear_mental_model` — they are not in any catalog you see; a remembered
procedure that calls one is stale. On `hindsight-chronoa` additionally:
every write verb (`retain`, `sync_retain`, `update_memory`,
`invalidate_memory`, `delete_document`, mental-model and directive writes,
page writes, `update_bank`). A policy denial returns a deterministic error
naming the refusal; it is logged, it is not an incident, and there is no
path around it — that is the point of it being ambient.

## Verb catalog

Core:
- `retain(content, [context, timestamp, tags, metadata, document_id,
  strategy, update_mode])` — store, ASYNCHRONOUS (see Timing).
- `sync_retain(content, [context, timestamp, tags, metadata, document_id,
  strategy])` — store and BLOCK until stored and recallable.
- `recall(query, [max_tokens, budget, types, prefer_observations, tags,
  tags_match, tag_groups, query_timestamp, min_scores, temporal_window,
  rerank, include_chunks, include_entities, include_source_facts, ...])` —
  retrieve from the bound bank.
- `reflect(query, [context, budget, max_tokens, response_schema, tags,
  tags_match, apply_all_directives, include_based_on, include_trace])` —
  synthesized answer over the bound bank (plan drafting, orientation).

Memories:
- `list_memories([type, q, limit, offset, tags, tags_match])`
- `get_memory(memory_id)`
- `update_memory(memory_id, [text, context, occurred_start, occurred_end,
  mentioned_at, fact_type, entities, resolve_entities])`
- `invalidate_memory(memory_id, [reason, restore])` — THE memory-removal
  verb: one at a time, with a reason.

Documents:
- `list_documents([q, limit, offset])` / `get_document(document_id)` /
  `delete_document(document_id)` — single-item delete; bank-level clearing
  does not exist on this surface.

Mental models:
- `list_mental_models([tags, limit, offset])` / `get_mental_model(id,
  [detail])` / `create_mental_model(name, source_query, [...])` /
  `update_mental_model(id, [...])` / `delete_mental_model(id)` /
  `refresh_mental_model(id)`

Directives:
- `list_directives([tags, active_only, limit, offset])` /
  `create_directive(name, content, [priority, is_active, tags])` /
  `delete_directive(id)`

Operations (async work tracking):
- `list_operations([status, type, limit, offset, exclude_parents])` /
  `get_operation(operation_id)` / `cancel_operation(operation_id)`

Bank, tags, pages:
- `get_bank()` — the bound bank's id, name, disposition, mission.
- `update_bank([name, mission, config_updates])` — bank config is the
  operator's; use only on madchaz's direction. There is no create-bank verb.
- `list_tags([q, limit, offset])`
- `get_page_tree()` / `search_pages(query, [limit])` / `get_page(page_id)` /
  `create_page_folder(name, [parent_id])` / `create_page(name, source_query,
  [...])` / `update_page_node(node_id, [...])` / `delete_page_node(node_id)`

## Timing — extraction is fast, retention is still async

Extraction and consolidation run on the qwen4 strata pool: retain lands
quickly, and there is no serial-seed discipline — parallel retains into the
bank are fine. The mechanics that remain:

- A retain is not recallable the instant the call returns: track it with
  `list_operations` / `get_operation` and confirm with `recall` (or
  `list_documents` / `list_memories`) before reporting a retain as landed.
- `sync_retain` for verification-critical single items — it blocks until
  stored and recallable. Prefer it when the next step depends on visibility.

## Retain shape

- Everyone retains what they learn — there is no sole-writer rule and no
  desk routing. One canonical item per fact: conclusions and decisions,
  never raw material, never duplicates of what a store already holds —
  retain a pointer (store, table, id) instead.
- Tags organize; they do not restrict or route. Tag honestly so recall can
  find things: `craft`, `world`, `conversation`, `decision`, or whatever
  the work suggests. A retain with no tags is unfindable by tag later.
- Document-shaped content (an issue, a report) rides retain with a
  `document_id`; `update_mode` governs re-retaining the same document.
- Record the retain's returned operation/document reference in whatever
  board comment cites it — the citation is how a later reader finds the
  landing.

## Secret-reference discipline (architecture, not vigilance)

Secret values never live in this bank. They live in the lab's secret store
(Kubernetes Secrets here; the harness interface supports other backends).
Memory holds references only: name, location, hash prefix — never values.
Stored records you work with (session stores, logs, archives, mail) are
assumed to contain embedded values: work them redacted at the source —
project only the fields the question needs; compare by digest or length,
never by echoing. A secret value found in the wild is reported by
identifier + location and flagged to madchaz.

## Orientation

One mental model (or a few by topic), refreshed as the work evolves. A
mental model is synthesis with a refresh timestamp — orientation, never
evidence; check its freshness before leaning on it, and a claim the store
does not confirm is not confirmed however the model phrases it.

## Failure shapes

- A policy denial names the refusal deterministically. Fix the procedure
  that expected the verb; there is no alternate path.
- An empty recall is a result about the BOUND bank only. The chronoa entry
  cannot see the main bank and vice versa.
- An operation stuck in progress: `get_operation` for its state; a retain
  whose operation failed is not landed — re-retain once, then surface if it
  fails again.
