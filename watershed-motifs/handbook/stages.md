# Scientific checks for watershed-motifs

Use one plan for all panels that share a monitoring protocol. Keep the source of each measurement and the approved symbol definitions available for review.

## 1. Inventory the source and bind symbols

Run `catalog_symbols.py --inspect` first. Compare the case contract with the candidate paths, configuration files and expected symbol counts in `series_digest.md`. A panel can have a subdirectory product such as `figures/upper.svg`. Use full source and product paths when names repeat.

The first gate freezes visible labels, numeric and unit tokens, baseline shifts, nodes, connector geometry, dash patterns and marker orientation before icon placement. Static SVGs may use local references, a nonzero `viewBox`, scaled viewports and lengths in px, pt, mm, cm or in. Remove script, event handlers, external references, duplicate IDs and unresolved references.

### Symbol placement

Register each asset under a logical key. An explicit `bindings` entry wins over a direct key match. Matching considers ID, `data-node`, `data-asset`, `data-label`, `aria-label`, individual classes and the rendered text of a label.

| Asset mode | Placement |
| --- | --- |
| `auto` | A single placeholder with its label outside becomes a symbol instance. A label inside a station card keeps the frame. |
| `replace` | Replace the selected rectangle, circle, ellipse or path in its original viewport. Identify one placeholder in a group with several shapes. |
| `container` | Keep the frame and place a smaller icon inside. Check the label clearance at delivery size. |

The generated symbol uses a free ID such as `wm-sym-probe`. Both the symbol and its use retain `data-asset="probe"`. The symbol also records the approved source digest. Nested labels, units and connections remain in their original groups. Check the actual shape and location when an outer group or a label has its own transform.

### Counts

Choose the most useful view of the same inventory.

| Scope | Example `required_counts` |
| --- | --- |
| Panel first | `{"figures/upper.svg":{"probe":2},"marsh":{"probe":1}}` |
| Asset first | `{"probe":{"upper":2,"marsh.svg":1}}` |
| Series total | `{"probe":3}` |

Names match the relative path, filename or stem exactly. Ambiguous short names require the full path. Use nonnegative integers and require each panel separately when distribution matters. A registered asset with no visible use needs an explicit zero requirement or a corrected binding. Empty symbols and dangling references block delivery.

### Editable networks

For a new river-to-wetland diagram, supply the following plan. The layouts are `row`, `column` and `grid`. Edge effects include `flow`, `activation` and `inhibition`.

```json
{
  "figures": [],
  "compose": {
    "product": "network.svg",
    "layout": "row",
    "nodes": [{"id": "up", "label": "River"}, {"id": "pool", "label": "Wetland"}],
    "edges": [{"from": "up", "to": "pool", "effect": "flow"}]
  }
}
```

## 2. Normalize terminology

Use one source and target pair in `terms.csv`. Accepted headings include `variant,preferred`, `old,new`, `source,target`, `from,to`, `alias,standard`, `raw,canonical`, `before,after`, `term,preferred`, `原词,目标词` and `原术语,统一术语`. Named columns can appear alongside notes and categories. Empty terms, control characters and conflicting rows fail intake.

The scanner takes the longest valid phrase across adjacent runs and processes each original character once. It skips metadata and preserves the tails of `title`, `desc` and `metadata`. Check that `CO` changes only as a standalone term. `COD`, `CO2`, `CO₂`, ions and shifted formula indices remain distinct. Use a separate scientific review for changed units or observations.

## 3. Lock colors and typography across panels

Use an ordered palette array or a named object. The default roles are `ink`, `water`, `land`, `activation` and `inhibition`. Named entries may share colors. Explicit activation and inhibition colors must differ.

- Set `identity_colors`, `class_colors` and `role_colors` for known objects. Use `color_remapping` or `color_map` for old colors. Identity rules take priority over old-color matches, followed by the shared series assignment. Resolve conflicting explicit assignments to one identity before building.
- Mark recurring objects with `data-slot`, `data-node` or stable IDs. Class and positional matches are fallbacks. Anonymous shapes in a different order need explicit identities. The export keeps `palette_list` and `inferred_colors` for later panels.
- Set `text_color`, `font_family` and `font_sizes`, for example `{"label":16,"title":18}`. Apply `class="title"` to a heading. The resolver expands static CSS font shorthand and retains weight, style and shifted spans.
- Set `stroke_color` and `stroke_width` for outlines. Set `connector_color` and `connector_width` for lines and markers. Use `same_color_stroke: true` only when an outline should follow its fill. Marker geometry, dashes and independent element opacity stay fixed. A channel alpha of 0.5 and an inherited fill opacity of 0.4 produce 0.2.

## 4. Measure the final layout

With Pillow and resvg-py installed, the fitter renders isolated objects on a padded canvas. It measures `max_shift` in output pixels and converts the move back to user coordinates. Only labels can move. Complex ancestor transforms can lock a label. Inspect `geometry-issues.json` for irreparable overlaps or clipping. Large canvases and missing renderers may receive structural checks only. Review the resulting warnings and verify the panels with the intended fonts.

## 5. Verify the delivery

The audit rebuilds the authorized wording, colors, marker styles and placements. It compares the complete SVG structure, reads back the published files, and checks the original scientific inventory and real symbol instances. Compare the final previews side by side. Trace every arrow from source to destination, confirm inhibition bars, and check labels against station cards and sample icons.

The walkthrough verifies two editable panels, three probe instances and one terminology edit before comparing independent replay digests. Raster backfills receive format, size, visibility and digest checks. Their scientific meaning still needs human review.
