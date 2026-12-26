# Preserving a watershed template while moving scientific content

## Transfer the source book

For a complete transfer, supply one POTX or a PPTX with `template`, `master` or `theme` in its name alongside the old PPTX. Omit `pages` or supply an empty array. If several decks could fill either role, set `template` and `source` to their relative input paths. A nonempty manual page list controls composition. Inspect the source page inventory and the extracted `exhibits` before release.

The transfer keeps page order and speaker notes, including any pauses on empty slides. It lays out source text and multiple pictures, native tables and linked chart workbooks inside the measured template rectangle. A heading comes from the title placeholder or the first nonempty text line. Groups are traversed for their editable content. The exported evidence ties each page to the source slide, text shapes, exhibit IDs and original file hash. The final gate reopens the old deck and compares the extracted contents, embedded images and chart parts. Inherited resize settings in immutable master parts are counted separately from newly mounted text. The presentation adopts the new layout. Source animations and group geometry are outside this transfer.

## Measure usable space in the supplied master

A laboratory deck may contain a full-width header, a footer key and two small corner logos. Compute the safe body region from their actual coordinates. Treating a corner as a full-width band needlessly shortens every figure. Ignoring a full-width header can put the title over the laboratory identity. The layout analysis expands decorative bounds by a gutter, evaluates available horizontal spans and measures the remaining vertical intervals. The selected region uses English Metric Units (EMU), with 914400 EMU per inch.

Confirm the selected master and layout together. An explicit index is zero-based. With automatic selection the pipeline favors a blank layout and available area. Review the effective color inherited by the page. A gradient, pattern or picture background cannot support a reliable single contrast measurement. Obtain a solid-ground variant when a numeric guarantee is required. The source master, layout and theme are protected byte for byte, including relationship parts.

## Move the visible figure

Register the displayable source for each plot. A raster image uses its own pixel dimensions. A PDF crop uses coordinates on the rotated display surface, in points from the upper left. For an older PPTX supply the original one-based page and shape identifier. The source crop and quarter-turn rotation are taken into account before sizing. An arbitrary rotation or mirror operation needs a separately prepared final figure.

Choose one uniform scale from the available width and height and center the resulting picture within its region. Independent axis stretching can change perceived hydrograph slopes. The final audit compares the displayed aspect to the source and rejects deviations above three percent. This check supplements verification of the actual image bytes and the absence of an unplanned secondary crop.

## Mount text and native measurements

A title slot can inherit every coordinate from the layout and still appear valid in a desktop editor. Another renderer may then position it differently. Populate the compatible slot with the scientific title and write its offset and extents directly on the slide. Each body slot can be used once. Remaining empty prompts, including an unused Title 1, are removed before serialization. A blank layout receives positioned text boxes.

Headings use explicit word wrapping and a centered vertical anchor. The size search considers available width and height from 28 down to 14 pt. An unbreakable token longer than the available line still requires editorial work. Preserve station codes, unit exponents, comparison words and analyte fractions when shortening a title.

The native table retains leading zeros and printed precision when the plan uses strings. With transparent cells the relevant background is the inherited slide color. A filled cell has its own effective background. The audit calculates relative luminance and checks each text run against a 4.5 contrast ratio. For a dark template, review the actual header and body colors separately.

## Verify native chart data and speaker cues

A chart uses a `categories` list and one to eight named series. Each series supplies a `values` list of the same length. Keep station IDs in quotes so leading zeros survive in the workbook. Supply signed numeric values directly in their stated units. Optional `title` and `unit` fields produce a native chart title and a value-axis title. A column or bar chart keeps the series fill for negative observations. A line plot preserves the point order without smoothing.

The auditor follows the slide relationship to the chart and the chart relationship to its Excel workbook. It checks every series name, every ordered category, every value, the source ranges and each workbook cell. Low category labels stay clear of the zero crossing. Chart legends, axis ticks and titles share the measured text contrast threshold. Different series may need additional labeling if the master offers a limited high-contrast palette.

A page may supply `notes` or `speaker_notes` as a string or list of lines. Otherwise a brief speaking cue identifies the relevant exhibit. The final gate compares the embedded script with the plan and the Markdown export. A fresh notes master reuses the existing design theme so protected theme files remain unchanged.

## Verify the transfer

Compare the package inventory and protected digests with the source. Visually inspect every numbered preview against the selected safe area, especially the boundary between the figure and a long caption. Geometry previews can identify misplaced objects. Only a rendered PDF provides the text layer used for clipping and overlap checks. Keep the inherited template identifier and discarded example text off the new cover. Confirm that the content corresponds to the intended season and station, a judgment beyond the geometry measurements.
