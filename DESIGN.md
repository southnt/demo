---
version: alpha
name: Nippo Agent local UI
description: Local review page for the daily-report agent (127.0.0.1 only). Describes the UI as built in nippo/static/app.css.
colors:
  primary: "#1f2937"
  muted: "#4b5563"
  surface: "#ffffff"
  surface-subtle: "#f9fafb"
  surface-chip: "#f3f4f6"
  border: "#e5e7eb"
  border-strong: "#6b7280"
  approve: "#15803d"
  on-approve: "#ffffff"
  danger: "#b91c1c"
  danger-border: "#b91c1c"
  ask-border: "#b45309"
  ask-surface: "#fffbeb"
  flash-surface: "#ecfdf5"
  flash-border: "#15803d"
  warn-surface: "#fff7ed"
  warn-border: "#b45309"
  err-surface: "#fef2f2"
  err-border: "#b91c1c"
  send-surface: "#eff6ff"
  send-border: "#1d4ed8"
  indigo-surface: "#e0e7ff"
  indigo-text: "#3730a3"
  tooltip: "#111827"
  on-tooltip: "#f9fafb"
  tooltip-accent: "#fcd34d"
  ran-surface: "#dcfce7"
  ran-text: "#166534"
  ran-border: "#15803d"
  here-surface: "#fde68a"
  here-text: "#92400e"
  here-border: "#b45309"
  todo-surface: "#f2f0ff"
  end-node: "#bfb6fc"
  todo-border: "#9370db"
  focus: "#2563eb"
  link: "#0000ee"
  next-accent: "#2563eb"
  next-border: "#93c5fd"
  next-surface: "#f8fbff"
  next-head: "#dbeafe"
  next-head-text: "#1e3a8a"
  done-accent: "#16a34a"
  done-border: "#bbf7d0"
  done-head: "#f0fdf4"
  done-head-text: "#14532d"
typography:
  body:
    fontFamily: system-ui
    fontSize: 15px
    fontWeight: 400
    lineHeight: 1.5
  h1:
    fontFamily: system-ui
    fontSize: 1.4rem
    fontWeight: 700
  h2:
    fontFamily: system-ui
    fontSize: 1.05rem
    fontWeight: 700
  report-h2:
    fontFamily: system-ui
    fontSize: 1rem
    fontWeight: 700
  small:
    fontFamily: system-ui
    fontSize: 0.85rem
    fontWeight: 400
    lineHeight: 1.45
  label:
    fontFamily: system-ui
    fontSize: 0.75rem
    fontWeight: 400
  mono:
    fontFamily: ui-monospace
    fontSize: 13px
    fontWeight: 400
    lineHeight: 1.5
rounded:
  xs: 3px
  sm: 4px
  md: 6px
  lg: 8px
spacing:
  xs: 0.2rem
  sm: 0.4rem
  md: 0.8rem
  lg: 1rem
  gutter: 1.5rem
  page-max: 1600px
  breakpoint-one-column: 900px
  breakpoint-stacked-labels: 600px
