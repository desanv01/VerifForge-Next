# Recorded engineering Workbench

The first question in an investigation is what differed and where. Put the expected and observed values, the relevant operation and the next action together. Use [the daily guide](../project/DAILY_WORKBENCH.md) for enrollment, backups and access.

## Visual system

Use the shared folded V, project name, local workspace selector, search and access indicators. Use the circuit drawing only for the Home return action. Keep traces, source, evidence and comparisons free of decorative backgrounds. Avoid remote assets and fonts. The recorded app uses the existing React entry point and local production bundle.

The source of truth for appearance is `apps/web/src/recordedWorkbench.css`. Technical views in `workbench/views` inherit these tokens. Use the same theme for the workspace, its overlays and its evidence panes. Pair color with text, a symbol, selected-state semantics or a numeric value.

| Role | Use |
|---|---|
| Canvas and panel | Quiet navigation surfaces, a clearer working area and hairline separators |
| Ink and muted | Headings and values first, location and metadata second |
| Teal | Selection, verified match and primary action |
| Orange | Brand, selected cycle or changed address. Identify mismatches with text as well |
| Blue and violet | Requested signals and boundary states, with named rows |
| Monospace | Source, offsets, addresses, data and hashes. Keep byte and lane ordering explicit |

Start with a 224 px explorer and 320 px inspector. Constrain these to the available width. Use 4 and 8 px spacing increments and give related values a shared baseline. In narrower layouts, prioritize the operation being inspected over persistent side panels. Avoid shrinking text to make a wide table fit.

## Component responsibilities

| Component | Responsibility |
|---|---|
| RecordedWorkbench | Pairing, visibility, expiry, access failure, query client lifetime |
| Desk, Home and Controls | Layout, tab and workspace navigation, saved state, recents and settings |
| Palette and search | Scoped hits with stable selection, clearable filters and keyboard navigation |
| Firmware | Original and corrected operations, source, observation, independently checked result |
| Explorer | Case-specific references, distinct artifact IDs, inert previews, byte inspector and explicit downloads |
| Fifo | Sampled signal rows, cycle cursor, requested and accepted operations, numeric alternative |
| Inspector | The selected item, origin, precise coordinates and permissible actions |

For a new engineering domain, define its allowed evidence and review lifetime first. Add a typed projection, bounded renderer, search adapter, identity-bound selection and a readable narrow detail. A missing observation is unknown. A completed process and an independent design verdict answer different questions.

## Interaction contract

- A visible control must exist for palette and panel access. Keyboard use must retain a visible focus location. A modal returns focus to its invoker. Selecting a result opens its exact location. Browsing a preview never triggers a file download.
- Keep browser and internal tabs distinct. A second browser pairing can invalidate the first. Exclude tokens and free-form search text from the persisted view. A saved workspace selection cannot choose another workspace or reauthorize withdrawn content.
- Align firmware changes by intended transfer, including unmatched rows. Preserve each side's physical bus sequence and cycle. Show the entire register definition and changed bytes in context. Mixed domains support provenance comparison only.
- FIFO columns represent captured cycle samples. Full at entry can coexist with an accepted read and a cleared full flag at the end of the cycle. Represent reset and declined operations explicitly. Do not interpolate subcycle events.
- Label the scope of evidence totals. An investigation-wide count is different from a case count. Treat matching digests as a statement about bytes. Download the selected version and artifact row even when a sibling has identical content.
- Provide separate recovery for empty data, an unmatched query, invalid location, unpaired session, lost service and revoked access. Suppress sensitive content and cancel pending work when a review ends.

## Review before shipping

Use real recorded inputs on an isolated workspace. Check a wide desktop in both themes, a 390 px detail, 320 px reflow and dense data at zoom. Verify keyboard-only path, focus visibility, a selected byte and an original download, a genuine cycle and a restored selection. Check tables scroll locally, selected controls remain reachable and the underlying screen cannot act through an open modal. Capture no pairing code or credentials. Record any limitations with the actual installed revision.
