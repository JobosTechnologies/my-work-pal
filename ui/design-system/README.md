# My Work Pal

My Work Pal is an AI work assistant for owners of small service businesses. It answers a real phone line, briefs the owner each morning, drafts follow-ups and runs recurring jobs. It never sends anything without the owner's yes. JobOS Labs builds it.

This system covers the web app: the home screen, the sidebar, the right rail and every card on them. Users choose from five themes; Dark is the default look.

## Four rules the interface keeps

1. **Approval is always on screen.** Anything WorkPal wants to send sits in an approval card with an amber border (`amber-border`), the full draft, and two buttons: Approve & send, and Hold. Under it, one line says nothing sends without a yes. Never hide a pending draft behind a menu or a count.
2. **The phone line has its own color.** Teal (`teal-700`) means voice. The Talk to WorkPal card, the Call chip and call history use it. Nothing else does, so an owner can find the phone number in one glance.
3. **One amber action per view.** `amber-500` fills the single thing we want the owner to do next: send the message, approve the draft, call now. A second amber fill on the same screen means one of them should be secondary.
4. **The day comes before the dashboard.** Home shows today's meetings with the open item on each ("NDA countersignature is the open item"), not charts. Metrics live on their own page.

## Content fundamentals

WorkPal talks like a capable assistant who has already done the work. Short sentences. Second person. Concrete nouns.

| Write | Avoid |
| --- | --- |
| Your brief is ready, and one draft is waiting for your yes. | You have 1 pending item requiring attention. |
| Labels and archives newsletters and promos each morning, so real mail stands out. | Leverage AI to optimize your inbox workflow. |
| Rounds up clients who have gone quiet and drafts a check-in for your approval every Friday. | Automated client engagement. |
| Call it and WorkPal picks up, briefs you, and takes the next job by voice. | Seamless voice-first experience. |

- **Names.** The product is My Work Pal. The assistant is WorkPal, one word, and it speaks in the third person in UI copy ("WorkPal reads every draft back").
- **Buttons are verbs.** Approve & send, Hold, Call now, Add job, Draft a follow-up, Check my inbox. Two words where possible.
- **Say what is open.** Every agenda item names the next decision or the missing document. "Video call" alone is not enough; "Video call with John Tan. NDA countersignature is the open item" is.
- **Times.** 10:00 AM, 1:30 PM, Tomorrow. Durations as 1 hour and 45 min. Quiet hours as 9:00 PM to 7:00 AM.
- **Headlines.** One per screen, set in `display-xl`. One word may be italic in `amber-text`, and it is usually WorkPal.
- **Eyebrows.** Uppercase, `eyebrow` style, in `green-text`: FRIDAY, NOVEMBER 27. TODAY. TALK TO WORKPAL. The only amber eyebrow is DRAFT.
- **Demo data.** Any screen running on sample data carries the Sample data badge next to the logo. Real accounts never show it.

## Visual foundations

### Color

The palette is a dark green-black ground with two signal colors.

| Role | Tokens | Meaning |
| --- | --- | --- |
| Ground | `surface-000` sidebar, `surface-100` canvas, `surface-200` cards, `surface-300` insets | Each step is one level closer to the owner. |
| Text | `ink`, `ink-muted`, `ink-subtle` | Title, description, metadata. All three pass 4.5:1 on surface-100 and surface-200 in every theme. |
| Amber | `amber-500` fill, `amber-text`, `amber-surface`, `amber-border` | The brand, and anything waiting on the owner. |
| Teal | `teal-700`, `teal-border`, `teal-surface`, `on-teal`, `on-teal-muted` | The phone line. |
| Green | `green-text`, `live`, `live-halo` | Live status and section eyebrows. |
| Error | `danger` | Failed sends and errors only. |

Amber and teal differ in lightness as well as hue, so the approval card and the call card stay distinct for owners with color-vision deficiency.

### Themes