components:
  page:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.primary}"
    typography: "{typography.body}"
  meta-text:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.muted}"
    typography: "{typography.small}"
  button-approve:
    backgroundColor: "{colors.approve}"
    textColor: "{colors.on-approve}"
    rounded: "{rounded.sm}"
    padding: 0.35rem 0.9rem
  button-cancel:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.danger}"
    rounded: "{rounded.sm}"
    padding: 0.35rem 0.9rem
  approval-card:
    backgroundColor: "{colors.ask-surface}"
    textColor: "{colors.primary}"
    rounded: "{rounded.lg}"
    padding: 1rem
  flash:
    backgroundColor: "{colors.flash-surface}"
    textColor: "{colors.primary}"
  warn:
    backgroundColor: "{colors.warn-surface}"
    textColor: "{colors.primary}"
  nav-current:
    backgroundColor: "{colors.indigo-surface}"
    textColor: "{colors.link}"
    rounded: "{rounded.sm}"
  report-tab:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.primary}"
    rounded: "{rounded.sm}"
  report-tab-selected:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.surface}"
    rounded: "{rounded.sm}"
  report-bar:
    backgroundColor: "{colors.surface-subtle}"
    textColor: "{colors.primary}"
    rounded: "{rounded.lg}"
  copy-done:
    backgroundColor: "{colors.ran-surface}"
    textColor: "{colors.primary}"
  task-tag:
    backgroundColor: "{colors.indigo-surface}"
    textColor: "{colors.indigo-text}"
    rounded: "{rounded.sm}"
  code-chip:
    backgroundColor: "{colors.surface-chip}"
    textColor: "{colors.muted}"
    rounded: "{rounded.xs}"
  section-next-heading:
    backgroundColor: "{colors.next-head}"
    textColor: "{colors.next-head-text}"
    typography: "{typography.report-h2}"
  section-next-body:
    backgroundColor: "{colors.next-surface}"
    textColor: "{colors.primary}"
    rounded: "{rounded.md}"
  section-done-heading:
    backgroundColor: "{colors.done-head}"
    textColor: "{colors.done-head-text}"
    typography: "{typography.report-h2}"
  section-done-body:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.primary}"
    rounded: "{rounded.md}"
  tooltip:
    backgroundColor: "{colors.tooltip}"
    textColor: "{colors.on-tooltip}"
    typography: "{typography.small}"
    rounded: "{rounded.md}"
  tooltip-status:
    backgroundColor: "{colors.tooltip}"
    textColor: "{colors.tooltip-accent}"
  status-chip:
    backgroundColor: "{colors.surface-chip}"
    textColor: "{colors.muted}"
    typography: "{typography.label}"
    rounded: "{rounded.xs}"
  status-chip-ran:
    backgroundColor: "{colors.ran-surface}"
    textColor: "{colors.ran-text}"
    typography: "{typography.label}"
  status-chip-here:
    backgroundColor: "{colors.here-surface}"
    textColor: "{colors.here-text}"
    typography: "{typography.label}"
  node-ran:
    backgroundColor: "{colors.ran-surface}"
    textColor: "{colors.primary}"
  node-here:
    backgroundColor: "{colors.here-surface}"
    textColor: "{colors.primary}"
  node-todo:
    backgroundColor: "{colors.todo-surface}"
    textColor: "{colors.primary}"
  node-end:
    backgroundColor: "{colors.end-node}"
    textColor: "{colors.primary}"
---

# Nippo Agent local UI

## Overview

A plain, dense working page that one person opens on their own machine
(127.0.0.1) to watch a daily-report agent run and to approve or reject one
follow-up message draft. It should feel like a calm internal tool, not a
product: system font, white page, thin grey borders, color only where it
carries meaning (state of a node, the one decision the user must make, the
two kinds of report section). The page has no external requests (CSP
`default-src 'none'`), so no web fonts, icons or images from a CDN.

Readers: the developer who runs it (Vietnamese UI text), and colleagues who
see it on a projector during a presentation. The report itself is bilingual (VI / JA).

## Colors

Neutral Tailwind-gray base with semantic accents. Every accent has one job.

