# UI Rules

Keep AI slop out of the Cronos UI. Apply every section to each screen you add or change, then delete more.

**Scope:** signed-in screens, sign-in and recovery, public timetable, shared components, and `/contacto`.
Marketing pages keep their own style. Legal copy is a versioned contract: never rewrite it for style.

**Priority:** accessibility and the [Design System](../../../documentation/06_frontend_ux/DESIGN_SYSTEM.md) win over these rules. The Design System owns fonts, tokens, icons, and button variants.

## Text

- Delete text that the user does not need in order to act. Show each fact once per page.
- Use plain school words, one term per concept, from `frontend/src/utils/terminology.js`. No code terms or supplier names.
- One label per input. Add help below it only for an error or a required date hint.
- Put long secondary explanations in `<details>`. A tooltip never holds the only copy of something the user needs.
- Buttons name the exact action: "Criar sala", never "Submeter".
- No slogans, "X, não Y" phrasing, eyebrow labels, "01" numbering, all caps, emojis, or decorative characters.
- Do not join facts with `·` or `|`. Use layout and spacing.
- Never show invented numbers.

## Less UI

- Every number must lead to an action or a decision. Do not add KPI tiles, ratios, or timestamps for decoration.
- Use the fewest borders possible. Never nest bordered cards. Never use a colored left border.
- Use a badge only for an exception that the user must notice. Default states, room types, and metadata are plain text.
- Use color only for meaning. Build hierarchy with size and weight first.
- No glows, gradients, pulsing dots, sparkle icons, or decorative icons.
- Hide a section that does not apply. An empty state says what the user gains, with a button only when they can act.
- Long warnings can be dismissed and reopened. Blockers always stay visible.

## Layout

- Keep related items close, and leave larger gaps between groups. Put each control next to what it changes.
- Give each view one dominant element, above the fold on a 14-inch laptop.
- Use the available width before wrapping or truncating. Short forms can cap their width.
- The page container `.app-main` owns the padding. Do not add another padded wrapper inside it.
- Use one alignment per section and one size for sibling controls.
- Style inner scrollbars as thin. Do not hide them: they show that more content exists.
- Nothing moves on loading, hover, or selection. Never change the font weight on selection.

## Behavior

- Use one filled primary button per view.
- Never open a modal from a modal. Use an inline panel or replace the content.
- A clickable row shows it before hover. Otherwise, keep its actions visible.
- Show a summary first. Cap long lists with "Mostrar mais".
- Use one loading state that matches the final layout. Never flash an empty state while data loads.
- Keep tabs and filters that a user would share or reload in the URL.

## Cronos exceptions

- **Timetable (`WeekGrid`):** two-line cards, "Docente · Sala", "Turma A + Turma B", and a soft fill with a full border per subject. Never a left bar, never monochrome.
- **Dashboard:** the four weekly indicators and the school overview stay. Each weekly indicator opens its matching list.
- **`FeedbackBanner`:** keeps its status icon.
- **Dense matrices:** teacher availability keeps its own modal.

## Consistency

- Fix the shared component first, then check every sibling page.
- Use monospace only for literal machine text.
- Draw charts with straight lines and square marks, and show isolated points.
- Keep the `data-testid` values and accessible names that the browser journeys use.

## Process

1. For a new screen or a large redesign, show the owner about three structurally different options before any code. Wait for a choice.
2. Look at the rendered screen at 375, 768, and 1440 px with realistic data.
3. Check each section above, fix the violations, then delete more.
4. Remove the state, styles, and code that the deleted UI used.