Users pick a theme in Settings > Appearance with the ThemePicker. Every theme defines the same 26 color tokens, so components never check which theme is on. Amber always means waiting on you and teal always means the phone line, in every theme.

| Theme | `data-theme` | Ground | Who it is for |
| --- | --- | --- | --- |
| Dark | `dark` | Green-black | The default. Long sessions and evening work. |
| Light | `light` | Warm off-white | Bright offices and daytime use. |
| Midnight | `midnight` | Navy-black | Users who want dark without the green tint. |
| Sand | `sand` | Warm beige | A softer light theme with less glare than Light. |
| High contrast | `contrast` | Pure black, white text, bright borders | Low vision, or screens in direct sunlight. |
| Match my device | none | Dark or Light | Follows the operating system. The default for new accounts. |

Rules for themes:

- Apply the theme by setting `data-theme` on `<html>`. Never hard-code a hex value in a component; use the token.
- Every text pair passes 4.5:1 in all five themes, and focus rings pass 3:1. Check any new token in all five before adding it.
- A new theme must define every color token. A missing value silently falls back to Dark.
- The theme belongs to the user, not the business. Two people on one account can see different themes.

### Type

Two families, both on Google Fonts and loaded by `components/bundle.css`.

- **Fraunces** (`--font-display`) for the greeting, page titles and the phone number. Weight 700, tight leading. Italic only for the single brand word.
- **Figtree** (`--font-sans`) for everything else. 15px body, 14px labels at 600, 13px captions.

### Space, shape and depth

- 4px base. Cards pad 20px (`space-5`), stack 24px apart (`space-6`). The greeting sits 32px above the composer.
- Radii grow with the size of the element: buttons 12px, cards 16px, the composer 20px, chips and badges full pill.
- Borders separate surfaces. A card is `surface-200` with a 1px `border`. Shadows appear only for focus (`shadow-focus`) and floating menus (`shadow-pop`).

### Layout

Three columns on desktop: sidebar 268px on `surface-000`, a centered main column at most 680px wide, and a right rail of 330px for approvals and suggested jobs. Below 1100px the right rail moves under the main column. Below 760px the sidebar collapses behind the panel button in the app bar.

## Iconography

Stroke icons on a 24px grid, drawn at 20px with a 1.75px stroke, round caps and joins. The [Lucide](https://lucide.dev) set matches this style; pin `lucide-react` to an exact version when you install it. Icons take `ink-muted` by default, `amber-text` inside chips and the active nav item, and `green-text` in call contexts. Icons always sit beside a label, except the composer's plus, mic and send buttons, which carry an `aria-label`.

The logo mark is a teal rounded square with a white "sound wave" glyph. No logo file is in this system yet. Until one is uploaded to Assets, set the wordmark in Figtree 700 and do not redraw the mark.

## Components

Every component is plain HTML with `mwp-` classes from `components/bundle.css`, so it works in React, Vue or server templates.

- **Button**: primary (amber), secondary, ghost, inverse; square or pill.
- **Badge**: Sample data, counts, live status.
- **Composer**: the Ask anything input with attach, mic and send.
- **QuickAction**: the chip row under the composer.
- **NavItem**: sidebar navigation with active state and counts.
- **ApprovalCard**: a draft waiting for Approve & send or Hold.
- **AgendaList**: today's meetings with the open item on each.
- **CallCard**: the Talk to WorkPal panel with the live number.
- **JobCard**: a suggested recurring job with Add job.
- **StatusBar**: phone line, quiet hours and morning call in one strip.
- **ThemePicker**: the Appearance setting where each user picks a theme.

## Accessibility

- Text meets 4.5:1 in all five themes. `amber-500` is a fill, never text on a light ground; use `amber-text` there.
- Focus shows a 2px `focus-ring` outline 2px outside the element.
- The live dot always comes with a text label ("Phone line live"). Color alone never carries state.
- Approve & send is never the only way out of a card: Hold is always next to it.