- **Primary (#1f2937):** body text, selected tab fill.
- **Muted (#4b5563):** metadata line, nested list items, code-ish source refs.
- **Border (#e5e7eb) / Border strong (#6b7280):** card and table lines, tab
  and tool button outlines.
- **Approve (#15803d):** the only filled button: "Duyệt" (approve) in the
  approval card.
- **Danger (#b91c1c on white, border #b91c1c):** "Hủy" (cancel), outlined,
  pushed to the far right of the button row.
- **Ask amber (border #b45309, surface #fffbeb):** the approval card, the one
  thing waiting for the human.
- **Graph state:** ran = green (#dcfce7 / #15803d), here = amber (#fde68a /
  #b45309), not yet = lavender (#f2f0ff / #9370db). The same colors appear in
  the legend chips and the help list status chips. The end node is a
  darker lavender circle (#bfb6fc), the start node is an unfilled circle.
- **Report sections:** "next actions" = blue frame (accent #2563eb, heading
  #dbeafe / #1e3a8a, 📌); "done today per task" = green frame (accent
  #16a34a, heading #f0fdf4 / #14532d, 📝). View only; the .md file is not
  changed.
- **Tooltip:** near-black #111827 with #f9fafb text and an amber #fcd34d
  status line.
- **Links:** browser default (#0000ee, visited purple, underlined); the
  current date in the header nav only adds an #e0e7ff background.
- **Focus:** #2563eb glow on graph nodes (mermaid's own stroke cannot be
  overridden).

## Typography

One family: `system-ui`, 15px body, line-height 1.5. Headings are bold and only
slightly larger (h1 1.4rem, h2 1.05rem, report h2 1rem) because the page is a
dense tool. Small text 0.85–0.9rem for metadata, legend, tables and tooltips;
0.75rem for status chips. Raw markdown view uses `ui-monospace` 13px. Mermaid
node labels render at about 19px at 1440px wide and scale down with the
graph.

## Layout

Max width 1600px, 1rem side padding.

- **Top strip (full width):** the LangGraph graph, drawn left-to-right, with
  the legend, the "what each node does" details, the checkpoint table and the
  "LangChain/LangGraph in this app" table in one wrapping row below it (all
  collapsed at load; an open one takes the full row).
- **Two columns below (5fr / 6fr, gutter 1.5rem, min 360px left):**
  left = run status, the approval card, the agent trace inside gather (one
  framed block per attempt), notes and changes; right = the report
  card (Vietnamese open at load; the other tab switches, the open tab closes it).
- **Bottom (full width):** the verified-items table.
- **≤ 900px:** one column; the graph switches to top-down.
- **≤ 600px:** definition lists stack label above value; the table scrolls
  sideways (min 560px).

The Approve / Cancel row must stay above the fold at 1280×800 (button
bottom ~782px) and the whole approval card at 1440×900 (~860px).

## Elevation & Depth

Flat. Hierarchy comes from borders, tinted surfaces and the left accent bar of
report sections. The only shadow is the tooltip (0 6px 20px rgba(0,0,0,.25)).

## Shapes

Small radii: 3px chips and inline code, 4px buttons and tags, 6px code blocks,
report sections and tooltip, 8px cards (approval card, report card). Start and
end graph nodes are small circles; work nodes are mermaid's default rounded
rectangles.

## Components

- **Approval card:** amber frame, the draft message in a bordered white
  `pre`, a textarea to edit, then the button row: Approve (filled green),
  Redo, and Cancel (outlined red, far right). Buttons disable with
  `cursor: progress` while posting.
- **Report card:** bar with title, VI / JA tabs (selected = dark fill), and
  tools (formatted/raw, copy) that only show when a tab is open. Each pane
  starts with a small caption line: language, file path and a "Tải .md"
  download link.
- **Graph tooltip:** appears under the hovered or focused node, flips above
  if it would leave the viewport; same text as the help list.
- **Report sections:** framed blocks with a 4px left accent bar and a tinted
  heading row with an emoji.

## Do's and Don'ts

- Do keep one filled button per screen (Approve). The blue Send button sits on the
  approved-draft card, which appears only after approval, behind a checkbox and a dialog.
- Do keep color tied to meaning; do not add decorative color.
- Do keep everything local: no external fonts, images or scripts.
- Don't push the Approve / Cancel row below the fold at 1280×800, or the
  whole approval card below the fold at 1440×900.
- Do keep control borders and state accents at 3:1 or more against their
  background (WCAG 1.4.11): approval card, Cancel, report tabs and tools,
  flash bar. Pale borders are fine only for passive dividers.
- Do give each message bar its meaning: green (flash) = done, amber (warn) = nothing
  was done / another run is going, red (err, role=alert) = failed.
- Don't change the report markdown to get a visual effect; style it in the
  page only.
- Don't rely on color alone for graph state; the help list repeats the state
  as text.
